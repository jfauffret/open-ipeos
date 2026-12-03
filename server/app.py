"""
API web IPEOS (FastAPI) : expose l'état de la centrale et les zones, permet de
nommer/localiser chaque zone, et sert l'interface web (carte des zones + walk test).

Lancement :
    cd ipeos-server
    pip install -r requirements.txt
    IPEOS_CENTRAL_ID=<id de la centrale> python -m server.app
    (puis ouvrir http://localhost:8080 ; la centrale doit pointer son
     « IP serveur Appli » vers cette machine, port 18034)

Les actions d'écriture (sirène, armement, réglages, son par zone) partent
uniquement d'un clic utilisateur : rien n'est déclenché automatiquement.
Configuration : variables IPEOS_* décrites dans server/config.py.
"""
import asyncio
import contextlib
import logging
import os
import sys
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

import uvicorn
from fastapi import Body, FastAPI, Path, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from ipeos import protocol as P
from ipeos.connector import PanelConnector

from . import accounts, db
from .auth import (LoginThrottle, host_without_port, is_loopback, machine_host_names,
                   normalize_host)
from .config import settings
from .link_watch import watch_link
from .name_sync import NameSync
from .notify import DEFAULT_SMS_CATEGORIES, Notifier, parse_categories, parse_free_sms

log = logging.getLogger(__name__)

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'web')

ABNORMAL_FLAGS = frozenset({'alarm', 'fault', 'low_battery', 'rf_loss'})

# Réglages système modifiables depuis l'UI : clé API -> (champ GetSys, min, max).
# Bornes volontairement larges mais sûres ; la centrale refuse de toute façon
# une valeur hors de ses propres limites.
SETTINGS_FIELDS = {
    'in_delay': ('InDelay', 0, 600),       # délai d'entrée (s)
    'out_delay': ('OutDelay', 0, 600),     # délai de sortie (s)
    'alarm_time': ('AlarmTime', 0, 3600),  # durée de sirène (s)
}

ALARM_ACTION_LABELS = {'ARM': 'Armement total demandé', 'STAY': 'Armement partiel demandé',
                       'DISARM': 'Désarmement demandé', 'CLEAR': 'Annulation d\'alarme demandée'}
SETTING_LABELS = {'InDelay': 'délai d\'entrée', 'OutDelay': 'délai de sortie',
                  'AlarmTime': 'durée de sirène'}

MSG_PANEL_OFFLINE = 'centrale non connectée : commande refusée (aucun envoi différé)'
MSG_SYS_NOT_READ = 'config système pas encore relue ou centrale non connectée'
MSG_ZONE_NOT_READ = 'zone pas encore relue (GetZone) ou centrale non connectée'

ZONE_KINDS = frozenset({'', 'volumetrique', 'ouverture', 'autre'})
MAX_LABEL_LEN = 64

def record_event(**event):
    """Historique puis notification : chaque événement de la centrale est persisté dans
    SQLite (l'historique survit aux redémarrages, le firmware n'expose aucun journal
    lisible) ; seul un événement NOUVEAU (pas un doublon de push) est notifié."""
    if db.add_event(**event):
        notifier.handle(**event)


panel = PanelConnector(settings.central_id, port=settings.panel_port, on_event=record_event,
                       initial_seq=settings.seq_start, allowed_ips=settings.panel_ips)


def _zone_name(num):
    """Nom actuel d'une zone : celui de l'appli, sinon celui de la centrale."""
    return (db.get_all().get(num, {}).get('name')
            or panel.snapshot()['zones'].get(num, {}).get('panel_name') or '')


def _panel_state():
    snap = panel.snapshot()
    return {'alarm_status': snap.get('alarm_status'), 'siren_seconds': snap.get('siren_seconds')}


