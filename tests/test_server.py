"""Tests du connecteur (sans réseau) et de la base SQLite (fichier temporaire).

Lancer :  python -m pytest tests/
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ipeos import protocol as P  # noqa: E402
from ipeos.connector import PanelConnector, _Link  # noqa: E402
from server import db  # noqa: E402

from test_protocol import GETSYS, GETZONE  # noqa: E402


class FakeConn:
    """Socket factice : enregistre les envois."""
    def __init__(self):
        self.sent, self.closed = [], False

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        self.closed = True


def _connector():
    events = []
    panel = PanelConnector('X', on_event=lambda **e: events.append(e))
    return panel, events


def _paired(panel):
    """Simule une poignée de main réussie ; renvoie la connexion factice."""
    conn = FakeConn()
    panel._pair(conn, _Link())
    return conn


def _idle(panel):
    """File vide et aucun balayage en cours (l'appairage en lance un, comme en vrai)."""
    panel._send_queue.clear()
    panel._zone_scan_alive_at, panel._zone_rescan_pending = None, False


def _status(label):
    return '<Root><Host><GetAlarmStatus><DevStatus>TYP,%s|0</DevStatus></GetAlarmStatus>' % label


# ---- état / événements ----
def test_alarm_status_transition_emits_event_once():
    panel, events = _connector()
    panel._on_response(_status('DISARM'))        # 1er relevé : pas d'événement
    panel._on_response(_status('ARM'))
    panel._on_response(_status('ARM'))           # pas de transition
    assert [e['cid'] for e in events] == ['3401']
    assert panel.snapshot()['alarm_status_fr'] == 'Armé (total)'


def test_repeated_state_events_are_all_kept():
    # Deux armements avec la même heure centrale = deux faits distincts.
    panel, events = _connector()
    for label in ('DISARM', 'ARM', 'DISARM', 'ARM'):
        panel._on_response(_status(label))
    assert [e['cid'] for e in events] == ['3401', '1401', '3401']
    assert len(panel.snapshot()['events']) == 3


def test_byway_rising_alarm_edge():
    panel, events = _connector()
    byway = '<GetByWay><Offset>S32,0,40|0</Offset><L2>S32,0,255|%d</L2></GetByWay>'
    panel._on_response(byway % 1)
    panel._on_response(byway % 3)                # in_use + alarm -> intrusion zone 3
    panel._on_response(byway % 3)
    assert [(e['cid'], e['zone']) for e in events] == [('1132', '3')]


def test_sys_and_zone_responses_update_snapshot():
    panel, events = _connector()
    _paired(panel)
    panel._on_response(GETSYS)
    panel._on_response(GETZONE)
    snap = panel.snapshot()
    assert (snap['siren_seconds'], snap['in_delay'], snap['out_delay']) == (180, 10, 20)
    assert snap['zones'][9]['voice_mode'] == 'muet'
    assert panel.set_sys({'AlarmTime': 0}) is True
    assert panel.set_zone_voice(9, 'continu') is True
    panel._on_response(GETSYS.replace('|180<', '|0<'))
    assert events[-1]['label'] == 'Sirène coupée'


# ---- sûreté des écritures ----
def test_writes_refused_when_disconnected():
    panel, _ = _connector()
    panel._on_response(GETSYS)                   # config en cache mais pas de lien
    panel._on_response(GETZONE)
    assert panel.set_alarm('ARM') is False
    assert panel.set_sys({'AlarmTime': 0}) is False
    assert panel.set_zone_voice(9, 'continu') is False
    assert panel.request_temperature() is False
    assert not panel._send_queue                 # rien en attente d'envoi différé


def test_writes_refused_until_reread_on_new_connection():
    panel, _ = _connector()
    _paired(panel)
    panel._on_response(GETSYS)
    panel._on_response(GETZONE)
    _paired(panel)                               # reconnexion : cache considéré périmé
    assert panel.set_sys({'AlarmTime': 0}) is False
    assert panel.set_zone_voice(9, 'continu') is False
    panel._on_response(GETSYS)
    assert panel.set_sys({'AlarmTime': 0}) is True


def test_disconnect_clears_queue():
    panel, _ = _connector()
    conn = _paired(panel)
    assert panel.set_alarm('ARM') is True
    panel._close(conn)
    assert not panel._send_queue and not panel.snapshot()['connected']
    assert panel.set_alarm('ARM') is False


def test_replaced_connection_no_longer_sends():
    panel, _ = _connector()
    old = _paired(panel)
    new = _paired(panel)
    assert old.closed
    assert panel._pop_command(old) is None
    assert panel._pop_command(new) is not None
    panel._close(old)                            # fermeture tardive de l'ancien thread
    assert panel.snapshot()['connected']         # ne déconnecte pas la nouvelle


def test_seq_wraps_on_four_digits():
    panel, _ = _connector()
    conn = _paired(panel)
    panel._seq = P.SEQ_MAX - 1
    seqs = [panel._pop_command(conn)[1] for _ in range(3)]
    assert seqs == [P.SEQ_MAX, 1, 2]


def test_link_health_reports_wrap_validation():
    panel, _ = _connector()
    conn = _paired(panel)
    assert panel.link_health()['verdict'].startswith('PROBLÈME')   # rien reçu encore
    panel._seq = P.SEQ_MAX
    panel._send_next_command(conn, panel_link(), now=1e12)          # seq -> 1
    health = panel.link_health()
    assert health['seq_wraps'] == 1 and not health['wrap_validated']
    panel._on_frame(conn, None, '@ieM', GETSYS)                     # la centrale répond
    health = panel.link_health()
    assert health['wrap_validated'] and health['verdict'].startswith('OK')
    assert 'validé' in health['verdict']


def panel_link():
    return _Link()


def test_zone_pagination_stops_if_panel_ignores_offset():
    panel, _ = _connector()
    _paired(panel)
    _idle(panel)
    page = ('<GetZone><Total>S32,0,40|40</Total><Offset>S32,0,40|0</Offset>'
            '<L0><Type>TYP,DE|1</Type></L0><L1><Type>TYP,DE|1</Type></L1></GetZone>')
    panel._start_zone_scan()
    panel._send_queue.clear()
    panel._on_response(page)                     # -> demande l'offset 2
    panel._on_response(page)                     # renvoie encore l'offset 0 -> stop
    assert list(panel._send_queue) == [P.host_get('GetZone', 2)]


def test_overlapping_zone_scans_are_serialized():
    # Une écriture relance un balayage pendant qu'un autre est en cours : le second
    # doit attendre la fin du premier, puis repartir de la page 0 (pas de coupure).
    panel, _ = _connector()
    _paired(panel)
    _idle(panel)
    page = ('<GetZone><Total>S32,0,40|6</Total><Offset>S32,0,40|%d</Offset>'
            '<L0><Type>TYP,DE|1</Type></L0><L1><Type>TYP,DE|1</Type></L1></GetZone>')
    panel._start_zone_scan()
    panel._on_response(page % 0)                  # -> page 2
    panel._start_zone_scan()                      # demandé pendant le balayage
    assert list(panel._send_queue) == [P.host_get('GetZone', 0), P.host_get('GetZone', 2)]
    panel._send_queue.clear()
    panel._on_response(page % 2)                  # -> page 4
    panel._on_response(page % 4)                  # fin (Total = 6) -> relance en attente
    assert list(panel._send_queue) == [P.host_get('GetZone', 4), P.host_get('GetZone', 0)]
    panel._send_queue.clear()
    for offset in (0, 2, 4):                      # le second balayage va jusqu'au bout
        panel._on_response(page % offset)
    assert list(panel._send_queue) == [P.host_get('GetZone', 2), P.host_get('GetZone', 4)]


def test_lookalike_responses_are_not_zone_lists():
    # GetZoneName contient « GetZone » : ne doit pas être pris pour une liste de zones.
    panel, _ = _connector()
    panel._on_response('<Root><Host><GetZoneName><Offset>S32,0,40|0</Offset>'
                       '<L0><Name>STR,4|Faux</Name></L0></GetZoneName></Host></Root>')
    assert panel.snapshot()['zones'] == {}


def test_bad_frame_does_not_kill_link():
    panel, _ = _connector()
    panel._on_response = lambda xml: 1 / 0       # handler qui plante
    panel._on_frame(FakeConn(), None, '@ieM', '<x/>')   # ne doit pas lever


# ---- appairage (A1) ----
PAIR_OK = '<Root><Pair><Device><Id>STR,1|X</Id></Device></Pair></Root>'
PAIR_BAD = '<Root><Pair><Device><Id>STR,5|EVIL1</Id></Device></Pair></Root>'


def test_pairing_accepts_expected_id():
    panel, _ = _connector()                       # central_id = 'X'
    link = _Link()
    panel._on_frame(FakeConn(), link, '@naP', PAIR_OK)
    assert link.paired and panel.snapshot()['connected']


def test_pairing_refuses_foreign_id_and_keeps_real_panel():
    panel, _ = _connector()
    real = _paired(panel)
    intruder_link = _Link()
    try:
        panel._on_frame(FakeConn(), intruder_link, '@naP', PAIR_BAD)
    except ConnectionRefusedError:
        pass
    else:
        raise AssertionError('un Id inconnu doit être refusé')
    assert not intruder_link.paired
    assert panel._conn is real and not real.closed       # la vraie centrale reste en place
    health = panel.link_health()
    assert health['refused_pairings'] == 1 and health['last_refused_id'] == 'EVIL1'


# ---- horloge monotone (P1) ----
def test_first_keepalive_sent_whatever_the_uptime():
    # Avec time.monotonic(), « maintenant » peut valoir quelques secondes après le boot :
    # les horloges initiales (-inf) garantissent un premier envoi immédiat.
    panel, _ = _connector()
    conn = FakeConn()
    panel._send_keepalive(conn, _Link(), now=3.0)
    assert conn.sent == [P.KEEPALIVE]


# ---- persistance asynchrone (P2) ----
def test_events_persisted_off_the_panel_thread():
    import queue
    import threading
    seen = []
    done = threading.Event()

    def slow_sink(**event):
        seen.append((event['cid'], threading.current_thread().name))
        done.set()

    panel = PanelConnector('X', on_event=slow_sink)
    panel._event_sink = queue.SimpleQueue()
    worker = threading.Thread(target=panel._drain_events, name='drain', daemon=True)
    worker.start()
    panel._emit_state_event('3401', 'Armement')
    assert done.wait(2)
    assert seen == [('3401', 'drain')]
    panel._event_sink.put(None)
    worker.join(2)
    assert not worker.is_alive()


# ---- connexions non appairées limitées (P3) ----
def test_pending_slot_released_once():
    from ipeos.connector import MAX_PENDING_CONNECTIONS
    panel, _ = _connector()
    for _ in range(MAX_PENDING_CONNECTIONS):
        assert panel._pending_slots.acquire(blocking=False)
    assert not panel._pending_slots.acquire(blocking=False)     # plein : refusé
    link = _Link(holds_pending_slot=True)
    panel._pair(FakeConn(), link)                               # appairée : libère
    panel._release_pending_slot(link)                           # 2e appel : sans effet
    assert panel._pending_slots.acquire(blocking=False)
    assert not panel._pending_slots.acquire(blocking=False)


# ---- surveillance du lien (A3) ----
def test_link_watcher_alerts_once_after_two_failed_checks():
    from server.link_watch import MSG_DOWN, MSG_UP, LinkWatcher
    watcher = LinkWatcher(alert_after=2)
    observed = [watcher.observe(ok) for ok in (True, False, False, False, True, True)]
    assert observed == [None, None, MSG_DOWN, None, MSG_UP, None]
    flap = LinkWatcher(alert_after=2)
    assert [flap.observe(ok) for ok in (False, True, False, True)] == [None] * 4


def test_send_alert_never_raises():
    from server.link_watch import send_alert
    assert send_alert('http://127.0.0.1:9/inaccessible', 'test') is False


# ---- configuration (M3) ----
def test_settings_from_env():
    from server.config import Settings
    s = Settings.from_env({'IPEOS_CENTRAL_ID': 'ABC', 'IPEOS_PANEL_PORT': '19000',
                           'IPEOS_ALERT_URL': ' https://ntfy.sh/x ', 'IPEOS_LOG_LEVEL': 'debug'})
    assert (s.central_id, s.panel_port, s.alert_url, s.log_level) == (
        'ABC', 19000, 'https://ntfy.sh/x', 'DEBUG')
    assert Settings.from_env({}) == Settings()


# ---- base ----
def test_db_zones_and_events():
    with tempfile.TemporaryDirectory() as tmp:
        db.init(os.path.join(tmp, 'test.db'))
        assert db.set_zone(1, name='Cuisine')['name'] == 'Cuisine'
        assert db.set_zone(1, kind='ouverture') == {
            'num': 1, 'name': 'Cuisine', 'location': '', 'kind': 'ouverture'}
        assert db.add_event(cid='3401', label='Armement', ptime='t1') is True
        assert db.add_event(cid='3401', label='Armement', ptime='t1') is False  # push doublon
        # événements d'état : jamais fusionnés, même heure centrale vide
        assert db.add_event(cid='3401', ptime='', source='state') is True
        assert db.add_event(cid='3401', ptime='', source='state') is True
        assert len(db.get_events(10)) == 3


def test_db_migrates_old_unique_index():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'old.db')
        conn = sqlite3.connect(path)
        conn.execute("""CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT,
            rts REAL NOT NULL, ptime TEXT DEFAULT '', cid TEXT DEFAULT '',
            label TEXT DEFAULT '', zone TEXT DEFAULT '', source TEXT DEFAULT 'push')""")
        conn.execute('CREATE UNIQUE INDEX ux_events ON events (ptime, cid, zone)')
        conn.execute("INSERT INTO events (rts, ptime, cid) VALUES (1, 't', '3401')")
        conn.commit()
        conn.close()
        db.init(path)
        db.init(path)                            # idempotent
        assert db.add_event(cid='3401', ptime='t', source='state') is True
        assert len(db.get_events(10)) == 2


