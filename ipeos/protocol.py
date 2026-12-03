"""
Protocole Meian / iAlarm de la centrale Atlantic'S IPEOS (rétro-ingénierie).

Implémentation validée sur la vraie centrale (22/11/2026). La centrale appelle
notre serveur sur TCP 18034 et parle un protocole XML chiffré par XOR (clé fixe
de 128 octets). Toutes les trames : en-tête 16o + corps chiffré + trailer 4o.

Poignée de main (handshake) découverte :
  1. la centrale s'annonce en  @naP  /Root/Pair/Device
  2. on répond l'ack en  @ieM  reprenant /Root/Pair/Device + <Err>ERR|00</Err>
  3. on envoie  %maI  (4 octets) toutes les ~8 s  -> lien permanent
  4. on peut alors envoyer des commandes @ieM (GetAlarmStatus, GetByWay, ...)
  5. la centrale pousse les événements en @alA (/Root/Host/Alarm)

Vocabulaire : un champ XML a la forme <Tag>TYPE,meta|valeur</Tag>.
  - « contenu brut » = tout ce qui est entre les balises ('S32,0,255|180')
  - « valeur »       = la partie après '|' ('180')
"""
import re

# ---------------------------------------------------------------------------
# Trames
# ---------------------------------------------------------------------------
# Clé XOR de 128 octets (extraite du firmware / des clients open-source).
KEY = bytes.fromhex(
    '0c384e4e62382d620e384e4e44382d300f382b382b0c5a6234384e304e4c372b'
    '10535a0c20432d171142444e58422c421157322a204036172056446262382b5f'
    '0c384e4e62382d620e385858082e232c0f382b382b0c5a62343830304e2e362b'
    '10545a0c3e432e1711384e625824371c1157324220402c17204c444e624c2e12')

KEEPALIVE = b'%maI'
MAGICS = (b'@ieM', b'@naP', b'@alA', b'!lmX')
MAGIC_LEN = 4
HEADER_LEN = 16       # magic(4) + longueur(4) + seq(4) + '0000'
TRAILER_LEN = 4       # seq sur 4 chiffres
SEQ_MAX = 9999        # seq écrit sur 4 chiffres : doit boucler avant 10000

MAX_ZONES = 40        # emplacements de zone de la centrale


def xor_cipher(data: bytes) -> bytes:
    """Chiffre/déchiffre (XOR symétrique) avec la clé fixe de 128 octets."""
    return bytes(byte ^ KEY[i & 0x7f] for i, byte in enumerate(data))


def encode_frame(xml: str, seq: int = 0) -> bytes:
    """Trame @ieM : en-tête(16) + corps chiffré + trailer seq(4).

    La longueur annoncée est celle du corps en OCTETS (et non en caractères) :
    c'est elle que `parse_frames` utilise pour découper le flux. Les deux champs
    numériques font exactement 4 chiffres : au-delà, la trame serait corrompue.
    """
    if not 0 <= seq <= SEQ_MAX:
        raise ValueError('seq hors bornes (0-%d): %r' % (SEQ_MAX, seq))
    body = xor_cipher(xml.encode())
    if len(body) > 9999:
        raise ValueError('corps de trame trop long (%d octets)' % len(body))
    return b'@ieM%04d%04d0000' % (len(body), seq) + body + b'%04d' % seq


def parse_frames(buf: bytes):
    """Extrait les trames complètes d'un flux TCP -> (frames, reste_non_consommé).

    frame = (magic: str, xml_clair: str, raw: bytes). %maI = 4 octets sans corps.
    Les octets non reconnus sont ignorés un par un (resynchronisation).
    """
    frames, pos, size = [], 0, len(buf)
    while pos < size:
        if pos + MAGIC_LEN > size:
            break                                   # magic coupé entre deux recv
        magic = buf[pos:pos + MAGIC_LEN]
        if magic == KEEPALIVE:
            frames.append((KEEPALIVE.decode(), '', magic))
            pos += MAGIC_LEN
            continue
        if magic not in MAGICS:
            pos += 1
            continue
        if pos + HEADER_LEN > size:
            break                                   # en-tête incomplet : attendre
        length_field = buf[pos + 4:pos + 8]
        if not length_field.isdigit():              # refuse '-020', ' 12', '1_2'…
            pos += 1                                # (sinon boucle infinie si < 0)
            continue
        body_len = int(length_field)
        body_start = pos + HEADER_LEN
        end = body_start + body_len + TRAILER_LEN
        if end > size:
            break                                   # corps incomplet : attendre
        xml = xor_cipher(buf[body_start:body_start + body_len]).decode('utf-8', 'replace')
        frames.append((magic.decode('ascii', 'replace'), xml, buf[pos:end]))
        pos = end
    return frames, buf[pos:]