# Notifications push des événements (sirène en priorité), cf notify.py.
notifier = Notifier(settings.alert_url, parse_categories(settings.notify_events),
                    zone_name=_zone_name, panel_state=_panel_state,
                    sms_targets=parse_free_sms(settings.sms_free),
                    sms_categories=parse_categories(settings.sms_events,
                                                    DEFAULT_SMS_CATEGORIES))
# Noms de zone : l'appli est la référence, recopiée dans la centrale (cf name_sync.py).
name_sync = NameSync(panel)


@asynccontextmanager
async def lifespan(_app):
    db.init(settings.db_path)
    panel.start()
    if not settings.alert_url:
        log.warning('IPEOS_ALERT_URL non défini : une perte du lien centrale ne sera que '
                    'journalisée, sans alerte')
    elif notifier.categories:
        log.info('notifications d\'événements : %s', ', '.join(notifier.categories))
    if notifier.sms_targets:
        log.info('SMS Free Mobile vers %d ligne(s) : %s', len(notifier.sms_targets),
                 ', '.join(notifier.sms_categories) or 'aucun événement')
    notifier.start()
    watcher = asyncio.create_task(watch_link(panel, settings.alert_url))
    yield
    watcher.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watcher
    panel.stop()
    notifier.stop()


app = FastAPI(title='IPEOS', lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
# ---------- comptes et sessions (cf accounts.py) ----------
SESSION_COOKIE = 'ipeos_session'
PUBLIC_PATHS = frozenset({'/login', '/api/login'})
SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})
login_throttle = LoginThrottle()


def auth_required(config=settings) -> bool:
    """Connexion obligatoire dès qu'un compte existe, et toujours hors écoute locale."""
    return accounts.count_users() > 0 or not is_loopback(config.web_host)


def startup_error(config, user_count):
    """Message si la configuration est incomplète ou exposerait l'interface sans compte."""
    if not config.central_id:
        return ('Refus de démarrer : IPEOS_CENTRAL_ID n\'est pas défini (Id annoncé par la '
                'centrale à l\'appairage, cf .env.example).')
    if user_count == 0 and not is_loopback(config.web_host):
        return ('Refus de démarrer : IPEOS_WEB_HOST=%s rend l\'interface accessible depuis '
                'le réseau, mais aucun compte n\'existe. En créer un '
                '(python -m server.accounts add <nom>), ou écouter sur 127.0.0.1.'
                % config.web_host)
    return None


def _same_origin(request) -> bool:
    """Protection CSRF : une écriture venant d'un navigateur doit venir de cette page.

    Sans en-tête Origin ni Referer (curl, scripts), aucun navigateur n'est en jeu.
    """
    source = request.headers.get('origin') or request.headers.get('referer')
    if not source:
        return True
    return urlparse(source).netloc == request.headers.get('host', '')


# Noms d'hôte acceptés dans l'en-tête Host. Un site qui fait pointer son propre nom vers
# cette machine (DNS rebinding) envoie Host = son nom : il est refusé ici, avant tout.
ALLOWED_HOSTS = frozenset(machine_host_names() | {normalize_host(h) for h in settings.allowed_hosts}
                          | ({normalize_host(settings.web_host)}
                             if settings.web_host not in ('0.0.0.0', '::') else set()))

SECURITY_HEADERS = {
    'X-Frame-Options': 'DENY',                          # pas d'affichage dans une iframe
    'Content-Security-Policy': ("frame-ancestors 'none'; base-uri 'none'; "
                                "form-action 'self'; object-src 'none'"),
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
}


@app.middleware('http')
async def require_session(request, call_next):
    """Contrôle d'origine sur les écritures, puis session obligatoire sur TOUTES les routes
    (page et /static compris : un middleware couvre aussi les sous-applications montées)."""
    if request.method not in SAFE_METHODS and not _same_origin(request):
        log.warning('requête %s %s refusée : origine %r', request.method, request.url.path,
                    request.headers.get('origin') or request.headers.get('referer'))
        return JSONResponse({'error': 'origine de la requête refusée'}, status_code=403)
    request.state.user = None
    if not auth_required():
        return await call_next(request)
    request.state.user = accounts.session_user(request.cookies.get(SESSION_COOKIE))
    if request.state.user or request.url.path in PUBLIC_PATHS:
        return await call_next(request)
    if request.url.path.startswith('/api/'):
        return JSONResponse({'error': 'connexion requise'}, status_code=401)
    return RedirectResponse('/login?next=' + quote(request.url.path), status_code=303)


