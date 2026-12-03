#!/usr/bin/env python3
"""Simulated Meian / iAlarm panel, to run and develop open-ipeos without hardware.

It behaves like a real Atlantic'S IPEOS panel in "app server" mode: it connects to
the server (TCP 18034), announces itself with an @naP pairing frame, answers the
@ieM commands the server sends (status, zones, settings, temperature, writes) and
pushes an @alA "mains OK" heartbeat every 10 s. Zone names are fictional.

Usage (two terminals, from the repository root):

    IPEOS_CENTRAL_ID=DEMO000001 .venv/bin/python -m server.app
    .venv/bin/python tools/fake_panel.py            # --host / --port / --id

Then open http://localhost:8080. Only the commands open-ipeos uses are simulated;
the answers follow the frame and field formats observed on a real panel.
"""
import argparse
import re
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ipeos import protocol as P  # noqa: E402

DEFAULT_ID = 'DEMO000001'

# (name, type token, voice token, GetByWay bits) — fictional demo installation.
DEMO_ZONES = [
    ('Entrée', 'TYP,DE|1', 'TYP,CX|1', 1),
    ('Salon', 'TYP,IN|3', 'TYP,CX|1', 1),
    ('Cuisine', 'TYP,IN|3', 'TYP,CX|1', 1),
    ('Couloir', 'TYP,IN|3', 'TYP,NO|3', 1),
    ('Chambre 1', 'TYP,IN|3', 'TYP,CX|1', 1),
    ('Chambre 2', 'TYP,IN|3', 'TYP,MC|2', 17),          # in use + low battery
    ('Porte garage', 'TYP,SI|2', 'TYP,CX|1', 1),
    ('Fenêtre salon', 'TYP,SI|2', 'TYP,CX|1', 1),
]

SYS_DEFAULTS = {
    'InDelay': 'S32,0,255|20', 'OutDelay': 'S32,0,255|30', 'AlarmTime': 'S32,0,255|180',
    'WlLoss': 'S32,0,255|0', 'AcLoss': 'S32,0,255|0', 'ComLoss': 'S32,0,255|0',
    'ArmVoice': 'BOL|T', 'ArmReport': 'BOL|T', 'ForceArm': 'BOL|F',
    'DoorCheck': 'BOL|F', 'BreakCheck': 'BOL|F', 'AlarmLimit': 'BOL|F',
}

BYWAY_PAGE = 10     # GetByWay answers 10 zones per page
ZONE_PAGE = 2       # GetZone answers 2 zones per page (as the real panel does)
_RE_COMMAND = re.compile(r'<Root><Host><(\w+)>')


def raw_frame(magic: bytes, xml: str, seq: int = 0) -> bytes:
    """Frame as sent BY the panel: @naP / @alA have their own header and trailer."""
    body = P.xor_cipher(xml.encode())
    if magic == b'@ieM':
        return b'@ieM%04d%04d0000' % (len(body), seq) + body + b'%04d' % seq
    trailer = b'FFFF' if magic == b'@alA' else b'0000'
    return magic + b'%04d00000000' % len(body) + body + trailer


