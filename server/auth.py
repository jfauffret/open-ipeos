"""Briques de sécurité de l'interface web : empreintes de mots de passe, sessions, anti-force brute.

- Mots de passe : JAMAIS stockés en clair, seulement leur empreinte scrypt, au format
  « scrypt:n:r:p:sel:empreinte » (base64 url-safe). Vérification à temps constant.
- Sessions : jeton aléatoire de 256 bits remis dans un cookie ; seule son empreinte
  SHA-256 est stockée en base (une copie de la base ne permet pas d'usurper une session).
- Anti-force brute : au-delà de MAX_FAILURES échecs en FAILURE_WINDOW_S depuis une même
  adresse, celle-ci est bloquée pendant LOCKOUT_S.
"""
import base64
import binascii
import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
import threading
import time
from collections import deque

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
SALT_BYTES = 16
MIN_PASSWORD_LEN = 10

MAX_FAILURES = 10
FAILURE_WINDOW_S = 300.0
LOCKOUT_S = 300.0
TRACKED_ADDRESSES_MAX = 1000           # borne mémoire du suivi des échecs


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip('=')


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode('utf-8'), salt=salt, n=n, r=r, p=p,
                          maxmem=128 * r * n * 2, dklen=32)


def hash_password(password: str, salt: bytes = None) -> str:
    salt = os.urandom(SALT_BYTES) if salt is None else salt
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return 'scrypt:%d:%d:%d:%s:%s' % (SCRYPT_N, SCRYPT_R, SCRYPT_P, _b64(salt), _b64(digest))


def _parse_hash(encoded: str):
    parts = (encoded or '').split(':')
    if len(parts) != 6 or parts[0] != 'scrypt':
        raise ValueError('empreinte de mot de passe invalide')
    try:
        n, r, p = (int(x) for x in parts[1:4])
        salt, digest = _unb64(parts[4]), _unb64(parts[5])
    except (ValueError, binascii.Error):
        raise ValueError('empreinte de mot de passe illisible') from None
    if n < 2 ** 10 or n & (n - 1) or not (r > 0 and p > 0 and salt and len(digest) == 32):
        raise ValueError('empreinte de mot de passe : paramètres scrypt invalides')
    return n, r, p, salt, digest


# Empreinte factice : vérifier un compte inexistant coûte autant qu'un vrai (pas
# d'indice, par le temps de réponse, sur l'existence d'un nom d'utilisateur).
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def verify_password(password: str, encoded: str) -> bool:
    """Vrai si `password` correspond à l'empreinte (temps constant). `encoded` None ou
    illisible -> faux, après un calcul de même coût."""
    try:
        n, r, p, salt, digest = _parse_hash(encoded)
    except ValueError:
        n, r, p, salt, digest = _parse_hash(_DUMMY_HASH)
        _scrypt(password, salt, n, r, p)
        return False
    return hmac.compare_digest(_scrypt(password, salt, n, r, p), digest)


def check_password_strength(password: str):
    """Lève ValueError si le mot de passe est trop faible."""
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError('mot de passe trop court : %d caractères au moins' % MIN_PASSWORD_LEN)


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256((token or '').encode()).hexdigest()


def is_loopback(host: str) -> bool:
    """Vrai si l'adresse d'écoute n'est joignable que depuis la machine elle-même."""
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def host_without_port(header: str) -> str:
    """En-tête Host -> nom d'hôte en minuscules, sans le port ('[::1]:8080' -> '[::1]')."""
    host = (header or '').strip().lower()
    if host.startswith('['):
        end = host.find(']')
        return host[:end + 1] if end > 0 else host
    return host.rsplit(':', 1)[0] if host.count(':') == 1 else host


def normalize_host(name: str) -> str:
    """Adresse IPv6 entre crochets, comme dans un en-tête Host ; le reste tel quel."""
    name = name.strip().lower()
    return '[%s]' % name if ':' in name and not name.startswith('[') else name


def machine_host_names() -> set:
    """Noms sous lesquels cette machine est joignable sans configuration : boucle locale,
    nom de la machine (et .local) et son adresse IP sur le réseau local."""
    names = {'localhost', '127.0.0.1', '[::1]'}
    hostname = socket.gethostname().lower()
    if hostname:
        names |= {hostname, hostname + '.local'}
    try:
        # « connect » UDP vers une adresse de documentation : aucun paquet n'est envoyé,
        # mais le système choisit l'adresse locale de la route par défaut.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('192.0.2.1', 9))
            names.add(probe.getsockname()[0])
    except OSError:
        pass
    return names


class LoginThrottle:
    """Bloque une adresse après trop d'échecs de connexion."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._failures = {}              # adresse -> deque d'instants d'échec
        self._locked_until = {}          # adresse -> fin du blocage

    def is_locked(self, address: str) -> bool:
        now = self.clock()
        with self._lock:
            until = self._locked_until.get(address)
            if until is None:
                return False
            if now < until:
                return True
            del self._locked_until[address]
            return False

    def record_failure(self, address: str) -> bool:
        """Note un échec ; -> True si l'adresse vient d'être bloquée."""
        now = self.clock()
        with self._lock:
            if address not in self._failures and len(self._failures) >= TRACKED_ADDRESSES_MAX:
                self._failures.pop(next(iter(self._failures)))     # le plus ancien suivi
            failures = self._failures.setdefault(address, deque())
            failures.append(now)
            while failures and now - failures[0] > FAILURE_WINDOW_S:
                failures.popleft()
            if len(failures) >= MAX_FAILURES:
                self._locked_until[address] = now + LOCKOUT_S
                del self._failures[address]
                return True
            return False

    def record_success(self, address: str):
        with self._lock:
            self._failures.pop(address, None)