@app.middleware('http')
async def security_headers(request, call_next):
    """En-têtes anti-clickjacking / anti-sniffing sur TOUTES les réponses (401 et
    redirections comprises : ce middleware enveloppe le contrôle de session)."""
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    return response


@app.middleware('http')
async def trusted_host(request, call_next):
    """Refuse (400) tout en-tête Host inconnu : dernier ajouté = premier exécuté."""
    host = host_without_port(request.headers.get('host', ''))
    if host not in ALLOWED_HOSTS:
        log.warning('requête refusée : en-tête Host inconnu %r (IPEOS_ALLOWED_HOSTS ?)', host)
        return JSONResponse({'error': 'nom d\'hôte non autorisé'}, status_code=400)
    return await call_next(request)


def _who(request):
    user = getattr(request.state, 'user', None)
    return user['name'] if user else 'accès local'


def _audit(request, label, zone=''):
    """Trace dans l'historique QUI a déclenché une action (source « user »)."""
    who = _who(request)
    db.add_event(cid='ACTION', label='%s (%s)' % (label, who), zone=str(zone or ''),
                 source='user')


# ---------- helpers ----------
class InvalidInput(ValueError):
    """Entrée utilisateur invalide (-> HTTP 400 avec ce message)."""


def _ok(**data):
    return JSONResponse({'ok': True, **data})


def _error(message, status_code=400):
    return JSONResponse({'error': message}, status_code=status_code)


def _clamp(value, low, high):
    return max(low, min(value, high))


def _parse_bounded_int(payload, key, low, high):
    """Entier `payload[key]` compris dans [low, high], sinon InvalidInput.

    Accepte un entier JSON ou une chaîne de chiffres ('30'). Refuse booléens
    (True vaudrait 1) et décimaux (2.9 serait tronqué en 2) plutôt que d'écrire
    une valeur inattendue sur la centrale.
    """
    value = payload.get(key)
    if isinstance(value, str) and value.strip().lstrip('-').isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidInput(f'{key} manquant ou invalide')
    if not low <= value <= high:
        raise InvalidInput(f'{key} hors bornes ({low}-{high})')
    return value


def _apply_sys_settings(overrides):
    """Applique des réglages GetSys déjà validés ; 503 si la config n'est pas lue."""
    if not panel.set_sys(overrides):
        return _error(MSG_SYS_NOT_READ, 503)
    return None


# ---------- état ----------
def _is_zone_visible(num, flags, status, named):
    """Une zone nommée ou en anomalie est toujours visible ; sinon on masque les
    slots au-delà de settings.max_visible_unnamed et les zones vraiment vides."""
    if named or ABNORMAL_FLAGS & set(flags):
        return True
    if num > settings.max_visible_unnamed:
        return False
    return 'in_use' in flags or status != 0


def _zone_view(num, panel_zone, labels):
    flags = panel_zone.get('flags', [])
    return {
        'num': num,
        'status': panel_zone.get('status', 0),
        'flags': flags,
        'flags_fr': [P.ZONE_BITS_FR[f] for f in flags],
        'in_use': 'in_use' in flags,
        'alarm': 'alarm' in flags,
        'abnormal': bool(ABNORMAL_FLAGS & set(flags)),
        'type': panel_zone.get('type', ''),
        'panel_name': panel_zone.get('panel_name', ''),
        'name': labels.get('name', ''),
        # Nom tel qu'écrit dans la centrale (tronqué à 16 octets) et état de la synchro.
        'panel_name_target': name_sync.target(labels.get('name', ''), panel_zone),
        'name_sync': name_sync.status(num, labels.get('name', ''), panel_zone),
        'location': labels.get('location', ''),
        'kind': labels.get('kind', ''),
        'siren_mode': panel_zone.get('voice_mode', ''),
        'voice_raw': panel_zone.get('voice_raw', ''),  # diagnostic : valeur brute du Voice
    }


