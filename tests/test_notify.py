"""Tests des notifications d'événements (server/notify.py) : choix des événements,
mise en forme (sirène en priorité), anti-rafale, origine de l'armement, envoi HTTP."""
import http.server
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ipeos import protocol as P  # noqa: E402
from ipeos.connector import PanelConnector  # noqa: E402
from server import notify  # noqa: E402
from server.notify import (CATEGORIES, DEFAULT_CATEGORIES, Notifier,  # noqa: E402
                           category_of, parse_categories, parse_free_sms, send_push)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(state=None, categories=DEFAULT_CATEGORIES, names=None):
    sent, clock = [], Clock()

    def send(url, message, **kw):
        sent.append({'url': url, 'message': message, **kw})
        return True

    notifier = Notifier('https://ntfy.sh/t', categories,
                        zone_name=lambda n: (names or {8: 'Salon'}).get(n, ''),
                        panel_state=lambda: state if state is not None else
                        {'alarm_status': 'ARM', 'siren_seconds': 180},
                        send=send, clock=clock)
    return notifier, sent, clock


def test_categories():
    assert category_of('1132', 'state') == 'alarme'
    assert category_of('1137', 'push') == 'alarme'
    assert category_of('3401', 'state') == 'armement'
    assert category_of('1384', 'state') == 'technique'
    assert category_of('SIREN0', 'state') == 'reglages'
    assert category_of('SECURITE', 'security') == 'securite'
    assert category_of('ACTION', 'user') == ''
    assert parse_categories('') == DEFAULT_CATEGORIES
    assert parse_categories('Armement, alarme') == ('alarme', 'armement')
    assert parse_categories('toutes') == CATEGORIES
    assert parse_categories('aucune') == ()
    with pytest.raises(ValueError):
        parse_categories('alarme,sms')


def test_siren_triggered_is_urgent_with_zone_name():
    notifier, sent, _ = make()
    notifier.handle(cid='1132', label='Intrusion', zone='8', source='state')
    assert sent == [{'url': 'https://ntfy.sh/t', 'title': 'ALARME : sirène déclenchée',
                     'message': 'Intrusion : Z08 Salon\nSirène pendant 180 s.',
                     'priority': 5, 'tags': 'rotating_light'}]


def test_alarm_with_siren_off_or_disarmed():
    notifier, sent, _ = make({'alarm_status': 'STAY', 'siren_seconds': 0})
    notifier.handle(cid='1132', label='Intrusion', zone='3', source='state')
    assert sent[0]['title'] == 'ALARME (sirène coupée)'
    assert sent[0]['message'] == 'Intrusion : Zone 3'
    notifier, sent, _ = make({'alarm_status': 'DISARM', 'siren_seconds': 180})
    notifier.handle(cid='1132', label='Intrusion', zone='8', source='state')
    assert sent[0]['title'] == 'Alarme centrale désarmée'
    assert 'autoprotection' in sent[0]['message']


def test_repeat_is_throttled_per_zone():
    notifier, sent, clock = make()
    for zone in ('8', '8', '3'):
        notifier.handle(cid='1132', label='Intrusion', zone=zone, source='state')
    assert len(sent) == 2
    clock.now += 61
    notifier.handle(cid='1132', label='Intrusion', zone='8', source='state')
    assert len(sent) == 3


def test_arming_origin():
    notifier, sent, clock = make()
    notifier.note_user_action('Sam')
    clock.now += 5
    notifier.handle(cid='3401', label='Armement', source='state')
    assert sent[-1]['message'] == 'Armement depuis l\'appli par Sam.'
    assert sent[-1]['tags'] == 'lock' and sent[-1]['priority'] == 3
    # L'action appli est consommée : le désarmement suivant vient d'ailleurs.
    notifier.handle(cid='1401', label='Désarmement', source='state')
    assert sent[-1]['message'] == 'Désarmement au clavier ou par télécommande.'
    notifier.note_user_action('Camille')
    clock.now += 120
    notifier.handle(cid='3441', label='Armement partiel', source='state')
    assert sent[-1]['message'].endswith('au clavier ou par télécommande.')


def test_filtered_categories_and_disabled():
    notifier, sent, _ = make(categories=('alarme',))
    notifier.handle(cid='3401', label='Armement', source='state')
    notifier.handle(cid='ACTION', label='Armement total demandé (Sam)', source='user')
    notifier.handle(cid='SECURITE', label='connexion refusée', source='security')
    assert sent == []
    notifier.url = ''
    assert notifier.handle(cid='1132', label='Intrusion', zone='8', source='state') is None