# ---------------------------------------------------------------------------
# Accès aux champs XML
# ---------------------------------------------------------------------------
def tag(name: str, content='') -> str:
    """<name>content</name>"""
    return '<%s>%s</%s>' % (name, content, name)


def _host_command(cmd: str, inner: str = '') -> str:
    """Enveloppe standard d'une commande : /Root/Host/<cmd>…<Err/></cmd>."""
    return '<Root><Host>' + tag(cmd, inner + tag('Err')) + '</Host></Root>'


def _find_raw(name: str, xml: str):
    """Contenu brut d'un champ, ou None s'il est absent (distingue absent / vide)."""
    m = re.search(r'<%s>(.*?)</%s>' % (name, name), xml, re.S)
    return m.group(1) if m else None


def raw_field(name: str, xml: str) -> str:
    """Contenu EXACT (verbatim) d'un champ <name>…</name>, ou '' si absent."""
    return _find_raw(name, xml) or ''


def field(name: str, xml: str) -> str:
    """Valeur d'un champ <name>TYPE,meta|valeur</name> -> 'valeur' ('' si absent)."""
    m = re.search(r'<%s>[^|<]*\|?([^<]*)</%s>' % (name, name), xml)
    return m.group(1) if m else ''


def typ_label(name: str, xml: str) -> str:
    """Étiquette d'un champ TYP : <name>TYP,DISARM|1</name> -> 'DISARM'."""
    m = re.search(r'<%s>TYP,([^|,]+)\|' % name, xml)
    return m.group(1).strip() if m else ''


def _split_raw(raw: str):
    """'S32,0,255|180' -> ('S32,0,255', '180') ; sans '|' -> (raw, None)."""
    prefix, sep, value = raw.partition('|')
    return (prefix, value) if sep else (raw, None)


def _replace_value(raw: str, value) -> str:
    """Garde le préfixe type/méta de `raw` et remplace la valeur après '|'."""
    return '%s|%s' % (_split_raw(raw)[0], value)


def sys_value(raw: str):
    """Valeur entière après '|' (ex. 'S32,0,255|180' -> 180), sinon la chaîne brute."""
    prefix, value = _split_raw(raw)
    value = prefix if value is None else value
    try:
        return int(value)
    except ValueError:
        return value


# ---------------------------------------------------------------------------
# Commandes (chaînes XML, forme éprouvée sur la centrale)
# ---------------------------------------------------------------------------
def pair_ack(central_id: str) -> str:
    device = tag('Id', 'STR,%d|%s' % (len(central_id), central_id)) + tag('Err', 'ERR|00')
    return '<Root><Pair>' + tag('Device', device) + '</Pair></Root>'


def host_get(cmd: str, offset: int = None) -> str:
    """Commande /Root/Host/<cmd>. Avec offset -> commande paginée (GetByWay, GetZone…)."""
    if offset is None:
        return _host_command(cmd)
    paging = (tag('Total') + tag('Offset', 'S32,0,%d|%d' % (MAX_ZONES, offset)) + tag('Ln'))
    return _host_command(cmd, paging)


GET_STATUS = _host_command('GetAlarmStatus', tag('DevStatus'))