def _build_state():
    snap = panel.snapshot()
    labels_by_zone = db.get_all()
    zones = []
    for num in sorted(snap['zones'].keys() | labels_by_zone.keys()):
        panel_zone = snap['zones'].get(num, {})
        labels = labels_by_zone.get(num, {})
        if _is_zone_visible(num, panel_zone.get('flags', []), panel_zone.get('status', 0),
                            named=bool(labels.get('name'))):
            zones.append(_zone_view(num, panel_zone, labels))

    passthrough = ('connected', 'last_seen', 'alarm_status', 'alarm_status_fr',
                   'total_zones', 'siren_seconds', 'in_delay', 'out_delay', 'panel_time',
                   'temperature', 'temperature_raw', 'temperature_ts')
    return {
        **{key: snap.get(key) for key in passthrough},
        'zones': zones,
        # Historique persistant (SQLite), complété par le cache live au cas où une
        # insertion n'aurait pas encore eu lieu.
        'events': _with_zone_names(db.get_events(100) or snap['events'],
                                   labels_by_zone, snap['zones']),
    }


def _with_zone_names(events, labels_by_zone, panel_zones):
    """Ajoute `zone_name` à chaque événement lié à une zone : nom de l'appli (la
    référence), sinon celui de la centrale. C'est le nom ACTUEL de la zone."""
    named = []
    for event in events:
        zone = str(event.get('zone') or '')
        num = int(zone) if zone.isdigit() else 0
        name = (labels_by_zone.get(num, {}).get('name')
                or panel_zones.get(num, {}).get('panel_name') or '') if num else ''
        named.append({**event, 'zone_name': name})
    return named


@app.get('/api/state')
def api_state():
    return JSONResponse(_build_state())


# ---------- commandes ----------
@app.post('/api/siren')
def api_siren(request: Request, payload: dict = Body(...)):
    """Règle la durée de sirène. {"seconds": 0} coupe, {"seconds": N} rétablit."""
    field, low, high = SETTINGS_FIELDS['alarm_time']
    try:
        seconds = _parse_bounded_int(payload, 'seconds', low, high)
    except InvalidInput as exc:
        return _error(str(exc))
    refused = _apply_sys_settings({field: seconds})
    if refused:
        return refused
    _audit(request, 'Sirène coupée' if seconds == 0 else 'Sirène réglée à %d s' % seconds)
    notifier.note_user_action(_who(request))
    return _ok(seconds=seconds)


@app.post('/api/alarm')
def api_alarm(request: Request, payload: dict = Body(...)):
    """Arme / désarme. {"action": "ARM"|"DISARM"|"STAY"|"CLEAR"}."""
    action = (payload.get('action') or '').upper()
    if action not in P.ALARM_ACTIONS:
        return _error('action invalide')
    if not panel.set_alarm(action):
        return _error(MSG_PANEL_OFFLINE, 503)
    _audit(request, ALARM_ACTION_LABELS[action])
    notifier.note_user_action(_who(request))
    return _ok(action=action)


@app.post('/api/notify/test')
def api_notify_test(request: Request):
    """Envoie une notification de test sur tous les canaux (ntfy, SMS Free Mobile)."""
    if not notifier.url and not notifier.sms_targets:
        return _error('aucun canal configuré (IPEOS_ALERT_URL, IPEOS_SMS_FREE)', 503)
    if not notifier.test(_who(request)):
        return _error('échec d\'envoi (voir le journal du serveur)', 502)
    return _ok()


