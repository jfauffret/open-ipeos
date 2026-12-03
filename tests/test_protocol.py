"""Tests unitaires du protocole (purs, sans réseau).

Lancer :  python -m pytest tests/        (ou simplement : python tests/test_protocol.py)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ipeos import protocol as P  # noqa: E402


# ---- Réponse GetZone synthétique (format RÉEL confirmé sur la centrale 23/11) ----
# Ordre des champs et encodage du Voice relevés en vrai : Type, Voice, Name, Bell ;
# Voice = TYP,<label>|<valeur> avec valeur base 1 (CX|1 continu, MC|2 inter., NO|3 muet).
GETZONE = (
    "<Root><Host><GetZone>"
    "<Total>S32,0,40|40</Total><Offset>S32,0,40|0</Offset><Ln>S32,0,10|10</Ln>"
    "<L0><Type>TYP,DE|1</Type><Voice>TYP,CX|1</Voice>"
    "<Name>STR,16|vol. cuisine</Name><Bell>BOL|F</Bell></L0>"
    "<L8><Type>TYP,DE|1</Type><Voice>TYP,NO|3</Voice>"
    "<Name>STR,7|Couloir</Name><Bell>BOL|F</Bell></L8>"
    "<Err>ERR|00</Err></GetZone></Host></Root>"
)


def test_parse_zone_voice_and_raw():
    zones = P.parse_zone(GETZONE)
    # L0 -> zone 1, L8 -> zone 9
    assert zones[1]['name'] == 'vol. cuisine'
    assert zones[1]['type_id'] == 1
    assert zones[1]['voice_idx'] == 1          # valeur brute
    assert zones[1]['voice_label'] == 'CX'
    assert zones[1]['voice_mode'] == 'continu'  # décodé par le label
    assert zones[9]['voice_label'] == 'NO'
    assert zones[9]['voice_mode'] == 'muet'
    # le bloc brut est conservé pour le read-modify-write
    assert '<Voice>TYP,NO|3</Voice>' in zones[9]['raw']


def test_voice_mode_mapping():
    assert P.voice_label_to_mode('CX') == 'continu'
    assert P.voice_label_to_mode('MC') == 'intermittent'
    assert P.voice_label_to_mode('NO') == 'muet'
    assert P.voice_label_to_mode('') == ''
    assert P.voice_label_to_mode('ZZ') == ''
    assert P.mode_to_voice_token('continu') == 'TYP,CX|1'
    assert P.mode_to_voice_token('intermittent') == 'TYP,MC|2'
    assert P.mode_to_voice_token('muet') == 'TYP,NO|3'
    assert P.mode_to_voice_token('inconnu') is None


def test_set_zone_voice_swaps_only_voice():
    raw = P.parse_zone(GETZONE)[1]['raw']  # zone 1, actuellement continu (CX|1)
    xml = P.set_zone_config(1, raw, voice_mode='muet')
    # Voice remplacé par Muet (NO|3), le reste réécrit verbatim
    assert '<Voice>TYP,NO|3</Voice>' in xml
    assert '<Voice>TYP,CX|1</Voice>' not in xml
    assert '<Name>STR,16|vol. cuisine</Name>' in xml
    assert '<Type>TYP,DE|1</Type>' in xml
    assert '<Bell>' not in xml                   # Bell JAMAIS renvoyé (comme l'appli d'origine)
    assert '<Pos>S32,1,1|0</Pos>' in xml          # Pos 0-based : zone 1 -> 0
    assert xml.startswith('<Root><Host><SetZone>')
    assert xml.endswith('</SetZone></Host></Root>')


def test_set_zone_voice_noop_on_already_muet():
    raw = P.parse_zone(GETZONE)[9]['raw']  # zone 9, déjà muet
    xml = P.set_zone_config(9, raw, voice_mode='muet')
    assert '<Voice>TYP,NO|3</Voice>' in xml
    assert '<Pos>S32,1,1|8</Pos>' in xml          # zone 9 -> 8


def test_set_zone_voice_omits_absent_bell():
    raw = ("<Type>TYP,DE|1</Type><Voice>TYP,CX|1</Voice>"
           "<Name>STR,7|Couloir</Name>")  # pas de Bell
    xml = P.set_zone_config(9, raw, voice_mode='intermittent')
    assert '<Bell>' not in xml          # champ absent : on ne l'invente pas
    assert '<Voice>TYP,MC|2</Voice>' in xml
    assert '<Name>STR,7|Couloir</Name>' in xml


def test_next_page_offset_follows_real_count():
    # Centrale qui pagine par 2 (Total=40) : il faut enchaîner 0 -> 2 -> 4 ...
    head = ("<Root><Host><GetZone><Total>S32,0,40|40</Total>"
            "<Offset>S32,0,40|%d</Offset><Ln>S32,0,10|2</Ln></GetZone></Host></Root>")
    assert P.next_page_offset(head % 0, 2) == 2
    assert P.next_page_offset(head % 36, 2) == 38
    assert P.next_page_offset(head % 38, 2) is None   # 38+2 = 40 = Total -> fini
    assert P.next_page_offset(head % 0, 0) is None     # aucune entrée -> stop
    # Total court
    short = ("<Root><Host><GetZone><Total>S32,0,40|4</Total>"
             "<Offset>S32,0,40|2</Offset></GetZone></Host></Root>")
    assert P.next_page_offset(short, 2) is None


def test_set_zone_config_type_and_voice():
    raw = P.parse_zone(GETZONE)[1]['raw']     # zone 1 : Type DE|1, Voice CX|1
    xml = P.set_zone_config(2, raw, voice_mode='continu', zone_type='interieure')
    assert '<Pos>S32,1,1|1</Pos><Type>TYP,IN|3</Type><Voice>TYP,CX|1</Voice>' in xml
    assert '<Name>STR,16|vol. cuisine</Name>' in xml          # nom réécrit tel quel
    for kwargs in ({}, {'zone_type': 'incendie'}, {'voice_mode': 'fort'}):
        try:
            P.set_zone_config(2, raw, **kwargs)
        except ValueError:
            continue
        raise AssertionError('doit lever ValueError : %r' % kwargs)


def test_set_zone_config_name():
    raw = P.parse_zone(GETZONE)[1]['raw']     # Name STR,16|vol. cuisine
    xml = P.set_zone_config(2, raw, name='  Salon   Cheminée ')
    assert '<Pos>S32,1,1|1</Pos><Type>TYP,DE|1</Type><Voice>TYP,CX|1</Voice>' in xml
    assert '<Name>STR,16|Salon Cheminée</Name>' in xml


def test_fit_zone_name():
    assert P.fit_zone_name('Fenetre salon - droite', 16) == 'Fenetre salon'
    assert P.fit_zone_name('Salle à manger', 16) == 'Salle à manger'    # 15 octets
    assert P.fit_zone_name('Entrée', 5) == 'Entr'                       # pas de « é » coupé
    assert P.zone_name_capacity('<Name>STR,12|x</Name>') == 12
    for bad in ('', '   ', 'a<b', 'R&D', 'x|y'):
        try:
            P.fit_zone_name(bad)
        except ValueError:
            continue
        raise AssertionError('doit être refusé : %r' % bad)


def test_zone_types_match_keypad():
    # Libellés et numéros du clavier ; les jetons écrivibles concordent avec eux.
    assert P.ZONE_TYPES == {0: 'Inactif', 1: 'Temporisation', 2: 'Périmétrique',
                            3: 'Intérieure', 4: 'Urgence', 5: '24h'}
    for key, token in P.ZONE_TYPE_TOKENS.items():
        number = int(token.rsplit('|', 1)[1])
        assert P.ZONE_TYPES[number].lower().replace('é', 'e') == key


def test_zone_pos_is_zero_based_and_bounded():
    # Régression : Pos=1 écrivait la zone 2 sur la vraie centrale (25/11/2026).
    assert P.zone_pos(1) == 0 and P.zone_pos(40) == 39
    for bad in (0, 41, -1):
        try:
            P.zone_pos(bad)
        except ValueError:
            continue
        raise AssertionError('zone %r doit être refusée' % bad)


def test_set_zone_voice_rejects_bad_mode():
    try:
        P.set_zone_config(1, '<Voice>TYP,CX|0</Voice>', voice_mode='fort')
    except ValueError:
        pass
    else:
        raise AssertionError('un mode inconnu doit lever ValueError')


# ---- SetSys : lecture-modif-écriture, seuls les champs ciblés changent ----
GETSYS = (
    "<Root><Host><GetSys>"
    "<InDelay>S32,0,255|10</InDelay><OutDelay>S32,0,255|20</OutDelay>"
    "<AlarmTime>S32,0,255|180</AlarmTime><WlLoss>S32,0,255|0</WlLoss>"
    "<AcLoss>S32,0,255|0</AcLoss><ComLoss>S32,0,255|0</ComLoss>"
    "<ArmVoice>BOL|T</ArmVoice><ArmReport>BOL|T</ArmReport><ForceArm>BOL|F</ForceArm>"
    "<DoorCheck>BOL|F</DoorCheck><BreakCheck>BOL|F</BreakCheck><AlarmLimit>BOL|F</AlarmLimit>"
    "<Err>ERR|00</Err></GetSys></Host></Root>"
)


def test_parse_sys_and_set_sys_rmw():
    fields = P.parse_sys(GETSYS)
    assert P.sys_value(fields['InDelay']) == 10
    assert P.sys_value(fields['AlarmTime']) == 180
    # on ne change qu'InDelay et OutDelay : AlarmTime et les BOL restent intacts
    xml = P.set_sys(fields, {'InDelay': 30, 'OutDelay': 45})
    assert '<InDelay>S32,0,255|30</InDelay>' in xml
    assert '<OutDelay>S32,0,255|45</OutDelay>' in xml
    assert '<AlarmTime>S32,0,255|180</AlarmTime>' in xml   # inchangé
    assert '<ArmVoice>BOL|T</ArmVoice>' in xml             # inchangé
    # tous les champs doivent être présents (SetSys les exige)
    for f in P.SYS_FIELDS:
        assert ('<%s>' % f) in xml


def test_set_sys_refuses_incomplete():
    try:
        P.set_sys({'AlarmTime': 'S32,0,255|180'}, {'AlarmTime': 0})
    except KeyError:
        pass
    else:
        raise AssertionError('une config incomplète doit lever KeyError')


# ---- GetTemperature (best-effort, commande expérimentale) ----
def test_parse_temperature_list():
    clair = ("<Root><Host><GetTemperature><Total>S32,0,40|2</Total>"
             "<Offset>S32,0,40|0</Offset><Ln>S32,0,10|2</Ln>"
             "<L0><Num>S32,1,40|1</Num><Value>S32,0,99|21</Value><Unit>STR,1|C</Unit></L0>"
             "<L1><Num>S32,1,40|2</Num><Value>S32,0,99|19</Value><Unit>STR,1|C</Unit></L1>"
             "<Err>ERR|00</Err></GetTemperature></Host></Root>")
    reads = P.parse_temperature(clair)
    assert len(reads) == 2, reads
    assert reads[0]['value'] == '21' and reads[0]['num'] == '1' and reads[0]['unit'] == 'C'
    assert reads[1]['value'] == '19'


def test_parse_temperature_empty_echo():
    # réponse « écho vide » = commande non supportée -> liste vide, pas d'exception
    clair = ("<Root><Host><GetTemperature><Total></Total><Offset>S32,0,40|0</Offset>"
             "<Ln></Ln><Err></Err></GetTemperature></Host></Root>")
    assert P.parse_temperature(clair) == []


def test_parse_temperature_single_value():
    clair = ("<Root><Host><GetTemperature><Temperature>S32,0,99|23</Temperature>"
             "<Unit>STR,1|C</Unit><Err>ERR|00</Err></GetTemperature></Host></Root>")
    reads = P.parse_temperature(clair)
    assert len(reads) == 1 and reads[0]['value'] == '23'


def test_parse_temperature_real_frame_defaults_unit_c():
    # Trame RÉELLE confirmée le 24/11 : unité vide -> on affiche °C par défaut.
    clair = ("<Root><Host><GetTemperature><Temperature>STR,4|20.4</Temperature>"
             "<Unit/><Err>ERR|00</Err></GetTemperature></Host></Root>")
    reads = P.parse_temperature(clair)
    assert len(reads) == 1
    assert reads[0]['value'] == '20.4'
    assert reads[0]['unit'] == 'C'


# ---- Trames ----
def test_encode_frame_roundtrip_non_ascii():
    # La longueur d'en-tête doit compter les OCTETS : « é » = 2 octets en UTF-8.
    xml = '<Name>STR,6|Entrée</Name>'
    frames, rest = P.parse_frames(P.encode_frame(xml, 7))
    assert rest == b''
    assert [(m, x) for m, x, _ in frames] == [('@ieM', xml)]


def test_parse_frames_keeps_magic_split_across_reads():
    frame = P.encode_frame('<a/>', 1)
    frames, rest = P.parse_frames(P.KEEPALIVE + frame[:2])
    assert [m for m, _, _ in frames] == ['%maI']
    assert rest == frame[:2]                        # conservé pour le prochain recv
    frames, rest = P.parse_frames(rest + frame[2:])
    assert [(m, x) for m, x, _ in frames] == [('@ieM', '<a/>')] and rest == b''


def test_parse_frames_rejects_non_digit_length():
    # '-020' faisait reculer le curseur -> boucle infinie. Doit être ignoré.
    good = P.encode_frame('<a/>', 1)
    frames, _ = P.parse_frames(b'@ieM-020' + b'0' * 20 + good)
    assert [(m, x) for m, x, _ in frames] == [('@ieM', '<a/>')]


def test_encode_frame_rejects_seq_overflow():
    try:
        P.encode_frame('<a/>', P.SEQ_MAX + 1)
    except ValueError:
        pass
    else:
        raise AssertionError('un seq sur 5 chiffres doit être refusé')


def test_status_aliases():
    assert P.STATUS_FR['ARMED_AWAY'] == P.STATUS_FR['ARM'] == 'Armé (total)'
    assert P.STATUS_EVENT['DISARMED'] == ('1401', 'Désarmement')


if __name__ == '__main__':
    fns = [v for k, v in sorted(globals().items()) if k.startswith('test_') and callable(v)]
    for fn in fns:
        fn()
        print('ok', fn.__name__)
    print('\n%d tests OK' % len(fns))