# Lecture de la température. ✅ FORME CONFIRMÉE sur la vraie centrale (24/11) : il
# faut les champs <Temperature>/<Unit>. La centrale répond
#   <GetTemperature><Temperature>STR,4|20.4</Temperature><Unit/>...</GetTemperature>
# (les formes « liste » et « minimale » renvoient un écho vide). À déclencher À LA
# DEMANDE uniquement (jamais en boucle) pour ne pas perturber la détection.
GET_TEMPERATURE = _host_command('GetTemperature', tag('Temperature') + tag('Unit'))

# Code TYP de chaque action d'armement.
ALARM_ACTIONS = {'ARM': 0, 'DISARM': 1, 'STAY': 2, 'CLEAR': 3}


def set_status(action: str) -> str:
    """action : une clé de ALARM_ACTIONS (ARM | DISARM | STAY | CLEAR)."""
    return _host_command('SetAlarmStatus',
                         tag('DevStatus', 'TYP,%s|%d' % (action, ALARM_ACTIONS[action])))


# ---- Réglages système (GetSys / SetSys) : contient la durée de sirène ----
# Ordre des champs imposé par la centrale (identique en lecture et en écriture).
SYS_FIELDS = ('InDelay', 'OutDelay', 'AlarmTime', 'WlLoss', 'AcLoss', 'ComLoss',
              'ArmVoice', 'ArmReport', 'ForceArm', 'DoorCheck', 'BreakCheck', 'AlarmLimit')

GET_SYS = _host_command('GetSys', ''.join(tag(f) for f in SYS_FIELDS))


def parse_sys(xml: str) -> dict:
    """Réponse GetSys -> {champ: contenu brut} (ex. AlarmTime -> 'S32,0,255|180').

    On garde le contenu EXACT renvoyé par la centrale (type + méta + valeur) pour
    pouvoir le réécrire tel quel : seule la valeur après '|' sera modifiée au besoin.
    """
    found = {name: _find_raw(name, xml) for name in SYS_FIELDS}
    return {name: raw for name, raw in found.items() if raw is not None}


def set_sys(fields: dict, overrides: dict = None) -> str:
    """Construit la commande SetSys en réécrivant TOUS les champs lus (read-modify-write).

    `fields`   : dict renvoyé par parse_sys (config actuelle, contenus bruts).
    `overrides`: {champ: nouvelle_valeur} à appliquer (ex. {'AlarmTime': 0}).
    Lève KeyError si un champ attendu manque (config pas encore lue) : on refuse
    d'écrire une config incomplète.
    """
    overrides = overrides or {}
    parts = []
    for name in SYS_FIELDS:
        raw = fields[name]  # KeyError volontaire si absent
        if name in overrides:
            raw = _replace_value(raw, overrides[name])
        parts.append(tag(name, raw))
    return _host_command('SetSys', ''.join(parts))


# ---- Son de sirène par zone (champ Voice de GetZone / SetZone) ----
# La centrale associe à chaque zone un « son de sirène » : Continu, Intermittent
# ou Muet. Dans le protocole c'est le champ TYP <Voice>, encodé TYP,<label>|<valeur>.
# ✅ CONFIRMÉ sur la vraie centrale (23/11/2026) : la VALEUR commence à 1 et le
# LABEL est la source de vérité -> on décode par le label (sans ambiguïté).
# Table unique : mode interne -> (label centrale, valeur).
_VOICE_TOKENS = {'continu': ('CX', 1), 'intermittent': ('MC', 2), 'muet': ('NO', 3)}
ZONE_VOICE_MODES = tuple(_VOICE_TOKENS)
_VOICE_LABEL_TO_MODE = {label: mode for mode, (label, _) in _VOICE_TOKENS.items()}

# Ordre des champs de SetZone (après Pos), imposé par la centrale. On réécrit
# verbatim Type/Voice/Name et on ne change que Voice (seul champ que la centrale
# accepte d'écrire via notre canal : le nom est ignoré, cf doc projet).
SET_ZONE_FIELDS = ('Type', 'Voice', 'Name')


def voice_label_to_mode(label) -> str:
    """Label centrale ('CX'/'MC'/'NO') -> mode interne ('continu'…), ou '' si inconnu."""
    return _VOICE_LABEL_TO_MODE.get((label or '').strip(), '')