def test_db_prunes_old_events():
    with tempfile.TemporaryDirectory() as tmp:
        db.init(os.path.join(tmp, 'prune.db'))
        old_max, old_every = db.MAX_EVENTS, db.PRUNE_EVERY
        db.MAX_EVENTS, db.PRUNE_EVERY = 5, 10
        try:
            for _ in range(20):
                db.add_event(cid='x', source='state')
        finally:
            db.MAX_EVENTS, db.PRUNE_EVERY = old_max, old_every
        assert len(db.get_events(100)) <= 10


if __name__ == '__main__':
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and callable(fn):
            fn()
            print('ok', name)


# ---- durcissement du port de la centrale (audit de sécurité, V2) ----
class PeerConn(FakeConn):
    """Socket factice avec une adresse distante."""
    def __init__(self, ip):
        super().__init__()
        self.ip = ip


def _pair_from(panel, ip):
    conn = PeerConn(ip)
    panel._on_frame(conn, _Link(peer_ip=ip), '@naP', PAIR_OK)
    return conn


def _security_labels(events):
    return [e['label'] for e in events if e['source'] == 'security']


def test_working_link_is_not_replaced_from_another_ip():
    panel, events = _connector()
    real = _pair_from(panel, '192.0.2.10')
    panel._on_frame(real, None, '@ieM', _status('DISARM'))        # le lien répond
    try:
        _pair_from(panel, '192.0.2.66')
    except ConnectionRefusedError:
        pass
    else:
        raise AssertionError('un appairage concurrent doit être refusé')
    assert panel._conn is real and not real.closed
    assert _security_labels(events) == ['Appairage concurrent refusé (192.0.2.66)']


