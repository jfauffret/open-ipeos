"""Comptes de l'interface web et leurs sessions, plus l'outil d'administration en ligne de commande.

Tous les comptes ont les mêmes droits (choix de l'installation : la famille). Les comptes
se gèrent sur le serveur, en ligne de commande :

    python -m server.accounts add Sam        # crée un compte (mot de passe demandé)
    python -m server.accounts passwd Sam     # change le mot de passe (déconnecte partout)
    python -m server.accounts logout Sam     # ferme toutes les sessions du compte
    python -m server.accounts remove Sam     # supprime le compte et ses sessions
    python -m server.accounts list            # liste les comptes et leurs sessions

La base utilisée est celle du serveur (IPEOS_DB) : lancer ces commandes avec le même
environnement que lui (même .env).
"""
import argparse
import getpass
import re
import sys
import time

from . import auth, db

SESSION_DAYS = 30
SESSION_S = SESSION_DAYS * 86400
# Durée de vie ABSOLUE d'une session, même utilisée chaque jour : un cookie volé ne reste
# pas valable indéfiniment (il faudra simplement se reconnecter tous les 90 jours).
SESSION_MAX_S = 90 * 86400
# Prolonger une session au plus une fois par heure (évite une écriture à chaque requête).
SESSION_TOUCH_S = 3600
NAME_RE = re.compile(r'^[\w .-]{1,32}$')


def _clean_name(name: str) -> str:
    name = ' '.join((name or '').split())
    if not NAME_RE.match(name):
        raise ValueError('nom invalide : 1 à 32 lettres, chiffres, espaces, « . », « - » ou « _ »')
    return name


# ---------- comptes ----------
def count_users() -> int:
    with db.transaction() as conn:
        return conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]


def user_exists(name: str) -> bool:
    with db.transaction() as conn:
        return conn.execute('SELECT 1 FROM users WHERE name = ?',
                            (' '.join((name or '').split()),)).fetchone() is not None


def add_user(name: str, password: str) -> str:
    name = _clean_name(name)
    auth.check_password_strength(password)
    with db.transaction() as conn:
        if conn.execute('SELECT 1 FROM users WHERE name = ?', (name,)).fetchone():
            raise ValueError('le compte « %s » existe déjà' % name)
        conn.execute('INSERT INTO users (name, password_hash, created_at) VALUES (?, ?, ?)',
                     (name, auth.hash_password(password), time.time()))
    return name


def set_password(name: str, password: str):
    """Change le mot de passe et ferme toutes les sessions du compte."""
    auth.check_password_strength(password)
    with db.transaction() as conn:
        user = _user_row(conn, name)
        conn.execute('UPDATE users SET password_hash = ? WHERE id = ?',
                     (auth.hash_password(password), user['id']))
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (user['id'],))


def remove_user(name: str):
    with db.transaction() as conn:
        user = _user_row(conn, name)
        conn.execute('DELETE FROM sessions WHERE user_id = ?', (user['id'],))
        conn.execute('DELETE FROM users WHERE id = ?', (user['id'],))


def revoke_sessions(name: str) -> int:
    with db.transaction() as conn:
        user = _user_row(conn, name)
        return conn.execute('DELETE FROM sessions WHERE user_id = ?', (user['id'],)).rowcount


def list_users():
    now = time.time()
    with db.transaction() as conn:
        rows = conn.execute(
            """SELECT u.name, u.created_at,
                      COUNT(s.token_hash) AS sessions, MAX(s.last_seen) AS last_seen
               FROM users u
               LEFT JOIN sessions s ON s.user_id = u.id AND s.expires_at > ?
               GROUP BY u.id ORDER BY u.name""", (now,)).fetchall()
    return [dict(row) for row in rows]


def authenticate(name: str, password: str):
    """-> {'id', 'name'} si les identifiants sont bons, sinon None (temps constant)."""
    with db.transaction() as conn:
        row = conn.execute('SELECT id, name, password_hash FROM users WHERE name = ?',
                           (' '.join((name or '').split()),)).fetchone()
    if not auth.verify_password(password or '', row['password_hash'] if row else None):
        return None
    return {'id': row['id'], 'name': row['name']}