def mode_to_voice_token(mode):
    """Mode interne -> contenu TYP exact à réécrire ('TYP,<label>|<valeur>'), ou None."""
    token = _VOICE_TOKENS.get(mode)
    return 'TYP,%s|%d' % token if token else None


def zone_pos(num: int) -> int:
    """Numéro de zone (1..40) -> valeur du champ <Pos> de SetZone, qui est 0-based.

    ⚠️ CONFIRMÉ sur la vraie centrale (25/11/2026) : <Pos>…|1</Pos> écrit la ZONE 2
    (même indexation que les listes L0, L1… de GetZone). L'ancien code envoyait le
    numéro de zone tel quel : chaque écriture « zone N » recopiait le type, le son et
    le nom de la zone N sur la zone N+1.
    """
    if not 1 <= num <= MAX_ZONES:
        raise ValueError('numéro de zone hors bornes (1-%d): %r' % (MAX_ZONES, num))
    return num - 1


def _build_set_zone(num: int, raw_block: str, changes: dict) -> str:
    """Trame SetZone : réécrit VERBATIM les champs lus dans `raw_block` et ne
    remplace que ceux présents dans `changes` (tag -> contenu brut). Un champ
    absent de GetZone n'est PAS inventé. Même principe sûr que set_sys."""
    parts = [tag('Pos', 'S32,1,1|%d' % zone_pos(num))]
    for name in SET_ZONE_FIELDS:
        content = changes[name] if name in changes else raw_field(name, raw_block)
        if content:
            parts.append(tag(name, content))
    return _host_command('SetZone', ''.join(parts))


# Types de zone ÉCRIVIBLES : uniquement les jetons relevés tels quels sur la vraie
# centrale (GetZone, 25/11/2026 ; SI|2 relu après réglage au clavier de la zone 12).
# Les autres types (inactif, urgence,
# 24h, cf ZONE_TYPES) existent mais leur label TYP n'a jamais été observé : on refuse
# de l'inventer. Pour en ajouter un : le régler sur une zone au clavier, relire le
# jeton dans /api/debug/zone/{n}, puis l'ajouter ici.
ZONE_TYPE_TOKENS = {'temporisation': 'TYP,DE|1', 'perimetrique': 'TYP,SI|2',
                    'interieure': 'TYP,IN|3'}


DEFAULT_NAME_CAPACITY = 16
FORBIDDEN_NAME_CHARS = set('<>&|')


def zone_name_capacity(raw_block: str) -> int:
    """Capacité du champ Name déclarée par la centrale ('STR,16|…' -> 16)."""
    m = re.match(r'STR,(\d+)\|', raw_field('Name', raw_block))
    return int(m.group(1)) if m else DEFAULT_NAME_CAPACITY


def fit_zone_name(name: str, capacity: int = DEFAULT_NAME_CAPACITY) -> str:
    """Nom prêt à écrire : espaces normalisés, tronqué à `capacity` OCTETS UTF-8 sans
    couper un caractère (on ignore si la capacité compte des caractères ou des
    octets : les octets sont le cas le plus strict), sans séparateur pendant en fin.

    Lève ValueError si le nom est vide ou contient un caractère qui casserait la
    trame XML ou le format TYPE|valeur.
    """
    text = ' '.join((name or '').split())
    if not text:
        raise ValueError('nom vide')
    if FORBIDDEN_NAME_CHARS & set(text):
        raise ValueError('caractères interdits dans un nom de centrale : < > & |')
    data = text.encode('utf-8')[:capacity]
    return data.decode('utf-8', 'ignore').rstrip(' -_.,;:/')