@app.post('/api/settings')
def api_settings(request: Request, payload: dict = Body(...)):
    """Règle les tempos système. Clés acceptées : in_delay, out_delay, alarm_time.

    Lecture-modif-écriture via SetSys : seuls les champs fournis changent.
    """
    try:
        overrides = {field: _parse_bounded_int(payload, key, low, high)
                     for key, (field, low, high) in SETTINGS_FIELDS.items()
                     if payload.get(key) is not None}
    except InvalidInput as exc:
        return _error(str(exc))
    if not overrides:
        return _error('aucun réglage fourni')
    refused = _apply_sys_settings(overrides)
    if refused:
        return refused
    _audit(request, 'Réglages : ' + ', '.join('%s %d s' % (SETTING_LABELS[f], v)
                                              for f, v in overrides.items()))
    if 'AlarmTime' in overrides:
        notifier.note_user_action(_who(request))
    return _ok(applied=overrides)


@app.post('/api/temperature/read')
def api_temperature_read():
    """Déclenche UNE lecture de température (commande GetTemperature).

    À la demande uniquement : la valeur apparaît ensuite dans /api/state
    (champ `temperature`). Jamais envoyée en boucle.
    """
    if not panel.request_temperature():
        return _error(MSG_PANEL_OFFLINE, 503)
    return _ok()


@app.post('/api/zones/{num}/siren')
def api_zone_siren(request: Request, num: int = Path(ge=1, le=P.MAX_ZONES),
                   payload: dict = Body(...)):
    """Change le son de sirène d'une zone : {"mode": "continu"|"intermittent"|"muet"}.

    SetZone en lecture-modif-écriture. ⚠️ Écrit sur la centrale.
    """
    mode = (payload.get('mode') or '').lower()
    if mode not in P.ZONE_VOICE_MODES:
        return _error('mode invalide (%s)' % '|'.join(P.ZONE_VOICE_MODES))
    if not panel.set_zone_voice(num, mode):
        return _error(MSG_ZONE_NOT_READ, 503)
    _audit(request, 'Son de la zone %d : %s' % (num, mode), zone=num)
    return _ok(num=num, mode=mode)


@app.post('/api/zones/{num}/type')
def api_zone_type(request: Request, num: int = Path(ge=1, le=P.MAX_ZONES),
                  payload: dict = Body(...)):
    """Change le type d'une zone : {"type": "interieure"|"perimetrique"|"temporisation"}.

    SetZone en lecture-modif-écriture. ⚠️ Écrit sur la centrale, et le type change
    le comportement de l'alarme (délai d'entrée ou déclenchement immédiat).
    """
    zone_type = (payload.get('type') or '').lower()
    if zone_type not in P.ZONE_TYPE_TOKENS:
        return _error('type invalide (%s)' % '|'.join(P.ZONE_TYPE_TOKENS))
    if not panel.set_zone_config(num, zone_type=zone_type):
        return _error(MSG_ZONE_NOT_READ, 503)
    _audit(request, 'Type de la zone %d : %s' % (num, zone_type), zone=num)
    return _ok(num=num, type=zone_type)


def _push_panel_name(request, num, name):
    """Écrit `name` dans la centrale si besoin ; -> (réponse JSON de synchro, code HTTP)."""
    zone = panel.snapshot()['zones'].get(num, {})
    try:
        result = name_sync.push(num, name, zone)
    except ValueError as exc:
        return {'status': 'invalid', 'error': str(exc)}, 400
    if result['status'] == 'sent':
        _audit(request, 'Nom de la zone %d : « %s »' % (num, result['name']), zone=num)
    return result, (503 if result['status'] == 'offline' else 200)


