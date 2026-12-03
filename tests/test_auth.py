"""Tests de l'authentification : briques de sécurité, comptes, sessions, ligne de commande.

Lancer :  python -m pytest tests/
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import accounts, auth, db  # noqa: E402

PASSWORD = 'correct horse battery'


@pytest.fixture
def base(tmp_path):
    db.init(str(tmp_path / 'auth.db'))


# ---- briques de sécurité ----
def test_password_hash_roundtrip_and_format():
    encoded = auth.hash_password(PASSWORD)
    assert encoded.startswith('scrypt:') and '$' not in encoded and ' ' not in encoded
    assert auth.verify_password(PASSWORD, encoded)
    assert not auth.verify_password(PASSWORD + '!', encoded)
    assert auth.hash_password(PASSWORD) != encoded                   # sel aléatoire


@pytest.mark.parametrize('encoded', [None, '', 'md5:abc', 'scrypt:1:8:1:AA:BB', 'scrypt:x'])
def test_verify_rejects_missing_or_bad_hash(encoded):
    assert auth.verify_password(PASSWORD, encoded) is False


def test_password_strength():
    auth.check_password_strength('x' * auth.MIN_PASSWORD_LEN)
    with pytest.raises(ValueError):
        auth.check_password_strength('court')


def test_session_tokens_are_random_and_hashed():
    a, b = auth.new_session_token(), auth.new_session_token()
    assert a != b and len(a) >= 40
    assert auth.token_digest(a) != a and len(auth.token_digest(a)) == 64


@pytest.mark.parametrize('host, expected', [
    ('127.0.0.1', True), ('::1', True), ('localhost', True),
    ('0.0.0.0', False), ('192.168.1.20', False), ('ipeos.local', False)])
def test_is_loopback(host, expected):
    assert auth.is_loopback(host) is expected


def test_login_throttle_locks_then_releases():
    now = [0.0]
    throttle = auth.LoginThrottle(clock=lambda: now[0])
    for _ in range(auth.MAX_FAILURES - 1):
        assert throttle.record_failure('1.2.3.4') is False
    assert throttle.record_failure('1.2.3.4') is True
    assert throttle.is_locked('1.2.3.4') and not throttle.is_locked('5.6.7.8')
    now[0] += auth.LOCKOUT_S + 1
    assert not throttle.is_locked('1.2.3.4')


def test_login_throttle_forgets_old_failures_and_resets_on_success():
    now = [0.0]
    throttle = auth.LoginThrottle(clock=lambda: now[0])
    for _ in range(auth.MAX_FAILURES - 1):
        throttle.record_failure('a')
    now[0] += auth.FAILURE_WINDOW_S + 1                              # échecs trop anciens
    assert throttle.record_failure('a') is False
    for _ in range(auth.MAX_FAILURES - 2):
        throttle.record_failure('a')
    throttle.record_success('a')
    assert throttle.record_failure('a') is False


# ---- comptes ----
def test_add_and_authenticate(base):
    assert accounts.count_users() == 0
    assert accounts.add_user('  Sam  ', PASSWORD) == 'Sam'
    assert accounts.count_users() == 1
    assert accounts.authenticate('sam', PASSWORD)['name'] == 'Sam'   # casse ignorée
    assert accounts.authenticate('Sam', 'mauvais mot de passe') is None
    assert accounts.authenticate('Inconnu', PASSWORD) is None


@pytest.mark.parametrize('name, password, message', [
    ('Sam', PASSWORD, 'existe déjà'),
    ('', PASSWORD, 'nom invalide'),
    ('a:b', PASSWORD, 'nom invalide'),
    ('x' * 33, PASSWORD, 'nom invalide'),
    ('Alex', 'court', 'trop court'),
])
def test_add_user_refusals(base, name, password, message):
    accounts.add_user('Sam', PASSWORD)
    with pytest.raises(ValueError, match=message):
        accounts.add_user(name, password)


def test_sessions_lifecycle(base):
    accounts.add_user('Sam', PASSWORD)
    user = accounts.authenticate('Sam', PASSWORD)
    token = accounts.create_session(user['id'], 'Firefox')
    assert accounts.session_user(token) == {'id': user['id'], 'name': 'Sam'}
    assert accounts.session_user('jeton inventé') is None and accounts.session_user('') is None
    with db.transaction() as conn:                                   # le jeton n'est pas stocké
        assert not conn.execute('SELECT 1 FROM sessions WHERE token_hash = ?',
                                (token,)).fetchone()
    accounts.delete_session(token)
    assert accounts.session_user(token) is None


def test_expired_session_is_refused(base):
    accounts.add_user('Sam', PASSWORD)
    token = accounts.create_session(accounts.authenticate('Sam', PASSWORD)['id'])
    with db.transaction() as conn:
        conn.execute('UPDATE sessions SET expires_at = 0')
    assert accounts.session_user(token) is None


def test_password_change_and_removal_close_sessions(base):
    accounts.add_user('Sam', PASSWORD)
    accounts.add_user('Alex', PASSWORD)
    sam = accounts.create_session(accounts.authenticate('Sam', PASSWORD)['id'])
    alex = accounts.create_session(accounts.authenticate('Alex', PASSWORD)['id'])
    accounts.set_password('Sam', 'nouveau mot de passe')
    assert accounts.session_user(sam) is None
    assert accounts.authenticate('Sam', 'nouveau mot de passe')
    assert accounts.session_user(alex)                              # les autres : intactes
    assert accounts.revoke_sessions('Alex') == 1
    accounts.remove_user('Sam')
    assert accounts.authenticate('Sam', 'nouveau mot de passe') is None
    with pytest.raises(ValueError, match='compte inconnu'):
        accounts.remove_user('Sam')


def test_command_line(base, capsys, monkeypatch, tmp_path):
    from server import config
    monkeypatch.setattr(config, 'settings', config.Settings(db_path=str(tmp_path / 'cli.db')))
    accounts.main(['add', 'Sam'], ask_password=lambda: PASSWORD)
    accounts.main(['list'])
    out = capsys.readouterr().out
    assert 'Compte « Sam » créé.' in out and 'Sam' in out and '0 session(s)' in out
    accounts.main(['passwd', 'Sam'], ask_password=lambda: 'autre mot de passe')
    accounts.main(['logout', 'Sam'])
    accounts.main(['remove', 'Sam'])
    accounts.main(['list'])
    assert 'Aucun compte' in capsys.readouterr().out
    with pytest.raises(SystemExit, match='compte inconnu'):
        accounts.main(['remove', 'Sam'])


def test_session_has_an_absolute_lifetime(base):                         # V7
    accounts.add_user('Sam', PASSWORD)
    token = accounts.create_session(accounts.authenticate('Sam', PASSWORD)['id'])
    with db.transaction() as conn:                  # créée il y a plus de 90 jours…
        conn.execute('UPDATE sessions SET created_at = created_at - ?',
                     (accounts.SESSION_MAX_S + 1,))
    assert accounts.session_user(token) is None     # …refusée, même encore « prolongée »


def test_database_is_private(tmp_path):                                  # V5
    path = tmp_path / 'privee.db'
    db.init(str(path))
    assert oct(path.stat().st_mode & 0o777) == oct(0o600)


def test_host_header_helpers():
    assert auth.host_without_port('[::1]:8080') == '[::1]'
    assert auth.host_without_port('Evil.Example:8080') == 'evil.example'
    assert auth.normalize_host('fe80::1') == '[fe80::1]'
    assert {'localhost', '127.0.0.1', '[::1]'} <= auth.machine_host_names()