def set_zone_config(num: int, raw_block: str, voice_mode: str = None,
                    zone_type: str = None, name: str = None) -> str:
    """SetZone ne changeant que le son, le type et/ou le nom ; le reste est réécrit VERBATIM.

    Le nom reprend la capacité déclarée par GetZone (`STR,16|texte`), comme l'appli
    d'origine. Lève ValueError si un champ demandé est invalide ou si rien n'est demandé.
    """
    changes = {}
    if name is not None:
        capacity = zone_name_capacity(raw_block)
        changes['Name'] = 'STR,%d|%s' % (capacity, fit_zone_name(name, capacity))
    if voice_mode is not None:
        token = mode_to_voice_token(voice_mode)
        if token is None:
            raise ValueError('mode sirène inconnu: %r' % (voice_mode,))
        changes['Voice'] = token
    if zone_type is not None:
        if zone_type not in ZONE_TYPE_TOKENS:
            raise ValueError('type de zone non écrivible: %r' % (zone_type,))
        changes['Type'] = ZONE_TYPE_TOKENS[zone_type]
    if not changes:
        raise ValueError('aucun changement demandé')
    return _build_set_zone(num, raw_block, changes)


# ---------------------------------------------------------------------------
# Décodage des réponses
# ---------------------------------------------------------------------------
_RE_OFFSET = re.compile(r'<Offset>S32,[^|]*\|(\d+)</Offset>')
_RE_TOTAL = re.compile(r'<Total>S32,[^|]*\|(\d+)</Total>')
_RE_LIST_VALUE = re.compile(r'<L(\d+)>S32,[^|]*\|(\d+)</L\d+>')   # liste scalaire (GetByWay)
_RE_LIST_BLOCK = re.compile(r'<L(\d+)>(.*?)</L\d+>', re.S)        # liste de blocs (GetZone…)
_RE_TYP_VALUE = re.compile(r'\|(\d+)')


def _to_int(text: str):
    try:
        return int(text)
    except ValueError:
        return None


def parse_offset(xml: str) -> int:
    m = _RE_OFFSET.search(xml)
    return int(m.group(1)) if m else 0


def parse_total(xml: str):
    m = _RE_TOTAL.search(xml)
    return int(m.group(1)) if m else None


def parse_byway(xml: str) -> dict:
    """GetByWay -> {num_zone: valeur_bits}. Les zones sont numérotées à partir de 1."""
    offset = parse_offset(xml)
    return {offset + int(idx) + 1: int(val) for idx, val in _RE_LIST_VALUE.findall(xml)}


def parse_zone(xml: str) -> dict:
    """GetZone -> {num_zone: {'name', 'type_id', 'voice_*', 'raw'}}.

    `raw` = bloc XML brut de la zone, conservé pour un SetZone en lecture-modif-
    écriture (cf set_zone_config). `voice_mode` = son de sirène lisible (ou '').
    """
    offset = parse_offset(xml)
    zones = {}
    for idx, block in _RE_LIST_BLOCK.findall(xml):
        voice_raw = raw_field('Voice', block)
        voice_label = typ_label('Voice', block)          # 'CX' / 'MC' / 'NO'
        voice_value = _RE_TYP_VALUE.search(voice_raw)
        zones[offset + int(idx) + 1] = {
            'name': field('Name', block).strip(),
            'type_id': _to_int(field('Type', block)),
            'voice_idx': int(voice_value.group(1)) if voice_value else None,  # diagnostic
            'voice_label': voice_label,
            'voice_mode': voice_label_to_mode(voice_label),  # décodage par le label (sûr)
            'voice_raw': voice_raw,                          # contenu brut (diagnostic)
            'raw': block,
        }
    return zones


def next_page_offset(xml: str, count: int):
    """Offset de la page suivante d'une réponse paginée (Offset/Total), ou None si fini.

    La centrale pagine certaines listes (GetZone) par petits paquets dont la taille
    varie selon le volume des blocs : il ne faut donc PAS supposer 10 par page mais
    suivre le nombre réellement renvoyé. `count` = entrées reçues dans cette réponse.
    """
    if count <= 0:
        return None
    next_offset = parse_offset(xml) + count
    total = parse_total(xml)
    if total is not None and next_offset >= total:
        return None
    if next_offset >= MAX_ZONES:   # garde-fou
        return None
    return next_offset


def _first_field(xml: str, *names: str) -> str:
    """Valeur du premier champ non vide parmi `names` ('' si aucun)."""
    return next((v for v in (field(n, xml) for n in names) if v), '')


