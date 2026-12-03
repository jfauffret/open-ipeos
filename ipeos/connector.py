"""
Connecteur centrale IPEOS : maintient le lien permanent avec la centrale et
expose un cache d'état thread-safe + une file de commandes.

La centrale APPELLE ce serveur (elle est le client). On écoute donc sur 18034,
on ré-appaire à chaque (re)connexion, on garde le lien avec %maI, et on
rafraîchit en continu l'état et les zones. L'appli web lit simplement le cache.

Sûreté des écritures : une commande d'écriture n'est acceptée que si la centrale
est connectée ET que la donnée de départ (GetSys, GetZone) a été relue sur la
connexion courante. La file est vidée à chaque déconnexion : aucune commande
ne part en différé à la reconnexion.
"""
import logging
import queue
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from . import protocol as P

log = logging.getLogger(__name__)

RECV_TIMEOUT_S = 1.0
RECV_BUFSIZE = 8192
PAIRING_TIMEOUT_S = 30.0        # connexion fermée si aucune poignée de main avant
MAX_PENDING_CONNECTIONS = 4     # connexions non encore appairées acceptées en parallèle
RESPONSE_STALE_S = 30.0         # sans réponse @ieM depuis ce délai : lien jugé muet
SECURITY_EVENT_INTERVAL_S = 600.0   # au plus un événement de sécurité par (motif, adresse)
SECURITY_EVENT_KEYS_MAX = 1000
ZONE_SCAN_PERIOD_S = 30.0       # relecture complète des zones (GetZone)
ZONE_SCAN_STALE_S = 15.0        # balayage sans nouvelle page depuis ce délai : abandonné
SYS_READ_PERIOD_S = 30.0        # relecture des réglages système (GetSys)
# Défauts de zone lus dans GetByWay et tracés dans l'historique (code Contact ID).
ZONE_FAULT_CIDS = (('low_battery', '1384'), ('rf_loss', '1381'))
BYWAY_PAGE_OFFSETS = range(0, P.MAX_ZONES, 10)   # GetByWay renvoie 10 zones par page


_NEVER = float('-inf')


@dataclass
class _Link:
    """État propre à UNE connexion de la centrale (tampon + horloges d'envoi).

    Toutes les horloges sont en temps MONOTONE (time.monotonic) : un recul ou un
    saut de l'heure système (synchro NTP au démarrage d'un Raspberry Pi sans pile
    RTC…) ne doit ni figer le keepalive ni déclencher des rafales d'envoi.
    """
    opened_at: float = field(default_factory=time.monotonic)
    buffer: bytes = b''
    paired: bool = False
    holds_pending_slot: bool = False      # compte dans MAX_PENDING_CONNECTIONS
    peer_ip: str = ''                     # adresse de l'appareil connecté
    last_keepalive: float = _NEVER
    last_scan: float = _NEVER
    last_zone_scan: float = _NEVER
    last_sys_read: float = _NEVER
    last_send: float = _NEVER