def test_worker_thread_sends():
    notifier, sent, _ = make()
    notifier.start()
    notifier.handle(cid='1132', label='Intrusion', zone='8', source='state')
    notifier.stop()
    assert len(sent) == 1


def test_connector_emits_zone_alarm_and_new_faults_only():
    events = []
    panel = PanelConnector('X', on_event=lambda **e: events.append(e))
    byway = ('<Root><Host><GetByWay><Total>S32,0,40|40</Total><Offset>S32,0,40|0</Offset>'
             '<Ln>S32,0,10|2</Ln><L0>S32,0,255|%d</L0><L1>S32,0,255|%d</L1>'
             '<Err></Err></GetByWay></Host></Root>')
    panel._on_response(byway % (1 | 16, 1))       # 1re lecture : pile faible déjà là
    assert events == []
    panel._on_response(byway % (1 | 16, 1 | 2 | 32))
    assert [(e['cid'], e['zone']) for e in events] == [('1132', '2'), ('1381', '2')]
    assert P.CID_FR['1381'] == events[1]['label']


class _Handler(http.server.BaseHTTPRequestHandler):
    received = []

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers['Content-Length']))
        _Handler.received.append((dict(self.headers), body.decode()))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args):
        pass


def test_send_push_ntfy_headers():
    server = http.server.HTTPServer(('127.0.0.1', 0), _Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    url = 'http://127.0.0.1:%d/sujet' % server.server_port
    assert send_push(url, 'Intrusion : Z08 Salon', title='ALARME : sirène déclenchée 🚨',
                     priority=5, tags='rotating_light')
    thread.join(5)
    server.server_close()
    headers, body = _Handler.received[-1]
    assert body == 'Intrusion : Z08 Salon'
    assert headers['Priority'] == '5' and headers['Tags'] == 'rotating_light'
    assert headers['Title'].startswith('=?utf-8?')      # RFC 2047 (émoji hors latin-1)
    assert send_push('http://127.0.0.1:9/x', 'test') is False


def test_parse_free_sms():
    assert parse_free_sms('') == ()
    assert parse_free_sms(' 111:aaa , 222:bbb ') == (('111', 'aaa'), ('222', 'bbb'))
    with pytest.raises(ValueError):
        parse_free_sms('111')


def test_sms_alarm_only_by_default_to_every_line():
    sms = []
    notifier, sent, _ = make()
    notifier.sms_targets = (('111', 'k1'), ('222', 'k2'))
    notifier.send_sms = lambda user, key, msg: sms.append((user, key, msg)) or True
    notifier.handle(cid='1132', label='Intrusion', zone='8', source='state')
    notifier.handle(cid='3401', label='Armement', source='state')
    assert [(u, k) for u, k, _ in sms] == [('111', 'k1'), ('222', 'k2')]
    assert sms[0][2] == ('ALARME : sirène déclenchée\nIntrusion : Z08 Salon\n'
                         'Sirène pendant 180 s.')
    assert len(sent) == 2                    # ntfy reçoit alarme ET armement


def test_sms_without_ntfy():
    sms = []
    notifier = Notifier('', DEFAULT_CATEGORIES, sms_targets=(('111', 'k'),),
                        panel_state=lambda: {'alarm_status': 'ARM', 'siren_seconds': 60},
                        send_sms=lambda *a: sms.append(a) or True)
    assert notifier.enabled
    assert notifier.handle(cid='3401', label='Armement', source='state') is None
    notifier.handle(cid='1132', label='Intrusion', zone='2', source='state')
    assert len(sms) == 1
    assert notifier.test('Sam') and len(sms) == 2


def test_send_free_sms_posts_json_and_reports_refusal(monkeypatch):
    calls = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        calls.append((req.full_url, req.data))
        if b'mauvaise' in req.data:
            raise notify.urlerror.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
        return Resp()

    monkeypatch.setattr(notify.urlrequest, 'urlopen', fake_urlopen)
    assert notify.send_free_sms('111', 'cle', 'Alarme é') is True
    assert calls[0][0] == notify.FREE_SMS_URL
    import json
    assert json.loads(calls[0][1]) == {'user': '111', 'pass': 'cle', 'msg': 'Alarme é'}
    assert notify.send_free_sms('111', 'mauvaise', 'x') is False
