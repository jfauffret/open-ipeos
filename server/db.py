"""Base SQLite : libellés des zones saisis par l'utilisateur + journal d'événements.

La centrale stocke bien un nom et un type par zone, mais les noms y sont
faux/obsolètes et le type ne remonte pas toujours. On garde donc nos propres
libellés ici, modifiables depuis l'interface web.

Colonnes de `zones` : name (nom = localisation pour l'utilisateur), kind (type de
détecteur : 'volumetrique' | 'ouverture' | 'autre' | ''), location (hérité, conservé
pour compatibilité, plus édité depuis l'UI).
"""
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

SEED_PATH = os.path.join(os.path.dirname(__file__), 'zones_seed.json')
EDITABLE_COLUMNS = ('name', 'location', 'kind')
EVENT_COLUMNS = ('rts', 'ptime', 'cid', 'label', 'zone', 'source')
MAX_EVENTS = 20000      # historique conservé (lignes)
PRUNE_EVERY = 500       # purge tentée toutes les N insertions

_lock = threading.Lock()
_db_path = None          # fixé par init(path) : aucune lecture d'environnement ici


@contextmanager
def _transaction():
    """Connexion sérialisée : commit en sortie (rollback sur erreur), puis fermeture.

    (Le `with sqlite3.connect(...)` seul commite mais ne FERME PAS la connexion.)
    """
    if _db_path is None:
        raise RuntimeError('db.init(path) doit être appelé avant tout accès à la base')
    with _lock:
        conn = sqlite3.connect(_db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()


def init(path):
    """Ouvre (ou crée) la base `path`, applique les migrations et le seed des zones.

    La base contient les empreintes des mots de passe et l'historique (heures
    d'armement = heures d'absence) : elle n'est lisible que par son propriétaire.
    """
    global _db_path
    _db_path = path
    with _transaction() as conn:
        conn.execute('SELECT 1')                      # crée le fichier s'il manque
    os.chmod(path, 0o600)
    with _transaction() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS zones (
            num INTEGER PRIMARY KEY,
            name TEXT DEFAULT '',
            location TEXT DEFAULT '',
            kind TEXT DEFAULT ''
        )""")
        # migration : ajoute la colonne kind si la base est antérieure
        existing = {row['name'] for row in conn.execute('PRAGMA table_info(zones)')}
        if 'kind' not in existing:
            conn.execute("ALTER TABLE zones ADD COLUMN kind TEXT DEFAULT ''")
        # Journal construit à partir des événements de la centrale (ce firmware
        # n'expose aucun journal horodaté lisible via GetLog/GetEvents).
        # rts = horodatage serveur (réception) ; ptime = heure de la centrale.
        # L'index UNIQUE évite les doublons quand un même événement repasse.
        conn.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rts REAL NOT NULL,
            ptime TEXT DEFAULT '',
            cid TEXT DEFAULT '',
            label TEXT DEFAULT '',
            zone TEXT DEFAULT '',
            source TEXT DEFAULT 'push'
        )""")
        _migrate_event_dedup(conn)
        # Comptes de l'interface web (cf server/accounts.py) : empreinte scrypt du mot de
        # passe uniquement ; sessions identifiées par l'empreinte SHA-256 de leur jeton.
        conn.execute("""CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            created_at REAL NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            last_seen REAL NOT NULL,
            user_agent TEXT DEFAULT ''
        )""")
        conn.execute('CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions (user_id)')
    _seed()


# Accès en lecture-écriture pour les autres modules (même verrou, même fermeture).
transaction = _transaction


def _migrate_event_dedup(conn):
    """Dédoublonnage par `dedup_key` (remplace l'ancien index UNIQUE sur ptime+cid+zone).

    L'ancien index fusionnait des événements d'état distincts portant la même heure
    centrale (ex. deux armements entre deux battements, ou tout événement avant le
    1er battement, avec ptime vide) : le second était silencieusement perdu.
    Désormais seuls les pushes horodatés de la centrale ont une clé ; les autres
    ont NULL, et SQLite considère les NULL comme distincts dans un index UNIQUE.
    """
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(events)')}
    if 'dedup_key' not in columns:
        conn.execute('ALTER TABLE events ADD COLUMN dedup_key TEXT')
    conn.execute('DROP INDEX IF EXISTS ux_events')
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS ux_events_dedup ON events (dedup_key)')


