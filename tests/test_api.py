"""Tests de la couche HTTP (FastAPI) : validation des entrées et codes de retour.

Le TestClient est créé SANS `with` : le lifespan ne tourne pas, donc aucune socket
n'est ouverte sur le port de la centrale. La base pointe vers un fichier temporaire.
Lancer :  python -m pytest tests/   (nécessite httpx, cf requirements-dev.txt)
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from ipeos.connector import _Link  # noqa: E402
from server import app as server_app  # noqa: E402
from server import db  # noqa: E402

from test_protocol import GETSYS, GETZONE  # noqa: E402
from test_server import FakeConn  # noqa: E402


@pytest.fixture
def client(tmp_path):
    db.init(str(tmp_path / 'api.db'))
    # Comme un navigateur sur la machine : Host = 127.0.0.1 (cf contrôle Host, anti rebinding).
    return TestClient(server_app.app, base_url='http://127.0.0.1')


@pytest.fixture
def online():
    """Centrale simulée appairée, config système relue ; déconnectée en fin de test."""
    panel = server_app.panel
    conn = FakeConn()
    panel._pair(conn, _Link())
    panel._on_response(GETSYS)
    yield panel
    panel._close(conn)


# ---- commandes refusées hors ligne ----
@pytest.mark.parametrize('path, body', [
    ('/api/alarm', {'action': 'ARM'}),
    ('/api/siren', {'seconds': 0}),
    ('/api/settings', {'in_delay': 30}),
    ('/api/temperature/read', {}),
    ('/api/zones/3/siren', {'mode': 'muet'}),
    ('/api/zones/3/type', {'type': 'interieure'}),
    ('/api/zones/3/panel_name', {'name': 'Salon'}),
])
def test_writes_refused_offline(client, path, body):
    assert client.post(path, json=body).status_code == 503


def test_writes_accepted_online(client, online):
    assert client.post('/api/alarm', json={'action': 'disarm'}).json() == {
        'ok': True, 'action': 'DISARM'}
    assert client.post('/api/settings', json={'in_delay': '30'}).json()['applied'] == {
        'InDelay': 30}


# ---- validation des entiers (E2) ----
@pytest.mark.parametrize('value', [True, 2.9, 'abc', None, [], '1.5'])
def test_siren_rejects_non_integer(client, value):
    r = client.post('/api/siren', json={'seconds': value})
    assert r.status_code == 400
    assert 'seconds' in r.json()['error']


def test_settings_bounds_and_empty(client):
    assert client.post('/api/settings', json={'in_delay': 601}).status_code == 400
    assert client.post('/api/settings', json={}).json()['error'] == 'aucun réglage fourni'


def test_alarm_rejects_unknown_action(client):
    assert client.post('/api/alarm', json={'action': 'BOOM'}).status_code == 400


# ---- libellés de zone (E1) ----
@pytest.mark.parametrize('num', [0, -5, 41, 999999])
def test_zone_number_out_of_range(client, num):
    assert client.post('/api/zones/%d' % num, json={'name': 'x'}).status_code == 422


@pytest.mark.parametrize('body', [
    {'name': 'x' * 65},
    {'name': 42},
    {'kind': 'laser'},
])
def test_zone_labels_rejected(client, body):
    assert client.post('/api/zones/3', json=body).status_code == 400


def test_zone_labels_saved_and_visible(client):
    r = client.post('/api/zones/3', json={'name': '  Salon  ', 'kind': 'ouverture'})
    assert r.status_code == 200
    assert r.json() == {'num': 3, 'name': 'Salon', 'location': '', 'kind': 'ouverture',
                        'panel': {'status': 'offline', 'name': 'Salon', 'truncated': False}}
    zones = {z['num']: z for z in client.get('/api/state').json()['zones']}
    assert zones[3]['name'] == 'Salon'           # zone nommée : toujours visible


# ---- lecture ----
def test_state_and_link_health(client):
    state = client.get('/api/state').json()
    assert state['connected'] is False and isinstance(state['events'], list)
    health = client.get('/api/debug/link').json()
    assert health['verdict'].startswith('DÉCONNECTÉ')
    assert health['expected_panel_id'] == server_app.settings.central_id


def test_zone_type_rejects_unknown(client):
    assert client.post('/api/zones/3/type', json={'type': 'incendie'}).status_code == 400


def test_zone_panel_name_rejects_bad_names(client):
    assert client.post('/api/zones/3/panel_name', json={'name': 'R&D'}).status_code == 400
    assert client.post('/api/zones/3/panel_name', json={'name': '  '}).status_code == 400


# ---- synchronisation des noms appli -> centrale ----
def _zone_state(client, num):
    return next(z for z in client.get('/api/state').json()['zones'] if z['num'] == num)


def _readback(panel, name):
    """Simule la relecture GetZone de la zone 1 après écriture."""
    panel._on_response(GETZONE.replace('STR,16|vol. cuisine', 'STR,16|' + name))


def test_saving_a_name_writes_it_to_the_panel(client, online):
    online._on_response(GETZONE)                     # zones 1 et 9 relues
    online._send_queue.clear()
    r = client.post('/api/zones/1', json={'name': 'Salle de jeu'}).json()
    assert r['panel'] == {'status': 'sent', 'name': 'Salle de jeu', 'truncated': False}
    (sent,) = [x for x in online._send_queue if '<SetZone>' in x]
    assert '<Pos>S32,1,1|0</Pos>' in sent and '<Name>STR,16|Salle de jeu</Name>' in sent
    assert _zone_state(client, 1)['name_sync'] == 'syncing'
    _readback(online, 'Salle de jeu')
    assert _zone_state(client, 1)['name_sync'] == 'synced'
    # Même nom : rien n'est réécrit dans la centrale.
    online._send_queue.clear()
    assert client.post('/api/zones/1', json={'name': 'Salle de jeu'}).json()['panel'][
        'status'] == 'unchanged'
    assert not [x for x in online._send_queue if '<SetZone>' in x]


def test_long_name_is_truncated_for_the_panel(client, online):
    online._on_response(GETZONE)
    r = client.post('/api/zones/1', json={'name': 'Fenetre salon - droite'}).json()
    assert r['name'] == 'Fenetre salon - droite'                  # appli : nom complet
    assert r['panel'] == {'status': 'sent', 'name': 'Fenetre salon', 'truncated': True}
    assert _zone_state(client, 1)['panel_name_target'] == 'Fenetre salon'


def test_panel_rename_shows_as_differs_and_can_be_pushed(client, online):
    online._on_response(GETZONE)
    client.post('/api/zones/1', json={'name': 'Salle de jeu'})
    _readback(online, 'Salle de jeu')
    _readback(online, 'renommee clavier')                         # renommage au clavier
    assert _zone_state(client, 1)['name_sync'] == 'differs'
    r = client.post('/api/zones/1/panel_name', json={}).json()    # bouton « Envoyer »
    assert r['status'] == 'sent' and r['name'] == 'Salle de jeu'


def test_name_saved_locally_when_panel_offline(client):
    r = client.post('/api/zones/4', json={'name': 'Salle à manger'})
    assert r.status_code == 200 and r.json()['panel']['status'] == 'offline'
    assert client.post('/api/zones/4/panel_name', json={}).status_code == 503


def test_name_with_forbidden_chars_is_refused(client):
    r = client.post('/api/zones/3', json={'name': 'R&D'})
    assert r.status_code == 400 and 'interdits' in r.json()['error']


# ---- comptes, connexion, sessions ----
from server import accounts  # noqa: E402
from server.auth import MAX_FAILURES, LoginThrottle  # noqa: E402

PASSWORD = 'correct horse battery'


@pytest.fixture
def family(client, monkeypatch):
    """Un compte existe : la connexion devient obligatoire. Anti-force brute remis à zéro."""
    monkeypatch.setattr(server_app, 'login_throttle', LoginThrottle())
    accounts.add_user('Sam', PASSWORD)
    return client


def _login(client, name='Sam', password=PASSWORD):
    return client.post('/api/login', json={'name': name, 'password': password})


def test_without_account_local_access_is_open(client):
    assert client.get('/api/me').json() == {'name': None, 'auth_required': False}
    assert client.get('/api/state').status_code == 200


def test_everything_requires_a_session_once_an_account_exists(family):
    assert family.get('/api/state').status_code == 401
    page = family.get('/', follow_redirects=False)
    assert page.status_code == 303 and page.headers['location'] == '/login?next=/'
    assert family.get('/static/index.html', follow_redirects=False).status_code == 303
    assert family.post('/api/alarm', json={'action': 'ARM'}).status_code == 401
    assert family.get('/login').status_code == 200                  # page de connexion libre


def test_login_sets_a_protected_cookie_and_logout_closes_it(family):
    assert _login(family, password='mauvais').status_code == 401
    r = _login(family)
    assert r.status_code == 200 and r.json()['name'] == 'Sam'
    cookie = r.headers['set-cookie'].lower()
    assert 'httponly' in cookie and 'samesite=strict' in cookie and 'max-age=2592000' in cookie
    assert family.get('/api/state').status_code == 200
    assert family.get('/api/me').json() == {'name': 'Sam', 'auth_required': True}
    assert family.post('/api/logout').status_code == 200
    assert family.get('/api/state').status_code == 401


def test_unknown_account_gets_the_same_error(family):
    assert _login(family, name='Personne').json() == _login(family, password='x' * 12).json()


def test_login_lockout_after_repeated_failures(family):
    for _ in range(MAX_FAILURES):
        _login(family, password='mauvais mot de passe')
    r = _login(family)                                               # même le bon : bloqué
    assert r.status_code == 429


def test_cross_site_writes_are_refused(family):
    _login(family)
    evil = family.post('/api/alarm', json={'action': 'DISARM'},
                       headers={'Origin': 'https://site-malveillant.example'})
    assert evil.status_code == 403
    same = family.post('/api/alarm', json={'action': 'DISARM'},
                       headers={'Origin': 'http://127.0.0.1'})
    assert same.status_code == 503                                  # passe le contrôle ; centrale hors ligne


def test_actions_are_traced_with_the_account_name(family, online):
    _login(family)
    assert family.post('/api/alarm', json={'action': 'DISARM'}).status_code == 200
    assert family.post('/api/siren', json={'seconds': 0}).status_code == 200
    labels = [e['label'] for e in family.get('/api/events').json()['events']]
    assert 'Désarmement demandé (Sam)' in labels and 'Sirène coupée (Sam)' in labels


def test_startup_refuses_network_listening_without_account():
    from server.config import Settings
    assert server_app.startup_error(Settings(central_id='X', web_host='0.0.0.0'), 0)
    assert server_app.startup_error(Settings(central_id='X', web_host='0.0.0.0'), 1) is None
    assert server_app.startup_error(Settings(central_id='X', web_host='127.0.0.1'), 0) is None


# ---- durcissement (audit de sécurité) ----
def test_startup_requires_panel_id():                                   # V10
    from server.config import Settings
    assert 'IPEOS_CENTRAL_ID' in server_app.startup_error(Settings(), 1)


@pytest.mark.parametrize('host', ['evil.example:8080', 'evil.example', '1.2.3.4:8080'])
def test_unknown_host_header_is_refused(client, host):                   # V1 (DNS rebinding)
    assert client.get('/api/state', headers={'Host': host}).status_code == 400
    r = client.post('/api/alarm', json={'action': 'DISARM'},
                    headers={'Host': host, 'Origin': 'http://' + host})
    assert r.status_code == 400


@pytest.mark.parametrize('host', ['127.0.0.1:8080', 'localhost', '[::1]:8080'])
def test_local_host_headers_are_accepted(client, host):
    assert client.get('/api/state', headers={'Host': host}).status_code == 200


def test_security_headers_on_every_response(family):                    # V4
    for response in (family.get('/login'), family.get('/api/state'),
                     family.get('/', follow_redirects=False)):
        assert response.headers['x-frame-options'] == 'DENY'
        assert "frame-ancestors 'none'" in response.headers['content-security-policy']
        assert response.headers['x-content-type-options'] == 'nosniff'


@pytest.mark.parametrize('path', ['/docs', '/redoc', '/openapi.json'])
def test_api_docs_are_disabled(client, path):                            # V6
    assert client.get(path).status_code == 404


def test_unknown_login_name_is_not_logged(family, caplog):               # V8
    _login(family, name='MonMotDePasseSecret', password='x' * 12)
    _login(family, name='Sam', password='mauvais mot de passe')
    assert 'MonMotDePasseSecret' not in caplog.text
    assert "'Sam'" in caplog.text


# ---- historique : nom de la zone ----
def test_history_shows_zone_names(client, online):
    online._on_response(GETZONE)                         # zone 1 « vol. cuisine », 9 « Couloir »
    client.post('/api/zones/1', json={'name': 'Salle de jeu'})
    db.add_event(cid='1132', label='Intrusion', zone='1', source='state')
    db.add_event(cid='1132', label='Intrusion', zone='009', source='state')
    db.add_event(cid='3401', label='Armement', zone='', source='state')
    for events in (client.get('/api/state').json()['events'],
                   client.get('/api/events').json()['events']):
        names = {e['zone']: e['zone_name'] for e in events if e['cid'] in ('1132', '3401')}
        assert names == {'1': 'Salle de jeu',          # nom de l'appli (référence)
                         '009': 'Couloir',             # à défaut, nom de la centrale
                         '': ''}


def test_notify_test_endpoint(client, monkeypatch):
    monkeypatch.setattr(server_app.notifier, 'url', '')
    monkeypatch.setattr(server_app.notifier, 'sms_targets', ())
    assert client.post('/api/notify/test').status_code == 503
    sent = []
    monkeypatch.setattr(server_app.notifier, 'url', 'https://ntfy.sh/t')
    monkeypatch.setattr(server_app.notifier, 'send',
                        lambda url, message, **kw: sent.append(message) or True)
    assert client.post('/api/notify/test').json() == {'ok': True}
    assert sent == ["Notification de test envoyée depuis l'appli par accès local."]
    monkeypatch.setattr(server_app.notifier, 'send', lambda *a, **kw: False)
    assert client.post('/api/notify/test').status_code == 502