def test_reconnection_from_same_ip_or_after_silence_is_accepted():
    panel, _ = _connector()
    first = _pair_from(panel, '192.0.2.10')
    panel._on_frame(first, None, '@ieM', _status('DISARM'))
    second = _pair_from(panel, '192.0.2.10')                  # même adresse : OK
    assert panel._conn is second
    panel._last_response_ts -= 60                                 # lien muet depuis 60 s
    third = _pair_from(panel, '192.0.2.200')                   # ex. nouveau bail DHCP
    assert panel._conn is third


def test_security_events_are_rate_limited():
    panel, events = _connector()
    for _ in range(5):
        panel._security_event('Connexion refusée sur le port de la centrale', '10.0.0.9')
    panel._security_event('Connexion refusée sur le port de la centrale', '10.0.0.10')
    assert len(_security_labels(events)) == 2


def test_unknown_id_is_traced():
    panel, events = _connector()
    try:
        panel._on_frame(PeerConn('10.0.0.9'), _Link(peer_ip='10.0.0.9'), '@naP', PAIR_BAD)
    except ConnectionRefusedError:
        pass
    assert _security_labels(events) == ['Appairage refusé (Id inconnu) (10.0.0.9)']


def test_port_refuses_unlisted_addresses_before_taking_a_slot():
    import socket
    import time
    from ipeos.connector import MAX_PENDING_CONNECTIONS
    events = []
    panel = PanelConnector('X', host='127.0.0.1', port=0, allowed_ips={'192.0.2.10'},
                           on_event=lambda **e: events.append(e))
    panel.start()
    try:
        port = panel._server.getsockname()[1]
        clients = [socket.create_connection(('127.0.0.1', port)) for _ in range(6)]
        for c in clients:                              # fermées aussitôt par le serveur
            c.settimeout(2)
            assert c.recv(16) == b''
            c.close()
        for _ in range(MAX_PENDING_CONNECTIONS):       # aucun créneau consommé
            assert panel._pending_slots.acquire(blocking=False)
        deadline = time.time() + 2
        while not events and time.time() < deadline:
            time.sleep(0.02)
        assert [e['cid'] for e in events] == ['SECURITE']   # un seul événement (limité)
    finally:
        panel.stop()