def _user_row(conn, name):
    row = conn.execute('SELECT id, name FROM users WHERE name = ?',
                       (' '.join((name or '').split()),)).fetchone()
    if row is None:
        raise ValueError('compte inconnu : %s' % name)
    return row


# ---------- sessions ----------
def create_session(user_id: int, user_agent: str = '') -> str:
    """-> jeton à remettre dans le cookie (seule son empreinte est stockée)."""
    token, now = auth.new_session_token(), time.time()
    with db.transaction() as conn:
        conn.execute('DELETE FROM sessions WHERE expires_at <= ?', (now,))     # ménage
        conn.execute("""INSERT INTO sessions
                        (token_hash, user_id, created_at, expires_at, last_seen, user_agent)
                        VALUES (?, ?, ?, ?, ?, ?)""",
                     (auth.token_digest(token), user_id, now, now + SESSION_S, now,
                      (user_agent or '')[:200]))
    return token


def session_user(token: str):
    """-> {'id', 'name'} pour une session valide, sinon None. Prolonge la session."""
    if not token:
        return None
    digest, now = auth.token_digest(token), time.time()
    with db.transaction() as conn:
        row = conn.execute(
            """SELECT u.id, u.name, s.last_seen FROM sessions s
               JOIN users u ON u.id = s.user_id
               WHERE s.token_hash = ? AND s.expires_at > ? AND s.created_at > ?""",
            (digest, now, now - SESSION_MAX_S)).fetchone()
        if row is None:
            return None
        if now - row['last_seen'] > SESSION_TOUCH_S:
            conn.execute('UPDATE sessions SET last_seen = ?, expires_at = ? WHERE token_hash = ?',
                         (now, now + SESSION_S, digest))
    return {'id': row['id'], 'name': row['name']}


def delete_session(token: str):
    with db.transaction() as conn:
        conn.execute('DELETE FROM sessions WHERE token_hash = ?', (auth.token_digest(token),))


# ---------- ligne de commande ----------
def _ask_password() -> str:
    password = getpass.getpass('Mot de passe : ')
    if getpass.getpass('Confirmer : ') != password:
        raise ValueError('les deux saisies diffèrent')
    return password


def _fmt(ts):
    return time.strftime('%d/%m/%Y %H:%M', time.localtime(ts)) if ts else '—'


def main(argv=None, ask_password=_ask_password):
    from .config import settings        # import ici : la CLI lit l'environnement du serveur

    parser = argparse.ArgumentParser(prog='python -m server.accounts',
                                     description='Comptes de l\'interface web IPEOS')
    sub = parser.add_subparsers(dest='command', required=True)
    for command, help_text in (('add', 'créer un compte'), ('passwd', 'changer le mot de passe'),
                               ('logout', 'fermer les sessions'), ('remove', 'supprimer')):
        sub.add_parser(command, help=help_text).add_argument('name')
    sub.add_parser('list', help='lister les comptes')
    args = parser.parse_args(argv)

    db.init(settings.db_path)
    try:
        if args.command == 'add':
            print('Compte « %s » créé.' % add_user(args.name, ask_password()))
        elif args.command == 'passwd':
            set_password(args.name, ask_password())
            print('Mot de passe changé ; sessions de « %s » fermées.' % args.name)
        elif args.command == 'logout':
            print('%d session(s) fermée(s).' % revoke_sessions(args.name))
        elif args.command == 'remove':
            remove_user(args.name)
            print('Compte « %s » supprimé.' % args.name)
        else:
            users = list_users()
            if not users:
                print('Aucun compte : l\'interface n\'est accessible que depuis cette machine.')
            for u in users:
                print('%-20s créé le %s · %d session(s) · dernière activité %s'
                      % (u['name'], _fmt(u['created_at']), u['sessions'], _fmt(u['last_seen'])))
    except ValueError as exc:
        sys.exit('Erreur : %s' % exc)


if __name__ == '__main__':
    main()