@app.post('/api/zones/{num}/panel_name')
def api_zone_panel_name(request: Request, num: int = Path(ge=1, le=P.MAX_ZONES),
                        payload: dict = Body(...)):
    """Écrit le nom d'une zone DANS LA CENTRALE : {"name": "Cuisine"}.

    Sans `name`, reprend le nom saisi dans l'appli (bouton « Envoyer vers la centrale »).
    Tronqué à la capacité de la centrale (16 octets) ; la réponse donne le nom envoyé
    et `status` : sent | unchanged | offline (503) | invalid (400). ⚠️ Écrit sur la centrale.
    """
    name = payload.get('name')
    if name is None:
        name = db.get_all().get(num, {}).get('name', '')
    if not isinstance(name, str):
        return _error('name invalide')
    result, status_code = _push_panel_name(request, num, name)
    if status_code != 200:
        return _error(result.get('error') or MSG_ZONE_NOT_READ, status_code)
    return _ok(num=num, **result)


def _validate_labels(payload):
    """Libellés de zone fournis (None = inchangé), validés ; sinon InvalidInput."""
    labels = {col: payload.get(col) for col in db.EDITABLE_COLUMNS}
    for col, value in labels.items():
        if value is not None and (not isinstance(value, str) or len(value) > MAX_LABEL_LEN):
            raise InvalidInput(f'{col} invalide (texte, {MAX_LABEL_LEN} caractères max)')
    name = labels['name']
    if name is not None and P.FORBIDDEN_NAME_CHARS & set(name):
        raise InvalidInput('name : caractères interdits (< > & |), refusés par la centrale')
    if labels['kind'] is not None and labels['kind'] not in ZONE_KINDS:
        raise InvalidInput('kind invalide (%s)' % '|'.join(sorted(k for k in ZONE_KINDS if k)))
    return {col: (v.strip() if isinstance(v, str) else v) for col, v in labels.items()}


@app.post('/api/zones/{num}')
def api_set_zone(request: Request, num: int = Path(ge=1, le=P.MAX_ZONES),
                 payload: dict = Body(...)):
    """Met à jour les libellés locaux d'une zone (name / location / kind).

    Un `name` non vide est aussi écrit dans la centrale (s'il diffère) : la réponse
    contient alors `panel` = {status: sent|unchanged|offline, name, truncated}. Le nom
    local est enregistré même si la centrale est déconnectée (elle reste « à
    synchroniser », cf `name_sync` dans /api/state).
    """
    try:
        labels = _validate_labels(payload)
    except InvalidInput as exc:
        return _error(str(exc))
    row = db.set_zone(num, **labels)
    if labels['name']:
        row['panel'], _ = _push_panel_name(request, num, labels['name'])
    return JSONResponse(row)


# ---------- connexion ----------
@app.get('/login')
def login_page():
    return FileResponse(os.path.join(WEB_DIR, 'login.html'),
                        headers={'Cache-Control': 'no-store, max-age=0'})


@app.post('/api/login')
def api_login(request: Request, payload: dict = Body(...)):
    """{"name", "password"} -> cookie de session (30 jours, HttpOnly, SameSite=Strict)."""
    address = request.client.host if request.client else '?'
    if login_throttle.is_locked(address):
        return _error('Trop d\'échecs de connexion : réessayer dans quelques minutes.', 429)
    name, password = payload.get('name'), payload.get('password')
    if not isinstance(name, str) or not isinstance(password, str):
        return _error('nom et mot de passe requis')
    user = accounts.authenticate(name, password)
    if user is None:
        if login_throttle.record_failure(address):
            log.warning('connexion : %s bloquée après trop d\'échecs', address)
        else:
            log.warning('connexion refusée pour %s depuis %s',
                        repr(name) if accounts.user_exists(name) else '(nom inconnu)', address)
        return _error('Nom ou mot de passe incorrect.', 401)
    login_throttle.record_success(address)
    token = accounts.create_session(user['id'], request.headers.get('user-agent', ''))
    log.info('connexion de %s depuis %s', user['name'], address)
    response = _ok(name=user['name'])
    response.set_cookie(SESSION_COOKIE, token, max_age=accounts.SESSION_S, path='/',
                        httponly=True, samesite='strict', secure=request.url.scheme == 'https')
    return response