class FakePanel:
    """In-memory panel state + the TCP client loop that talks to the server."""

    def __init__(self, panel_id=DEFAULT_ID, host='127.0.0.1', port=18034):
        self.panel_id, self.host, self.port = panel_id, host, port
        self.status = 'DISARM'
        self.sys = dict(SYS_DEFAULTS)
        self.temperature = '20.5'
        self.zones = {}                         # num -> dict(name, type, voice, bits)
        for num, (name, typ, voice, bits) in enumerate(DEMO_ZONES, start=1):
            self.zones[num] = {'name': name, 'type': typ, 'voice': voice, 'bits': bits}
        self.lock = threading.Lock()
        self.stopped = threading.Event()

    # ---------- state helpers (usable from a script or a test) ----------
    def set_zone_bits(self, num, bits):
        with self.lock:
            self.zones[num]['bits'] = bits

    # ---------- command handlers ----------
    def answer(self, xml: str):
        """XML answer to a server command, or None for an unknown command."""
        match = _RE_COMMAND.search(xml)
        if not match:
            return None
        cmd = match.group(1)
        handler = getattr(self, '_cmd_' + cmd, None)
        with self.lock:
            inner = handler(xml) if handler else ''
        return '<Root><Host><%s>%s<Err>ERR|00</Err></%s></Host></Root>' % (cmd, inner, cmd)

    def _cmd_GetAlarmStatus(self, xml):
        code = P.ALARM_ACTIONS.get(self.status, 1)
        return P.tag('DevStatus', 'TYP,%s|%d' % (self.status, code))

    def _cmd_SetAlarmStatus(self, xml):
        label = P.typ_label('DevStatus', xml)
        if label in ('ARM', 'STAY', 'DISARM'):
            self.status = label
        elif label == 'CLEAR':
            for zone in self.zones.values():
                zone['bits'] &= ~2
        return ''

    def _page(self, offset, count, ln_max):
        return (P.tag('Total', 'S32,0,%d|%d' % (P.MAX_ZONES, P.MAX_ZONES))
                + P.tag('Offset', 'S32,0,%d|%d' % (P.MAX_ZONES, offset))
                + P.tag('Ln', 'S32,0,%d|%d' % (ln_max, count)))

    def _cmd_GetByWay(self, xml):
        offset = P.parse_offset(xml)
        nums = range(offset + 1, min(offset + BYWAY_PAGE, P.MAX_ZONES) + 1)
        items = ''.join(P.tag('L%d' % i, 'S32,0,255|%d' % self.zones.get(n, {}).get('bits', 0))
                        for i, n in enumerate(nums))
        return self._page(offset, len(nums), BYWAY_PAGE) + items

    def _zone_block(self, num):
        zone = self.zones.get(num)
        if zone is None:
            return (P.tag('Type', 'TYP,NO|0') + P.tag('Voice', 'TYP,CX|1')
                    + P.tag('Name', 'STR,16|') + P.tag('Bell', 'BOL|F'))
        return (P.tag('Type', zone['type']) + P.tag('Voice', zone['voice'])
                + P.tag('Name', 'STR,16|%s' % zone['name']) + P.tag('Bell', 'BOL|F'))

    def _cmd_GetZone(self, xml):
        offset = P.parse_offset(xml)
        nums = range(offset + 1, min(offset + ZONE_PAGE, P.MAX_ZONES) + 1)
        items = ''.join(P.tag('L%d' % i, self._zone_block(n)) for i, n in enumerate(nums))
        return self._page(offset, len(nums), BYWAY_PAGE) + items

    def _cmd_SetZone(self, xml):
        num = int(P.field('Pos', xml)) + 1               # <Pos> is 0-based
        zone = self.zones.setdefault(num, {'name': '', 'type': 'TYP,DE|1',
                                           'voice': 'TYP,CX|1', 'bits': 1})
        for name, key in (('Type', 'type'), ('Voice', 'voice')):
            if P.raw_field(name, xml):
                zone[key] = P.raw_field(name, xml)
        if P.raw_field('Name', xml):
            zone['name'] = P.field('Name', xml)
        return ''

    def _cmd_GetSys(self, xml):
        return ''.join(P.tag(name, self.sys[name]) for name in P.SYS_FIELDS)

    def _cmd_SetSys(self, xml):
        self.sys.update(P.parse_sys(xml))
        return ''

    def _cmd_GetTemperature(self, xml):
        return P.tag('Temperature', 'STR,4|%s' % self.temperature) + P.tag('Unit')

    # ---------- network loop ----------
    def _pair_frame(self):
        device = (P.tag('Id', 'STR,%d|%s' % (len(self.panel_id), self.panel_id))
                  + P.tag('Pwd', 'STR,8|00000000') + P.tag('DevVersion', 'STR,9|SIMULATOR')
                  + P.tag('DevType', 'S32,0,255|1'))
        return raw_frame(b'@naP', '<Root><Pair>%s</Pair></Root>' % P.tag('Device', device))

    def _heartbeat_frame(self):
        now = time.strftime('%Y.%m.%d.%H.%M.%S')
        alarm = (P.tag('Cid', 'STR,4|3301') + P.tag('Content', 'STR,10|Secteur OK')
                 + P.tag('Zone', 'S32,0,99|0') + P.tag('Name', 'STR,11|TCPIP_PANEL')
                 + P.tag('Time', 'DTA|%s' % now))
        return raw_frame(b'@alA', '<Root><Host>%s</Host></Root>' % P.tag('Alarm', alarm))

    def run_once(self):
        """One connection to the server, until it closes. Returns on disconnect."""
        with socket.create_connection((self.host, self.port), timeout=5) as sock:
            sock.settimeout(1)
            sock.sendall(self._pair_frame())
            buf, last_push = b'', time.monotonic()
            while not self.stopped.is_set():
                if time.monotonic() - last_push > 10:
                    sock.sendall(self._heartbeat_frame())
                    last_push = time.monotonic()
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    return
                frames, buf = P.parse_frames(buf + data)
                for magic, xml, raw in frames:
                    if magic != '@ieM' or '<Pair>' in xml:
                        continue                 # keepalive or pairing ack
                    seq = int(raw[8:12])
                    reply = self.answer(xml)
                    if reply is not None:
                        sock.sendall(raw_frame(b'@ieM', reply, seq))

    def run_forever(self):
        while not self.stopped.is_set():
            try:
                self.run_once()
            except OSError as exc:
                print('fake panel: %s, retrying in 3 s' % exc, file=sys.stderr)
            self.stopped.wait(3)

    def start(self):
        thread = threading.Thread(target=self.run_forever, daemon=True)
        thread.start()
        return thread


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--host', default='127.0.0.1', help='open-ipeos server address')
    parser.add_argument('--port', type=int, default=18034, help='panel port of the server')
    parser.add_argument('--id', default=DEFAULT_ID, help='panel Id announced at pairing')
    args = parser.parse_args(argv)
    print('fake panel %s -> %s:%d (Ctrl+C to stop)' % (args.id, args.host, args.port))
    panel = FakePanel(args.id, args.host, args.port)
    try:
        panel.run_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
