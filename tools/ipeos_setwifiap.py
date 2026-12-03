#!/usr/bin/env python3
# ÉCRITURE : configure le Wi-Fi de la centrale IPEOS pour qu'elle rejoigne ta box,
# en rejouant la séquence de l'appli (SetWifiAp puis Reset).
# À lancer CONNECTÉ AU POINT D'ACCÈS IPEOS_WiFi.
#
# Usage : python3 ipeos_setwifiap.py <SSID_2.4GHz> <MOT_DE_PASSE_WIFI> [192.168.1.1]
# Exemple : python3 ipeos_setwifiap.py "MaBox-XXXX" "motdepasse-wifi"
#
# Contraintes firmware : SSID <= 32 caractères, mot de passe Wi-Fi <= 24 caractères.
import os, sys, socket, uuid
from collections import OrderedDict
import dicttoxml2
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ipeos.protocol import xor_cipher as xor  # noqa: E402  (clé + XOR partagés avec le serveur)

if len(sys.argv) < 3:
    print("Usage : python3 ipeos_setwifiap.py <SSID_2.4GHz> <MOT_DE_PASSE_WIFI> [IP]")
    sys.exit(1)

SSID = sys.argv[1]
WPWD = sys.argv[2]
HOST = sys.argv[3] if len(sys.argv) > 3 else "192.168.1.1"
PORT = 18034
# Identifiants d'usine du mode point d'accès (publics, documentés par le fabricant),
# surchargeables si ceux de la centrale ont été changés.
AP_USER = os.environ.get('IPEOS_AP_USER', 'admin')
AP_PASSWORD = os.environ.get('IPEOS_AP_PASSWORD', '12345')

if len(SSID.encode()) > 32:
    print("ERREUR : SSID > 32 caractères, non supporté par la centrale."); sys.exit(1)
if len(WPWD.encode()) > 24:
    print(f"ERREUR : mot de passe Wi-Fi de {len(WPWD)} caractères > 24, non supporté par la centrale.")
    print("Raccourcis le mot de passe Wi-Fi 2,4 GHz dans l'interface de ta box (<=24), ou crée un SSID 2,4 GHz dédié.")
    sys.exit(1)

def STR(t): t=str(t); return 'STR,%d|%s' % (len(t.encode()), t)
def PWD(t): return 'PWD,%d|%s' % (len(t.encode()), t)

class Conn:
    def __init__(s, host, port):
        s.s = socket.socket(); s.s.settimeout(6); s.s.connect((host, port)); s.seq = 0
    def send(s, path, cmd):
        parts = path.strip('/').split('/'); root = {}; e = root
        for i, p in enumerate(parts):
            e[p] = OrderedDict(cmd) if i == len(parts)-1 else {}; e = e[p]
        xml = dicttoxml2.dicttoxml(root, attr_type=False, root=False)
        s.seq += 1
        msg = b'@ieM%04d%04d0000%s%04d' % (len(xml), s.seq, xor(xml), s.seq)
        s.s.send(msg); data = s.s.recv(8192)
        return xor(data[16:-4]).decode(errors='replace') if data and len(data) > 20 else "(pas de reponse)"
    def close(s):
        try: s.s.close()
        except: pass

c = Conn(HOST, PORT)

# Login (best effort, la centrale accepte GetWifiAp même sans)
login = OrderedDict([('Id', STR(AP_USER)), ('Pwd', PWD(AP_PASSWORD)),
    ('Type', 'TYP,ANDROID|0'), ('Token', STR(str(uuid.uuid4()))),
    ('Action', 'TYP,IN|0'), ('Err', None)])
print("### Login :", c.send('/Root/Pair/Client', login), "\n")

# SetWifiAp
sset = OrderedDict([('Ssid', STR(SSID)), ('Secure', 'TYP,WAP/WAP2|2'),
                    ('Pwd', PWD(WPWD)), ('Err', None)])
print(f"### SetWifiAp  (Ssid='{SSID}', Pwd={len(WPWD)} car.)")
print(c.send('/Root/Host/SetWifiAp', sset), "\n")

# Relecture pour vérifier
g = OrderedDict([('Ssid', None), ('Secure', None), ('Pwd', None), ('Err', None)])
print("### Vérification (GetWifiAp)")
print(c.send('/Root/Host/GetWifiAp', g), "\n")

# Reset pour appliquer (la centrale redémarre et rejoint la box)
rep = input("Envoyer Reset pour redémarrer la centrale et appliquer ? [oui/non] ").strip().lower()
if rep in ("oui", "o", "yes", "y"):
    r = OrderedDict([('Ret', None)])
    print("### Reset :", c.send('/Root/Host/Reset', r))
    print("\nLa centrale redémarre. Attends ~1 min, puis cherche-la sur ta box :")
    print("  python3 ialarm_test.py 192.168.1.200")
else:
    print("Reset non envoyé. La config est écrite mais pas encore appliquée.")
c.close()