@app.post('/api/logout')
def api_logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        accounts.delete_session(token)
    response = _ok()
    response.delete_cookie(SESSION_COOKIE, path='/')
    return response


@app.get('/api/me')
def api_me(request: Request):
    """Compte connecté (None en accès local sans compte) et connexion obligatoire ou non."""
    user = getattr(request.state, 'user', None)
    return JSONResponse({'name': user['name'] if user else None,
                         'auth_required': auth_required()})


# ---------- lecture / diagnostic ----------
@app.get('/api/events')
def api_events(limit: int = 100):
    """Historique persistant des événements (enregistrés en SQLite)."""
    events = db.get_events(_clamp(limit, 1, 500))
    return JSONResponse({'events': _with_zone_names(events, db.get_all(),
                                                    panel.snapshot()['zones'])})


@app.get('/api/debug/frames')
def api_debug_frames(contains: str = '', limit: int = 120):
    """Diagnostic : dernières trames brutes échangées avec la centrale.

    `>` = commande envoyée, `<` = réponse reçue. Filtre optionnel `?contains=GetLog`
    (ou GetTemperature, SetZone…). Lecture seule.
    """
    frames = panel.recent_frames(contains=contains or None, limit=_clamp(limit, 1, 400))
    return JSONResponse({'count': len(frames), 'frames': frames})


@app.get('/api/debug/link')
def api_debug_link():
    """Diagnostic lisible du lien : la centrale répond-elle ? rebouclage du seq validé ?"""
    return JSONResponse(panel.link_health())


@app.get('/api/debug/zone/{num}')
def api_debug_zone(num: int):
    """Diagnostic : bloc GetZone brut d'une zone (pour caler l'encodage du champ Voice)."""
    zone = panel.snapshot()['zones'].get(num, {})
    return JSONResponse({
        'num': num,
        'raw': zone.get('_raw', ''),
        'voice_raw': zone.get('voice_raw', ''),
        'voice_idx': zone.get('voice_idx'),
        'voice_label': zone.get('voice_label', ''),
        'voice_mode': zone.get('voice_mode', ''),
        'panel_name': zone.get('panel_name', ''),
        'type_id': zone.get('type_id'),
    })


# ---------- interface web ----------
@app.get('/')
def index():
    # no-store : pendant la phase d'itération rapide, on évite que le navigateur
    # serve une ancienne version du HTML/JS.
    return FileResponse(os.path.join(WEB_DIR, 'index.html'),
                        headers={'Cache-Control': 'no-store, max-age=0'})


app.mount('/static', StaticFiles(directory=WEB_DIR), name='static')


def main():
    logging.basicConfig(level=settings.log_level,
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    db.init(settings.db_path)
    users = accounts.count_users()
    error = startup_error(settings, users)
    if error:
        sys.exit(error)
    if users == 0:
        log.warning('aucun compte : interface web SANS connexion, accessible depuis cette '
                    'machine seulement (%s)', settings.web_host)
    if not settings.panel_ips:
        log.warning('IPEOS_PANEL_IPS non défini : tout appareil du réseau peut se connecter au '
                    'port de la centrale (conseillé : l\'adresse fixe de la centrale)')
    log.info('noms d\'hôte acceptés : %s', ', '.join(sorted(ALLOWED_HOSTS)))
    # proxy_headers : derrière un reverse proxy LOCAL, l'adresse réelle du client est
    # celle du proxy -> on lit X-Forwarded-For, uniquement s'il vient de 127.0.0.1.
    uvicorn.run(app, host=settings.web_host, port=settings.web_port,
                proxy_headers=True, forwarded_allow_ips='127.0.0.1')


if __name__ == '__main__':
    main()