class PanelConnector:
    def __init__(self, central_id, host='0.0.0.0', port=18034,
                 refresh=2.0, spacing=0.5, keepalive=8.0, on_event=None, initial_seq=10,
                 allowed_ips=()):
        """
        refresh   : période (s) de lecture de l'état / des zones (GetAlarmStatus, GetByWay)
        spacing   : délai minimal (s) entre deux commandes, pour ne pas saturer la centrale
        keepalive : période (s) d'envoi du %maI
        on_event  : callback(cid, label, zone, ptime, source) appelé pour chaque
                    événement (hors battement « Secteur OK ») : persistance de l'historique.
        allowed_ips : adresses autorisées sur le port de la centrale (vide = toutes) ;
                    les autres sont refusées avant même d'occuper un créneau.
        initial_seq : numéro de séquence de départ (diagnostic : une valeur proche de
                    P.SEQ_MAX permet de tester le rebouclage 9999 -> 1 en quelques secondes).
        """
        if not 0 <= initial_seq <= P.SEQ_MAX:
            raise ValueError('initial_seq hors bornes (0-%d)' % P.SEQ_MAX)
        self.central_id = central_id
        self.host, self.port = host, port
        self.refresh, self.spacing, self.keepalive = refresh, spacing, keepalive
        self.on_event = on_event
        self.allowed_ips = frozenset(allowed_ips)
        self._conn_ip = None                   # adresse de la connexion appairée courante
        self._security_seen = {}               # (motif, adresse) -> dernier signalement

        self._lock = threading.Lock()
        self._send_queue = deque()
        self._seq = initial_seq
        self._conn = None                      # connexion appairée courante (seule à émettre)
        self._stop = threading.Event()
        self._server = None
        # Fraîcheur des données de départ des écritures (remises à zéro à la déconnexion).
        self._sys_fresh = False                # GetSys relu sur la connexion courante
        self._fresh_zones = set()              # zones relues (GetZone) sur la connexion courante
        self._zone_page_requested = 0          # dernier offset GetZone demandé (anti-boucle)
        self._zone_scan_alive_at = None        # balayage GetZone en cours (monotone) ou None
        self._zone_rescan_pending = False      # balayage demandé pendant un autre
        # Santé du lien (cf link_health) : la centrale répond-elle à nos commandes ?
        # Horodatages en temps monotone (durées uniquement, jamais affichés).
        self._commands_sent = 0
        self._last_command_ts = None
        self._last_response_ts = None          # dernière réponse @ieM reçue
        self._seq_wraps = 0                    # passages 9999 -> 1
        self._last_wrap_ts = None
        self._refused_pairings = 0             # appairages refusés (Id inattendu)
        self._last_refused_id = None
        # Connexions non appairées en parallèle (anti-saturation de threads).
        self._pending_slots = threading.BoundedSemaphore(MAX_PENDING_CONNECTIONS)
        # Persistance des événements hors du thread de la centrale (cf start()).
        self._event_sink = None

        # état public (protégé par _lock)
        self.connected = False
        self.last_seen = None
        self.alarm_status = None               # 'DISARM' | 'ARM' | 'STAY' | ...
        self.total_zones = None
        self.zones = {}                        # num -> {status, flags, type, voice_*, _raw…}
        self.events = deque(maxlen=50)         # événements récents (vue live)
        self.sys = {}                          # réglages système bruts (GetSys)
        self.panel_time = None                 # horodatage de la centrale (via @alA)
        self.temperature = None                # relevés (liste) ou None si jamais demandé
        self.temperature_raw = None            # réponse brute GetTemperature (diagnostic)
        self.temperature_ts = None             # horodatage de la dernière lecture

        # Instrumentation : tampon circulaire des dernières trames échangées, pour
        # investiguer l'historique, la température et confirmer les écritures.
        self.frames = deque(maxlen=400)        # {ts, dir: '>'|'<', magic, xml}

    # ---------- cycle de vie ----------
    def start(self):
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((self.host, self.port))
        self._server.listen(5)
        if self.on_event:
            self._event_sink = queue.SimpleQueue()
            threading.Thread(target=self._drain_events, daemon=True).start()
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def stop(self):
        self._stop.set()
        if self._event_sink is not None:
            self._event_sink.put(None)        # réveille et termine _drain_events
        if self._server is not None:
            # shutdown() AVANT close() : sous Linux, close() seul ne réveille pas le thread
            # bloqué dans accept(), et le port continue d'accepter des connexions.
            try:
                self._server.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._server.close()
            except OSError:
                pass

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, addr = self._server.accept()
            except OSError:
                break
            if self._stop.is_set():          # connexion arrivée pendant l'arrêt
                conn.close()
                break
            ip = addr[0]
            if self.allowed_ips and ip not in self.allowed_ips:
                # Refusée AVANT de prendre un créneau : un appareil non autorisé ne peut ni
                # se faire passer pour la centrale, ni saturer les créneaux d'appairage.
                conn.close()
                self._security_event('Connexion refusée sur le port de la centrale', ip)
                continue
            if not self._pending_slots.acquire(blocking=False):
                log.warning('connexion de %s refusée : trop de connexions non appairées', ip)
                conn.close()
                continue
            threading.Thread(target=self._handle_connection, args=(conn, True, ip),
                             daemon=True).start()

    # ---------- API publique (appelée par l'appli web) ----------
    def snapshot(self):
        with self._lock:
            return {
                'connected': self.connected,
                'last_seen': self.last_seen,
                'alarm_status': self.alarm_status,
                'alarm_status_fr': P.STATUS_FR.get(self.alarm_status or '', self.alarm_status),
                'total_zones': self.total_zones,
                'zones': {num: dict(zone) for num, zone in self.zones.items()},
                'events': list(self.events),
                'siren_seconds': self._sys_value('AlarmTime'),
                'in_delay': self._sys_value('InDelay'),
                'out_delay': self._sys_value('OutDelay'),
                'panel_time': self.panel_time,
                'temperature': None if self.temperature is None else list(self.temperature),
                'temperature_raw': self.temperature_raw,
                'temperature_ts': self.temperature_ts,
            }

    def set_alarm(self, action) -> bool:
        """Arme/désarme. action : clé de P.ALARM_ACTIONS. False si centrale déconnectée."""
        return self._enqueue_if_connected(P.set_status(action))

    def set_sys(self, overrides: dict) -> bool:
        """Réécrit la config système (GetSys) en ne changeant que `overrides`.

        Lecture-modif-écriture : on repart des champs lus par GetSys et on ne
        modifie que les clés demandées (ex. {'InDelay': 30}). Renvoie False si la
        centrale est déconnectée, si la config n'a pas été relue sur la connexion
        courante, ou si une clé demandée est inconnue.
        """
        with self._lock:
            fields = dict(self.sys) if self._sys_fresh else {}
        if not fields or not overrides.keys() <= fields.keys():
            return False
        xml = P.set_sys(fields, {k: int(v) for k, v in overrides.items()})
        # relecture pour confirmer les valeurs appliquées
        return self._enqueue_if_connected(xml, P.GET_SYS)

    def set_zone_voice(self, num: int, mode: str) -> bool:
        """Change le son de sirène d'une zone (continu/intermittent/muet)."""
        return self.set_zone_config(num, voice_mode=mode)

    def set_zone_config(self, num: int, voice_mode: str = None, zone_type: str = None,
                        name: str = None) -> bool:
        """Change le son, le type et/ou le nom d'une zone par un SetZone en lecture-modif-écriture
        à partir du dernier bloc GetZone lu.

        Renvoie False si la centrale est déconnectée, si la zone n'a pas été relue
        sur la connexion courante, ou si le mode / type est inconnu.
        """
        with self._lock:
            fresh = num in self._fresh_zones
            raw_block = self.zones.get(num, {}).get('_raw')
        if not (fresh and raw_block):
            return False
        try:
            xml = P.set_zone_config(num, raw_block, voice_mode=voice_mode,
                                    zone_type=zone_type, name=name)
        except ValueError:
            return False
        if not self._enqueue_if_connected(xml):
            return False
        log.info('SetZone zone %d (Pos %d) : son=%s type=%s nom=%r', num, P.zone_pos(num),
                 voice_mode, zone_type, name)
        # Relecture pour confirmer. La centrale pagine par paquets de taille
        # variable : impossible de cibler « la page de cette zone », on relance donc
        # un balayage complet auto-paginé (cf _on_zones).
        self._start_zone_scan()
        return True

    def request_temperature(self) -> bool:
        """Déclenche UNE lecture de température. False si centrale déconnectée."""
        return self._enqueue_if_connected(P.GET_TEMPERATURE)

    def link_health(self, now=None):
        """Diagnostic lisible : la centrale répond-elle encore à nos commandes ?

        `wrap_validated` passe à True dès qu'une réponse arrive APRÈS un passage du
        numéro de séquence de 9999 à 1 : preuve que le firmware accepte le rebouclage.
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            connected, seq, wraps = self.connected, self._seq, self._seq_wraps
            sent, last_cmd = self._commands_sent, self._last_command_ts
            last_resp, last_wrap = self._last_response_ts, self._last_wrap_ts
            refused, refused_id = self._refused_pairings, self._last_refused_id

        def age(ts):
            return None if ts is None else round(now - ts, 1)

        responding = last_resp is not None and now - last_resp < RESPONSE_STALE_S
        wrap_validated = bool(last_wrap and last_resp and last_resp > last_wrap)
        if not connected and refused:
            verdict = ('DÉCONNECTÉ : appairage refusé, Id annoncé %r au lieu de %r '
                       '(vérifier IPEOS_CENTRAL_ID)' % (refused_id, self.central_id))
        elif not connected:
            verdict = 'DÉCONNECTÉ : la centrale n\'est pas reliée au serveur'
        elif not responding:
            verdict = ('PROBLÈME : aucune réponse de la centrale depuis plus de %ds'
                       % RESPONSE_STALE_S)
        elif wraps and wrap_validated:
            verdict = 'OK : la centrale répond, rebouclage 9999 -> 1 validé'
        elif wraps:
            verdict = 'EN ATTENTE : rebouclage effectué, aucune réponse depuis'
        else:
            verdict = ('OK : la centrale répond (rebouclage pas encore atteint, '
                       'seq %d/%d)' % (seq, P.SEQ_MAX))
        return {
            'verdict': verdict,
            'connected': connected,
            'responding': responding,
            'seq': seq,
            'seq_max': P.SEQ_MAX,
            'seq_wraps': wraps,
            'wrap_validated': wrap_validated,
            'commands_sent': sent,
            'last_command_age_s': age(last_cmd),
            'last_response_age_s': age(last_resp),
            'last_wrap_age_s': age(last_wrap),
            'expected_panel_id': self.central_id,
            'refused_pairings': refused,
            'last_refused_id': refused_id,
        }

    def recent_frames(self, contains=None, limit=120):
        """Dernières trames enregistrées, optionnellement filtrées sur une sous-chaîne."""
        with self._lock:
            items = list(self.frames)
        if contains:
            items = [f for f in items if contains in f['xml']]
        return items[-limit:]

    # ---------- file d'envoi ----------
    def _enqueue(self, *xml_commands):
        with self._lock:
            self._send_queue.extend(xml_commands)

    def _enqueue_if_connected(self, *xml_commands) -> bool:
        """Ajoute des commandes seulement si la centrale est connectée (atomique)."""
        with self._lock:
            if not self.connected:
                return False
            self._send_queue.extend(xml_commands)
            return True

    def _start_zone_scan(self):
        """Lance un balayage GetZone complet, ou le met en attente si un autre tourne.

        GetZone s'auto-pagine : on amorce à 0 et _on_zones enchaîne la suite en suivant
        le nombre réellement renvoyé (cf P.next_page_offset). Deux balayages ne doivent
        JAMAIS se chevaucher : la garde anti-boucle (_zone_page_requested) est commune,
        et un second balayage s'arrêterait dès sa 1re page (observé sur la vraie
        centrale : relecture d'une zone écrite retardée au balayage périodique suivant).
        """
        with self._lock:
            alive = self._zone_scan_alive_at
            if alive is not None and time.monotonic() - alive < ZONE_SCAN_STALE_S:
                self._zone_rescan_pending = True
                return
            self._begin_zone_scan()

    def _begin_zone_scan(self):
        """Appelant : sous _lock."""
        self._zone_scan_alive_at = time.monotonic()
        self._zone_rescan_pending = False
        self._zone_page_requested = 0
        self._send_queue.append(P.host_get('GetZone', 0))

    def _end_zone_scan(self):
        """Fin du balayage courant ; relance celui demandé entre-temps. Sous _lock."""
        self._zone_scan_alive_at = None
        if self._zone_rescan_pending and self.connected:
            self._begin_zone_scan()

    def _enqueue_scan(self, with_zones):
        self._enqueue(P.GET_STATUS, *(P.host_get('GetByWay', off) for off in BYWAY_PAGE_OFFSETS))
        if with_zones:
            self._start_zone_scan()

    def _queue_is_empty(self):
        with self._lock:
            return not self._send_queue

    def _pop_command(self, conn):
        """-> (xml, seq) de la prochaine commande, ou None si file vide ou si `conn`
        n'est pas la connexion courante (une connexion remplacée n'émet plus)."""
        with self._lock:
            if self._conn is not conn or not self._send_queue:
                return None
            self._seq = self._seq % P.SEQ_MAX + 1       # 1..9999 : tient sur 4 chiffres
            if self._seq == 1:
                self._seq_wraps += 1
                self._last_wrap_ts = time.monotonic()
            return self._send_queue.popleft(), self._seq

    # ---------- boucle de connexion ----------
    def _handle_connection(self, conn, holds_pending_slot=False, peer_ip=''):
        conn.settimeout(RECV_TIMEOUT_S)
        link = _Link(holds_pending_slot=holds_pending_slot, peer_ip=peer_ip)
        try:
            while not self._stop.is_set():
                data = self._receive(conn)
                if data is None:
                    break
                frames, link.buffer = P.parse_frames(link.buffer + data)
                for magic, xml, _raw in frames:
                    self._on_frame(conn, link, magic, xml)
                now = time.monotonic()
                if not link.paired:
                    if now - link.opened_at > PAIRING_TIMEOUT_S:
                        break                        # client muet ou inconnu : on libère
                    continue
                if self._conn is not conn:
                    break                            # remplacée par une connexion plus récente
                self._send_keepalive(conn, link, now)
                self._schedule_refresh(link, now)
                self._send_next_command(conn, link, now)
        except OSError:
            pass                                     # lien coupé ou appairage refusé
        finally:
            self._release_pending_slot(link)
            self._close(conn)

    def _release_pending_slot(self, link):
        if link.holds_pending_slot:
            link.holds_pending_slot = False
            self._pending_slots.release()

    @staticmethod
    def _receive(conn):
        """Octets reçus (b'' sur timeout), ou None si la connexion est fermée."""
        try:
            return conn.recv(RECV_BUFSIZE) or None
        except socket.timeout:
            return b''
        except OSError:
            return None

    def _close(self, conn):
        try:
            conn.close()
        except OSError:
            pass
        with self._lock:
            if self._conn is not conn:
                return                               # connexion déjà remplacée
            self._conn = None
            self._conn_ip = None
            self.connected = False
            # Rien ne doit partir en différé à la reconnexion, ni s'appuyer sur
            # une config / des zones lues sur l'ancienne connexion.
            dropped = len(self._send_queue)
            self._send_queue.clear()
            self._sys_fresh = False
            self._fresh_zones.clear()
            self._zone_scan_alive_at, self._zone_rescan_pending = None, False
        log.warning('centrale déconnectée')
        if dropped:
            log.warning('déconnexion : %d commande(s) en attente abandonnée(s)', dropped)

    def _on_frame(self, conn, link, magic, xml):
        if magic == P.KEEPALIVE.decode():
            return
        self._record('<', magic, xml)
        self._touch()
        if magic == '@ieM':
            with self._lock:
                self._last_response_ts = time.monotonic()
        if magic == '@naP':
            if 'Pair' in xml and not link.paired:
                self._check_panel_id(xml, link)
                self._pair(conn, link)
            return
        try:
            if magic == '@alA':
                self._on_alarm_push(xml)
            elif magic == '@ieM':
                self._on_response(xml)
        except Exception:  # noqa: BLE001 — une trame inattendue ne doit pas couper le lien
            log.exception('échec de traitement de la trame %s : %.200s', magic, xml)

    def _check_panel_id(self, xml, link):
        """Refuse (ConnectionRefusedError, donc fermeture) un appairage dont l'Id
        annoncé n'est pas celui de NOTRE centrale : sans ce contrôle, n'importe quel
        client du réseau pourrait éjecter la vraie centrale et afficher un faux état."""
        announced = P.field('Id', xml).strip()
        if announced.upper() == self.central_id.strip().upper():
            return
        with self._lock:
            self._refused_pairings += 1
            self._last_refused_id = announced
        log.warning('appairage refusé : Id annoncé %r, attendu %r', announced, self.central_id)
        self._security_event('Appairage refusé (Id inconnu)', link.peer_ip)
        raise ConnectionRefusedError(announced)

    def _pair(self, conn, link):
        # Un lien qui FONCTIONNE n'est jamais remplacé par une autre adresse : sinon un
        # appareil annonçant le bon Id (lisible par qui écoute le réseau : il circule à
        # chaque appairage sous un simple XOR à clé connue) éjecterait la vraie centrale
        # et afficherait un faux état.
        with self._lock:
            current, current_ip = self._conn, self._conn_ip
            alive = (self._last_response_ts is not None
                     and time.monotonic() - self._last_response_ts < RESPONSE_STALE_S)
        if current is not None and current is not conn and alive and link.peer_ip != current_ip:
            self._security_event('Appairage concurrent refusé', link.peer_ip)
            raise ConnectionRefusedError('appairage concurrent depuis %s' % link.peer_ip)
        conn.sendall(P.encode_frame(P.pair_ack(self.central_id), 0))
        link.paired = True
        self._release_pending_slot(link)
        log.info('centrale %s appairée depuis %s', self.central_id, link.peer_ip or '?')
        with self._lock:
            previous, self._conn = self._conn, conn
            self._conn_ip = link.peer_ip
            self.connected = True
            # Nouvelle session : on repart d'une file et d'un cache de fraîcheur vides.
            self._send_queue.clear()
            self._sys_fresh = False
            self._fresh_zones.clear()
            self._zone_scan_alive_at, self._zone_rescan_pending = None, False
        if previous is not None and previous is not conn:
            try:
                previous.close()                     # son thread sortira sur OSError
            except OSError:
                pass
        self._enqueue_scan(with_zones=True)
        self._enqueue(P.GET_SYS)

    def _send_keepalive(self, conn, link, now):
        if now - link.last_keepalive > self.keepalive:
            conn.sendall(P.KEEPALIVE)
            link.last_keepalive = now

    def _schedule_refresh(self, link, now):
        """Rafraîchissements périodiques, uniquement quand la file est vide."""
        if not self._queue_is_empty():
            return
        if now - link.last_scan > self.refresh:
            with_zones = now - link.last_zone_scan > ZONE_SCAN_PERIOD_S
            self._enqueue_scan(with_zones)
            link.last_scan = now
            if with_zones:
                link.last_zone_scan = now
        if now - link.last_sys_read > SYS_READ_PERIOD_S:
            self._enqueue(P.GET_SYS)
            link.last_sys_read = now

    def _send_next_command(self, conn, link, now):
        """Envoi espacé d'UNE commande (ne sature pas la centrale)."""
        if now - link.last_send <= self.spacing:
            return
        command = self._pop_command(conn)
        if command is None:
            return
        xml, seq = command
        conn.sendall(P.encode_frame(xml, seq))
        self._record('>', '@ieM', xml)
        link.last_send = now
        with self._lock:
            self._commands_sent += 1
            self._last_command_ts = now

    def _touch(self):
        with self._lock:
            self.last_seen = time.time()

    def _record(self, direction, magic, xml):
        """Journalise une trame (commande envoyée '>' ou réponse reçue '<')."""
        with self._lock:
            self.frames.append({'ts': time.time(), 'dir': direction,
                                'magic': magic, 'xml': xml})

    # ---------- événements ----------
    def _emit_event(self, event):
        """Enregistre un événement : cache mémoire (vue live) + persistance via on_event.

        Seuls les pushes de la centrale sont dédoublonnés (la centrale peut renvoyer
        le même) ; deux événements d'état identiques sont deux faits distincts
        (ex. deux armements entre deux battements, donc avec le même `time`).
        """
        with self._lock:
            if event['source'] != 'push' or event not in self.events:
                self.events.appendleft(event)
        if not self.on_event:
            return
        if self._event_sink is not None:
            self._event_sink.put(event)       # écrit par _drain_events (thread dédié)
        else:
            self._persist_event(event)        # connecteur non démarré (tests) : direct

    def _persist_event(self, event):
        try:
            self.on_event(cid=event['cid'], label=event['label'], zone=event['zone'],
                          ptime=event['time'], source=event['source'])
        except Exception:  # noqa: BLE001 — la persistance ne doit jamais casser le lien
            log.exception('échec de persistance de l\'événement %r', event)

    def _drain_events(self):
        """Persiste les événements hors du thread de la centrale : une base lente
        (carte SD, verrou pris par l'API web) ne doit pas retarder keepalive et commandes."""
        while True:
            event = self._event_sink.get()
            if event is None:
                return
            self._persist_event(event)

    def _security_event(self, reason, ip):
        """Journalise ET trace dans l'historique un incident de sécurité, au plus une
        fois par (motif, adresse) et par SECURITY_EVENT_INTERVAL_S : un attaquant qui
        insiste ne peut ni noyer l'historique ni remplir la base."""
        now = time.monotonic()
        key = (reason, ip)
        with self._lock:
            last = self._security_seen.get(key)
            if last is not None and now - last < SECURITY_EVENT_INTERVAL_S:
                return
            if len(self._security_seen) >= SECURITY_EVENT_KEYS_MAX:
                self._security_seen = {k: t for k, t in self._security_seen.items()
                                       if now - t < SECURITY_EVENT_INTERVAL_S}
            self._security_seen[key] = now
            panel_time = self.panel_time or ''
        log.warning('sécurité : %s depuis %s', reason, ip or '?')
        self._emit_event({'time': panel_time, 'zone': '', 'cid': 'SECURITE',
                          'label': '%s (%s)' % (reason, ip or '?'), 'source': 'security'})

    def _emit_state_event(self, cid, label, zone=''):
        """Événement déduit d'un changement d'état lu (la centrale ne le pousse pas)."""
        with self._lock:
            panel_time = self.panel_time or ''
        self._emit_event({'time': panel_time, 'zone': zone, 'cid': cid,
                          'label': label, 'source': 'state'})

    def _on_alarm_push(self, xml):
        # Sur ce firmware, la centrale ne pousse en @alA QUE le battement « Secteur OK »
        # (Cid 3301) : les autres événements sont synthétisés depuis l'état lu.
        panel_time = P.field('Time', xml)
        if panel_time:
            with self._lock:
                self.panel_time = panel_time
        content = P.field('Content', xml).strip()
        if content == 'Secteur OK':
            return  # battement de cœur
        cid = P.field('Cid', xml)
        self._emit_event({'time': panel_time, 'zone': P.field('Zone', xml), 'cid': cid,
                          'label': P.CID_FR.get(cid, content or cid), 'source': 'push'})

    # ---------- réponses aux commandes ----------
    def _sys_value(self, name):
        """Valeur d'un réglage GetSys, ou None si pas encore lu. Appelant : sous _lock."""
        raw = self.sys.get(name)
        return None if raw is None else P.sys_value(raw)

    def _on_response(self, xml):
        for marker, handler in self._RESPONSE_HANDLERS:
            if marker in xml:
                handler(self, xml)
                return

    def _on_alarm_status(self, xml):
        status = P.typ_label('DevStatus', xml)
        if not status:
            return
        with self._lock:
            previous, self.alarm_status = self.alarm_status, status
        # Événement sur TRANSITION seulement (pas au 1er relevé après connexion).
        if previous is not None and status != previous and status in P.STATUS_EVENT:
            self._emit_state_event(*P.STATUS_EVENT[status])

    def _on_zone_states(self, xml):
        total = P.parse_total(xml)
        new_alarms, new_faults = [], []
        with self._lock:
            if total is not None:
                self.total_zones = total
            for num, bits in P.parse_byway(xml).items():
                zone = self.zones.setdefault(num, {})
                flags = P.decode_bits(bits)
                previous = zone.get('flags')
                if 'alarm' in flags and 'alarm' not in (previous or []):
                    new_alarms.append(num)   # front montant d'une alarme de zone
                # Pile faible / perte radio : front montant seulement une fois la zone
                # déjà lue (pas à chaque redémarrage du serveur).
                if previous is not None:
                    for flag, cid in ZONE_FAULT_CIDS:
                        if flag in flags and flag not in previous:
                            new_faults.append((cid, num))
                zone['status'] = bits
                zone['flags'] = flags
        for num in new_alarms:
            self._emit_state_event(P.CID_INTRUSION, P.CID_FR[P.CID_INTRUSION], zone=str(num))
        for cid, num in new_faults:
            self._emit_state_event(cid, P.CID_FR[cid], zone=str(num))

    def _on_zones(self, xml):
        zones_info = P.parse_zone(xml)
        next_offset = P.next_page_offset(xml, len(zones_info))
        with self._lock:
            for num, info in zones_info.items():
                zone = self.zones.setdefault(num, {})
                if info['name']:
                    zone['panel_name'] = info['name']
                zone.update(
                    type_id=info['type_id'],
                    type=P.ZONE_TYPES.get(info['type_id'], ''),
                    voice_idx=info['voice_idx'],
                    voice_label=info['voice_label'],
                    voice_mode=info['voice_mode'],
                    voice_raw=info['voice_raw'],   # brut (diagnostic encodage)
                    _raw=info['raw'],              # pour SetZone (lecture-modif-écriture)
                )
                self._fresh_zones.add(num)
            # Pagination : on n'enchaîne que si l'on AVANCE au-delà de la dernière page
            # demandée. Une centrale qui ignorerait l'offset (renvoie toujours la même
            # page) ferait sinon tourner GetZone en boucle et bloquerait les rafraîchis-
            # sements périodiques (qui n'ont lieu que file vide).
            if (not self.connected or next_offset is None
                    or next_offset <= self._zone_page_requested):
                self._end_zone_scan()
                return
            self._zone_page_requested = next_offset
            self._zone_scan_alive_at = time.monotonic()
            self._send_queue.append(P.host_get('GetZone', next_offset))

    def _on_sys(self, xml):
        fields = P.parse_sys(xml)
        if 'AlarmTime' not in fields:
            return                           # simple ack vide, pas une vraie réponse
        with self._lock:
            previous = self._sys_value('AlarmTime')
            self.sys = fields
            self._sys_fresh = True
        current = P.sys_value(fields['AlarmTime'])
        # Journalise un changement de durée de sirène (pas au 1er relevé).
        if previous is not None and current != previous:
            label = 'Sirène coupée' if current == 0 else 'Durée de sirène : %ss' % current
            self._emit_state_event('SIREN%s' % current, label)

    def _on_temperature(self, xml):
        readings = P.parse_temperature(xml)
        with self._lock:
            # Une réponse vide (ack) ne doit pas effacer le dernier relevé valide.
            if readings or self.temperature is None:
                self.temperature = readings
            self.temperature_raw = xml
            self.temperature_ts = time.time()

    # Balise OUVRANTE exacte : un simple « 'GetZone' in xml » capterait aussi les
    # réponses GetZoneName / GetZoneType et les prendrait pour une liste de zones.
    _RESPONSE_HANDLERS = (
        ('<GetAlarmStatus>', _on_alarm_status),
        ('<GetByWay>', _on_zone_states),
        ('<GetZone>', _on_zones),
        ('<GetSys>', _on_sys),
        ('<GetTemperature>', _on_temperature),
    )
