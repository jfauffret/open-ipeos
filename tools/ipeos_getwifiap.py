#!/usr/bin/env python3
# LECTURE SEULE : login (identifiants d'usine) puis GetWifiAp sur la centrale IPEOS.
# Confirme que la commande de config Wi-Fi existe et montre les valeurs/formats.
# À lancer connecté au point d'accès IPEOS_WiFi.
# Usage : python3 ipeos_getwifiap.py 192.168.1.1
import os, sys, socket, uuid
from collections import OrderedDict
import dicttoxml2
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ipeos.protocol import xor_cipher as xor  # noqa: E402  (clé + XOR partagés avec le serveur)

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
PORT = 18034
# Identifiants d'usine du mode point d'accès (publics, documentés par le fabricant),
# surchargeables si ceux de la centrale ont été changés.
AP_USER = os.environ.get('IPEOS_AP_USER', 'admin')
AP_PASSWORD = os.environ.get('IPEOS_AP_PASSWORD', '12345')

def STR(t): t=str(t); return 'STR,%d|%s' % (len(t), t)
def PWD(t): return 'PWD,%d|%s' % (len(t), t)

class Conn:
    def __init__(self, host, port):
        self.s = socket.socket(); self.s.settimeout(6); self.s.connect((host, port)); self.seq = 0
    def send(self, path, cmd):
        parts = path.strip('/').split('/')
        root = {}; e = root
        for i, p in enumerate(parts):
            e[p] = OrderedDict(cmd) if i == len(parts)-1 else {}
            e = e[p]
        xml = dicttoxml2.dicttoxml(root, attr_type=False, root=False)
        self.seq += 1
        msg = b'@ieM%04d%04d0000%s%04d' % (len(xml), self.seq, xor(xml), self.seq)
        self.s.send(msg)
        data = self.s.recv(8192)
        return xor(data[16:-4]).decode(errors='replace') if data and len(data) > 20 else "(pas de reponse)"
    def close(self):
        try: self.s.close()
        except: pass

c = Conn(HOST, PORT)

# 1) Login (comme l'appli en mode point d'accès)
login = OrderedDict()
login['Id'] = STR(AP_USER)
login['Pwd'] = PWD(AP_PASSWORD)
login['Type'] = 'TYP,ANDROID|0'
login['Token'] = STR(str(uuid.uuid4()))
login['Action'] = 'TYP,IN|0'
login['Err'] = None
print("### Login /Root/Pair/Client (%s)" % AP_USER)
print(c.send('/Root/Pair/Client', login))
print()

# 2) GetWifiAp (champs Ssid / Secure / Pwd)
g = OrderedDict([('Ssid', None), ('Secure', None), ('Pwd', None), ('Err', None)])
print("### GetWifiAp")
print(c.send('/Root/Host/GetWifiAp', g))
c.close()
print("\nTerminé (lecture seule).")
