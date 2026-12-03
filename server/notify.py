"""Notifications push des événements de l'alarme (sirène en priorité).

La centrale ne pousse aucun événement utile (seulement le battement « Secteur OK ») :
les événements notifiés sont ceux que le connecteur DÉDUIT des changements d'état lus
(armement, alarme de zone, pile faible…), au moment où ils entrent dans l'historique.

Envoi : POST texte brut vers IPEOS_ALERT_URL (le même webhook que l'alerte de perte du
lien). Avec ntfy, les en-têtes Title / Priority / Tags donnent une notification
titrée, prioritaire (« urgent » = sonnerie forcée sur Android) et une icône ; les autres
services (Gotify…) les ignorent et reçoivent le texte.

En plus (ou à la place) : SMS gratuits via l'option « Notifications par SMS » de Free
Mobile (IPEOS_SMS_FREE), une clé par ligne, chaque ligne ne recevant que SES SMS.
Par défaut seules les alarmes partent en SMS (IPEOS_SMS_EVENTS).

Aucun port à ouvrir : c'est le serveur qui SORT vers ntfy / Free Mobile.
"""
import logging
import queue
import threading
import json
import time
from email.header import Header
from urllib import error as urlerror
from urllib import request as urlrequest

from ipeos import protocol as P

log = logging.getLogger(__name__)

HTTP_TIMEOUT_S = 10.0
# Un même événement (même code, même zone) n'est pas renvoyé avant ce délai : une
# zone qui oscille ne doit pas faire sonner le téléphone en rafale.
REPEAT_COOLDOWN_S = 60.0
# Une action faite dans l'appli juste avant un changement d'armement en est l'origine.
USER_ACTION_WINDOW_S = 30.0

# Catégories réglables par IPEOS_NOTIFY_EVENTS.
CATEGORIES = ('alarme', 'armement', 'technique', 'reglages', 'securite')
DEFAULT_CATEGORIES = ('alarme', 'armement', 'technique', 'reglages')
DEFAULT_SMS_CATEGORIES = ('alarme',)

FREE_SMS_URL = 'https://smsapi.free-mobile.fr/sendmsg'
FREE_SMS_ERRORS = {400: 'paramètre manquant', 402: 'trop de SMS envoyés en peu de temps',
                   403: 'service non activé sur la ligne ou identifiants faux',
                   500: 'erreur côté Free Mobile'}

_ALARM_CIDS = {'1100', '1110', '1120', '1131', '1132', '1133', '1134', '1137'}
_ARMING_CIDS = {'3401', '3441', '1401', '1406'}
_TECH_CIDS = {'1301', '1302', '1381', '1384', '1455', '3301', '3302'}

# ntfy : 5 = urgent (contourne le « ne pas déranger » selon le réglage du téléphone),
# 4 = haute, 3 = normale. Les tags deviennent des émojis dans la notification.
PRIORITY = {'alarme': 5, 'technique': 4, 'securite': 4, 'armement': 3, 'reglages': 3}
TAGS = {'alarme': 'rotating_light', 'technique': 'warning', 'securite': 'no_entry',
        'reglages': 'gear'}
ARMING_TAGS = {'3401': 'lock', '3441': 'house', '1401': 'unlock', '1406': 'white_check_mark'}
ARMED_STATUSES = {'ARM', 'STAY', 'ARMED_AWAY', 'ARMED_HOME'}


def category_of(cid: str, source: str) -> str:
    """Catégorie d'un événement de l'historique, '' s'il n'est jamais notifié."""
    if source == 'security' or cid == 'SECURITE':
        return 'securite'
    if source == 'user':
        return ''                    # trace d'une action : notifiée via son effet
    if cid in _ALARM_CIDS:
        return 'alarme'
    if cid in _ARMING_CIDS:
        return 'armement'
    if cid in _TECH_CIDS:
        return 'technique'
    if cid.startswith('SIREN'):
        return 'reglages'
    return ''


def parse_categories(value, default=DEFAULT_CATEGORIES) -> tuple:
    """'alarme, armement' -> ('alarme', 'armement') ; vide = défaut ; 'aucune' = rien."""
    items = [v.strip().lower() for v in str(value or '').split(',') if v.strip()]
    if not items:
        return tuple(default)
    if items in (['aucune'], ['none']):
        return ()
    if 'toutes' in items or 'all' in items:
        return CATEGORIES
    unknown = [v for v in items if v not in CATEGORIES]
    if unknown:
        raise ValueError('catégorie(s) de notification inconnue(s) %s (possibles : %s)'
                         % (', '.join(unknown), ', '.join(CATEGORIES)))
    return tuple(v for v in CATEGORIES if v in items)