def parse_temperature(xml: str) -> list:
    """GetTemperature -> liste de relevés [{'idx', 'num', 'value', 'unit'}...].

    ✅ Forme confirmée sur la centrale (24/11) : réponse à valeur unique
    `<Temperature>STR,4|20.4</Temperature><Unit/>` (unité vide -> °C par défaut). On
    gère aussi une forme « liste » (Num/Value/Unit) par prudence. Renvoie [] si la
    réponse est un écho vide (ack sans relevé), pour ne pas effacer la dernière valeur.
    """
    readings = []
    for idx, block in _RE_LIST_BLOCK.findall(xml):
        value = _first_field(block, 'Value', 'Temperature', 'Temp')
        if value:
            readings.append({'idx': int(idx),
                             'num': _first_field(block, 'Num', 'Zone'),
                             'value': value,
                             'unit': field('Unit', block)})
    if readings:
        return readings
    value = _first_field(xml, 'Temperature', 'Temp').strip()
    if not value:
        return []
    # La centrale renvoie l'unité vide -> °C par défaut.
    return [{'idx': 0, 'num': '', 'value': value, 'unit': field('Unit', xml).strip() or 'C'}]


# ---------------------------------------------------------------------------
# Tables de décodage
# ---------------------------------------------------------------------------
ZONE_BITS = [(1, 'in_use'), (2, 'alarm'), (4, 'bypass'), (8, 'fault'),
             (16, 'low_battery'), (32, 'rf_loss')]

ZONE_BITS_FR = {'in_use': 'en service', 'alarm': 'ALARME', 'bypass': 'bypass',
                'fault': 'DÉFAUT', 'low_battery': 'PILE FAIBLE', 'rf_loss': 'PERTE RADIO'}

# Types de zone proposés par le CLAVIER de la centrale (relevé du 25/11/2026), dans
# l'ordre de leur numéro (la valeur après « | » du jeton TYP de GetZone).
ZONE_TYPES = {0: 'Inactif', 1: 'Temporisation', 2: 'Périmétrique', 3: 'Intérieure',
              4: 'Urgence', 5: '24h'}

CID_FR = {'1100': 'Urgence médicale', '1110': 'Incendie', '1120': 'Panique / agression',
          '1131': 'Périmètre', '1132': 'Intrusion', '1133': '24h', '1134': 'Zone retardée',
          '1137': 'Autoprotection', '1301': 'Coupure secteur', '1302': 'Batterie centrale faible',
          '1381': 'Détecteur perdu', '1384': 'Pile faible détecteur', '1401': 'Désarmement',
          '1406': 'Alarme annulée', '1455': 'Échec armement auto', '1570': 'Bypass',
          '3301': 'Secteur rétabli', '3302': 'Batterie rétablie', '3401': 'Armement',
          '3441': 'Armement partiel', '3570': 'Fin bypass'}
CID_INTRUSION = '1132'

# Le firmware renvoie selon les cas le nom court ou un alias de chaque état.
_STATUS_ALIASES = {'ARMED_AWAY': 'ARM', 'DISARMED': 'DISARM',
                   'ARMED_HOME': 'STAY', 'CANCEL': 'CLEAR'}
_STATUS_LABELS = {'ARM': 'Armé (total)', 'DISARM': 'Désarmé',
                  'STAY': 'Armé (partiel)', 'CLEAR': 'RAZ'}
# Événement synthétisé lors d'un CHANGEMENT d'état d'armement (la centrale ne pousse
# pas ces événements : on les déduit du GetAlarmStatus qu'on lit en continu).
_STATUS_CIDS = {'ARM': '3401', 'STAY': '3441', 'DISARM': '1401', 'CLEAR': '1406'}


def _expand_aliases(table: dict) -> dict:
    return {**table, **{alias: table[name] for alias, name in _STATUS_ALIASES.items()}}


STATUS_FR = _expand_aliases(_STATUS_LABELS)
STATUS_EVENT = _expand_aliases({s: (cid, CID_FR[cid]) for s, cid in _STATUS_CIDS.items()})


def decode_bits(value: int) -> list:
    """Valeur GetByWay -> liste de drapeaux (clés in_use/alarm/...)."""
    return [name for bit, name in ZONE_BITS if value & bit]