def _dedup_key(source, ptime, cid, zone):
    """Clé de dédoublonnage : seulement pour un push centrale horodaté, sinon None."""
    if source != 'push' or not ptime:
        return None
    return '%s|%s|%s' % (ptime, cid, zone)


# ---------- événements ----------
def add_event(cid='', label='', zone='', ptime='', source='push', rts=None):
    """Ajoute un événement (INSERT OR IGNORE : seuls les pushes centrale sont dédoublonnés).

    Renvoie True si une nouvelle ligne a été insérée, False si c'était un doublon.
    Au-delà de MAX_EVENTS lignes, les plus anciennes sont purgées.
    """
    ptime, cid, label, zone = ptime or '', cid or '', label or '', zone or ''
    source = source or 'push'
    values = (time.time() if rts is None else rts, ptime, cid, label, zone, source,
              _dedup_key(source, ptime, cid, zone))
    with _transaction() as conn:
        cursor = conn.execute(
            'INSERT OR IGNORE INTO events (%s, dedup_key) VALUES (?, ?, ?, ?, ?, ?, ?)'
            % ', '.join(EVENT_COLUMNS), values)
        inserted = cursor.rowcount > 0
        if inserted and cursor.lastrowid % PRUNE_EVERY == 0:
            conn.execute('DELETE FROM events WHERE id <= ?', (cursor.lastrowid - MAX_EVENTS,))
        return inserted


def get_events(limit=100):
    """Derniers événements, les plus récents d'abord (`ptime` exposé sous `time`)."""
    with _transaction() as conn:
        rows = conn.execute(
            'SELECT %s FROM events ORDER BY id DESC LIMIT ?' % ', '.join(EVENT_COLUMNS),
            (int(limit),)).fetchall()
    return [{'rts': row['rts'],
             'time': row['ptime'] or '',
             **_text_columns(row, ('cid', 'label', 'zone')),
             'source': row['source'] or 'push'} for row in rows]


# ---------- zones ----------
def _text_columns(row, columns=EDITABLE_COLUMNS):
    """Colonnes texte d'une ligne, NULL normalisé en ''."""
    return {col: row[col] or '' for col in columns}


def get_all():
    """{num: {name, location, kind}} pour toutes les zones connues."""
    with _transaction() as conn:
        rows = conn.execute('SELECT num, name, location, kind FROM zones').fetchall()
    return {row['num']: _text_columns(row) for row in rows}


def set_zone(num, name=None, location=None, kind=None):
    """Met à jour les champs fournis (None = conserver la valeur actuelle)."""
    updates = {'name': name, 'location': location, 'kind': kind}
    with _transaction() as conn:
        row = conn.execute('SELECT name, location, kind FROM zones WHERE num=?',
                           (num,)).fetchone()
        current = _text_columns(row) if row else dict.fromkeys(EDITABLE_COLUMNS, '')
        merged = {col: current[col] if updates[col] is None else updates[col]
                  for col in EDITABLE_COLUMNS}
        conn.execute("""INSERT INTO zones (num, name, location, kind) VALUES (?, ?, ?, ?)
                        ON CONFLICT(num) DO UPDATE SET
                          name=excluded.name, location=excluded.location, kind=excluded.kind""",
                     (num, merged['name'], merged['location'], merged['kind']))
    return {'num': num, **merged}


def _seed():
    """Ajoute les zones connues ABSENTES de la base (additif, à chaque démarrage).

    N'écrase jamais une zone déjà présente : les libellés édités depuis l'UI sont
    préservés. Un redémarrage suffit donc pour récupérer une zone ajoutée au seed.
    """
    try:
        with open(SEED_PATH, encoding='utf-8') as f:
            seed = json.load(f)
    except (OSError, ValueError):
        return
    known = get_all().keys()
    for num, info in seed.items():
        if int(num) not in known:
            set_zone(int(num), **{col: info.get(col, '') for col in EDITABLE_COLUMNS})