def _header_value(text: str) -> str:
    """En-tête HTTP : latin-1 tel quel, sinon encodé RFC 2047 (compris par ntfy)."""
    try:
        text.encode('latin-1')
        return text
    except UnicodeEncodeError:
        return Header(text, 'utf-8').encode()


def send_push(url: str, message: str, title='', priority=None, tags='') -> bool:
    """POST texte brut vers le webhook. Ne lève jamais : renvoie False en cas d'échec."""
    headers = {'Content-Type': 'text/plain; charset=utf-8'}
    if title:
        headers['Title'] = _header_value(title)
    if priority:
        headers['Priority'] = str(priority)
    if tags:
        headers['Tags'] = tags
    req = urlrequest.Request(url, data=message.encode(), method='POST', headers=headers)
    try:
        with urlrequest.urlopen(req, timeout=HTTP_TIMEOUT_S):
            return True
    except Exception:  # noqa: BLE001 — une notification ratée ne doit rien casser
        log.exception('échec d\'envoi de la notification vers le webhook')
        return False


def parse_free_sms(value) -> tuple:
    """'12345678:cle1, 87654321:cle2' -> (('12345678', 'cle1'), ('87654321', 'cle2'))."""
    targets = []
    for item in str(value or '').split(','):
        item = item.strip()
        if not item:
            continue
        user, sep, key = item.partition(':')
        if not sep or not user.strip() or not key.strip():
            raise ValueError('IPEOS_SMS_FREE : « identifiant:clé » attendu, séparés par des '
                             'virgules')
        targets.append((user.strip(), key.strip()))
    return tuple(targets)


def send_free_sms(user: str, key: str, message: str) -> bool:
    """SMS vers la ligne Free Mobile `user` (option « Notifications par SMS »).
    POST JSON : la clé n'apparaît pas dans une URL. Ne lève jamais."""
    body = json.dumps({'user': user, 'pass': key, 'msg': message}).encode()
    req = urlrequest.Request(FREE_SMS_URL, data=body, method='POST',
                             headers={'Content-Type': 'application/json'})
    try:
        with urlrequest.urlopen(req, timeout=HTTP_TIMEOUT_S):
            log.info('SMS Free Mobile accepté pour la ligne %s', user)
            return True
    except urlerror.HTTPError as exc:
        log.error('SMS Free Mobile vers la ligne %s refusé (%s : %s)', user, exc.code,
                  FREE_SMS_ERRORS.get(exc.code, 'erreur inconnue'))
    except Exception:  # noqa: BLE001 — une notification ratée ne doit rien casser
        log.exception('échec d\'envoi du SMS Free Mobile vers la ligne %s', user)
    return False


def sms_text(notification) -> str:
    return '%s\n%s' % (notification['title'], notification['message'])


