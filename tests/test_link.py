"""Test de bout en bout du lien avec la centrale, sur une VRAIE socket TCP.

Une centrale simulée (thread) se connecte au connecteur, s'appaire et répond aux commandes
comme la vraie : on vérifie la boucle réseau complète (réception, découpage des trames y
compris coupées entre deux envois, keepalive, lectures périodiques, envoi espacé, écriture,
déconnexion, arrêt). Temporisations raccourcies pour que le test dure quelques secondes.
"""
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ipeos import protocol as P  # noqa: E402
from ipeos.connector import PanelConnector  # noqa: E402

from test_protocol import GETSYS, GETZONE  # noqa: E402

PANEL_ID = 'ID-TEST'
PAIR = '<Root><Pair><Device><Id>STR,7|%s</Id></Device></Pair></Root>' % PANEL_ID
STATUS = ('<Root><Host><GetAlarmStatus><DevStatus>TYP,%s|1</DevStatus>'
          '<Err></Err></GetAlarmStatus></Host></Root>')
BYWAY = ('<Root><Host><GetByWay><Total>S32,0,40|40</Total><Offset>S32,0,40|%d</Offset>'
         '%s<Err></Err></GetByWay></Host></Root>')


def wait_for(predicate, timeout=5.0, step=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


class SimulatedPanel(threading.Thread):
    """Centrale simulée : appairage, réponses aux lectures, trace de ce qu'elle reçoit."""

    def __init__(self, port):
        super().__init__(daemon=True)
        self.sock = socket.create_connection(('127.0.0.1', port))
        self.sock.settimeout(0.2)
        self.received = []          # (magic, xml) reçus du serveur, dans l'ordre
        self.seqs = []              # numéros de séquence des trames @ieM reçues
        self.status = 'DISARM'
        self.stop_flag = threading.Event()

    def send(self, frame, split=False):
        if split:                   # trame coupée en deux envois (cas réel du TCP)
            self.sock.sendall(frame[:7])
            time.sleep(0.05)
            frame = frame[7:]
        self.sock.sendall(frame)

    def run(self):
        self.send(P.encode_frame(PAIR).replace(b'@ieM', b'@naP', 1))
        buf = b''
        while not self.stop_flag.is_set():
            try:
                data = self.sock.recv(8192)
            except socket.timeout:
                continue
            except OSError:
                return
            if not data:
                return
            frames, buf = P.parse_frames(buf + data)
            for magic, xml, raw in frames:
                self.received.append((magic, xml))
                if magic == '@ieM' and len(raw) >= 20:
                    self.seqs.append(int(raw[8:12]))
                self.answer(xml)

    def answer(self, xml):
        if '<GetAlarmStatus>' in xml:
            self.send(P.encode_frame(STATUS % self.status), split=True)
        elif '<SetAlarmStatus>' in xml:
            self.status = P.typ_label('DevStatus', xml)
            self.send(P.encode_frame(xml))                       # écho, comme la vraie
        elif '<GetByWay>' in xml:
            offset = P.parse_offset(xml)
            zones = '<L2>S32,0,255|3</L2>' if offset == 0 else ''  # zone 3 : en service + alarme
            self.send(P.encode_frame(BYWAY % (offset, zones)))
        elif '<GetZone>' in xml:
            self.send(P.encode_frame(GETZONE))
        elif '<GetSys>' in xml:
            self.send(P.encode_frame(GETSYS))

    def commands(self, name):
        return [xml for magic, xml in self.received if '<%s>' % name in xml]

    def close(self):
        self.stop_flag.set()
        self.sock.close()


def test_full_link_with_simulated_panel():
    events = []
    panel = PanelConnector(PANEL_ID, host='127.0.0.1', port=0, refresh=0.2, spacing=0.02,
                           keepalive=0.3, on_event=lambda **e: events.append(e))
    panel.start()
    port = panel._server.getsockname()[1]
    simulated = SimulatedPanel(port)
    simulated.start()
    try:
        # Appairage, puis lectures : état d'armement, zones (GetByWay, GetZone), GetSys.
        assert wait_for(lambda: panel.snapshot()['connected'])
        ack = next(xml for magic, xml in simulated.received if '<Pair>' in xml)
        assert '<Id>STR,7|%s</Id>' % PANEL_ID in ack
        assert wait_for(lambda: panel.snapshot()['alarm_status'] == 'DISARM')
        assert wait_for(lambda: 'alarm' in panel.snapshot()['zones'].get(3, {}).get('flags', []))
        assert wait_for(lambda: panel.snapshot()['siren_seconds'] == 180)
        assert wait_for(lambda: panel.snapshot()['zones'].get(9, {}).get('voice_mode') == 'muet')
        assert wait_for(lambda: panel.link_health()['responding'])
        assert wait_for(lambda: any(e['cid'] == '1132' and e['zone'] == '3' for e in events))

        # Keepalive périodique, numéros de séquence croissants, lectures répétées.
        assert wait_for(lambda: sum(m == '%maI' for m, _ in simulated.received) >= 2)
        assert wait_for(lambda: len(simulated.commands('GetAlarmStatus')) >= 3)
        assert simulated.seqs == sorted(simulated.seqs) and len(set(simulated.seqs)) > 3

        # Écriture : armement, appliqué par la centrale puis relu (événement de transition).
        assert panel.set_alarm('ARM') is True
        assert wait_for(lambda: simulated.commands('SetAlarmStatus'))
        assert 'TYP,ARM|0' in simulated.commands('SetAlarmStatus')[0]
        assert wait_for(lambda: panel.snapshot()['alarm_status'] == 'ARM')
        assert wait_for(lambda: any(e['cid'] == '3401' for e in events))

        # Déconnexion de la centrale : lien perdu, plus aucune écriture acceptée.
        simulated.close()
        assert wait_for(lambda: not panel.snapshot()['connected'])
        assert panel.set_alarm('DISARM') is False
        assert not panel._send_queue
    finally:
        simulated.close()
        panel.stop()

    # Arrêt : le port n'accepte plus de connexion.
    try:
        socket.create_connection(('127.0.0.1', port), timeout=1).close()
    except OSError:
        pass
    else:
        raise AssertionError('le port de la centrale doit être fermé après stop()')


def test_reconnection_after_panel_restart():
    panel = PanelConnector(PANEL_ID, host='127.0.0.1', port=0, refresh=0.2, spacing=0.02,
                           keepalive=0.3)
    panel.start()
    port = panel._server.getsockname()[1]
    try:
        first = SimulatedPanel(port)
        first.start()
        assert wait_for(lambda: panel.snapshot()['alarm_status'] == 'DISARM')
        first.close()                                   # redémarrage de la centrale
        assert wait_for(lambda: not panel.snapshot()['connected'])
        second = SimulatedPanel(port)
        second.status = 'STAY'
        second.start()
        assert wait_for(lambda: panel.snapshot()['connected'])
        assert wait_for(lambda: panel.snapshot()['alarm_status'] == 'STAY')
        second.close()
    finally:
        panel.stop()