class Notifier:
    """Transforme un événement de l'historique en notification, et l'envoie.

    zone_name(num) -> nom de la zone ; panel_state() -> {'alarm_status', 'siren_seconds'}.
    Envoi dans un thread dédié (start) : une connexion lente à ntfy ne retarde ni
    l'historique ni le lien centrale. Sans start (tests), l'envoi est direct.
    """

    def __init__(self, url='', categories=DEFAULT_CATEGORIES, zone_name=None,
                 panel_state=None, send=send_push, clock=time.monotonic,
                 cooldown=REPEAT_COOLDOWN_S, sms_targets=(),
                 sms_categories=DEFAULT_SMS_CATEGORIES, send_sms=send_free_sms):
        self.url = url
        self.categories = tuple(categories)
        self.sms_targets = tuple(sms_targets)
        self.sms_categories = tuple(sms_categories)
        self.send_sms = send_sms
        self.zone_name = zone_name or (lambda _num: '')
        self.panel_state = panel_state or dict
        self.send = send
        self.clock = clock
        self.cooldown = cooldown
        self._last_sent = {}
        self._last_user_action = None       # (qui, instant)
        self._lock = threading.Lock()
        self._queue = None
        self._thread = None

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.categories) or bool(self.sms_targets and
                                                           self.sms_categories)

    def _wanted(self, category) -> bool:
        return ((bool(self.url) and category in self.categories)
                or (bool(self.sms_targets) and category in self.sms_categories))

    # ---------- cycle de vie ----------
    def start(self):
        if self._thread is not None:
            return
        self._queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name='ipeos-notify', daemon=True)
        self._thread.start()

    def stop(self):
        if self._thread is None:
            return
        self._queue.put(None)
        self._thread.join(timeout=HTTP_TIMEOUT_S + 1)
        self._thread = self._queue = None

    def _run(self):
        while True:
            item = self._queue.get()
            if item is None:
                return
            self._deliver(item)

    def _deliver(self, notification) -> bool:
        """Envoie sur chaque canal qui veut cette catégorie. True si au moins un a reçu."""
        category, delivered = notification['category'], False
        if self.url and category in self.categories:
            delivered |= bool(self.send(self.url, notification['message'],
                                        title=notification['title'],
                                        priority=notification['priority'],
                                        tags=notification['tags']))
        if category in self.sms_categories:
            for user, key in self.sms_targets:
                delivered |= bool(self.send_sms(user, key, sms_text(notification)))
        return delivered

    def _dispatch(self, notification):
        if self._queue is not None:
            self._queue.put(notification)
        else:
            self._deliver(notification)

    # ---------- entrées ----------
    def note_user_action(self, who: str):
        """Armement ou réglage sirène demandé depuis l'appli par `who` (origine du
        prochain changement d'état notifié)."""
        with self._lock:
            self._last_user_action = (who, self.clock())

    def handle(self, cid='', label='', zone='', source='', **_ignored):
        """Appelé pour chaque NOUVEL événement de l'historique. Renvoie la notification
        envoyée (dict) ou None."""
        if not self.enabled:
            return None
        notification = self.build(cid or '', label or '', str(zone or ''), source or '')
        if notification is None:
            return None
        key = (cid, str(zone or ''))
        now = self.clock()
        with self._lock:
            last = self._last_sent.get(key)
            if last is not None and now - last < self.cooldown:
                return None
            self._last_sent[key] = now
        self._dispatch(notification)
        return notification

    def test(self, who=''):
        """Notification de test (bouton des Réglages) sur TOUS les canaux configurés.
        Renvoie True si au moins un canal l'a acceptée."""
        notification = {'title': 'IPEOS : test', 'priority': 3, 'tags': 'bell',
                        'message': 'Notification de test envoyée depuis l\'appli%s.'
                        % (' par %s' % who if who else ''), 'category': 'test'}
        delivered = False
        if self.url:
            delivered |= bool(self.send(self.url, notification['message'],
                                        title=notification['title'], priority=3,
                                        tags='bell'))
        for user, key in self.sms_targets:
            delivered |= bool(self.send_sms(user, key, sms_text(notification)))
        return delivered

    # ---------- mise en forme (pure) ----------
    def _zone_text(self, zone: str) -> str:
        if not zone.isdigit():
            return ''
        name = self.zone_name(int(zone)) or ''
        return 'Z%02d %s' % (int(zone), name) if name else 'Zone %d' % int(zone)

    def _origin(self) -> str:
        with self._lock:
            action = self._last_user_action
            self._last_user_action = None
        if action and self.clock() - action[1] <= USER_ACTION_WINDOW_S:
            return 'depuis l\'appli par %s' % action[0]
        return 'au clavier ou par télécommande'

    def build(self, cid: str, label: str, zone: str, source: str):
        category = category_of(cid, source)
        if not category or not self._wanted(category):
            return None
        zone_text = self._zone_text(zone)
        title, message, tags = label, label, TAGS.get(category, '')
        if category == 'alarme':
            state = self.panel_state() or {}
            armed = str(state.get('alarm_status') or '').upper() in ARMED_STATUSES
            siren = state.get('siren_seconds')
            what = P.CID_FR.get(cid, label or 'Alarme')
            if armed and siren == 0:
                title = 'ALARME (sirène coupée)'
            elif armed:
                title = 'ALARME : sirène déclenchée'
            else:
                title = 'Alarme centrale désarmée'
            message = '%s%s' % (what, ' : %s' % zone_text if zone_text else '')
            if armed and siren:
                message += '\nSirène pendant %s s.' % siren
            if not armed:
                message += '\nCentrale désarmée : autoprotection ou zone 24h ?'
        elif category == 'armement':
            tags = ARMING_TAGS.get(cid, '')
            title = 'IPEOS : %s' % label.lower()
            message = '%s %s.' % (label, self._origin())
        elif category == 'technique':
            title = 'IPEOS : %s' % label.lower()
            message = '%s%s' % (label, ' : %s' % zone_text if zone_text else '')
        elif category == 'reglages':
            title = 'IPEOS : réglage modifié'
            message = '%s, %s.' % (label, self._origin().replace(' ou par télécommande', ''))
        elif category == 'securite':
            title = 'IPEOS : incident de sécurité'
        return {'title': title, 'message': message, 'priority': PRIORITY[category],
                'tags': tags, 'category': category}
