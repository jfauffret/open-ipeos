#!/usr/bin/env python3
# Découverte de commandes du protocole Meian sur la centrale IPEOS.
# But : trouver la commande qui configure le Wi-Fi (SSID/mot de passe), que les
# bibliothèques open-source n'implémentent pas. On interroge la centrale avec
# une liste de commandes "Get..." candidates et on affiche la réponse BRUTE.
# LECTURE SEULE : on n'envoie que des "Get", rien qui modifie la centrale.
#
# À lancer QUAND TU ES CONNECTÉ AU POINT D'ACCÈS IPEOS_WiFi (192.168.1.1).
# Usage : python3 meian_discover.py 192.168.1.1
import os, sys, socket
from collections import OrderedDict
import dicttoxml2
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ipeos.protocol import xor_cipher as xor  # noqa: E402  (clé + XOR partagés avec le serveur)

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
PORT = 18034


def ask(path, fields):
    """Envoie une commande et renvoie la chaîne XML décodée (brute)."""
    # construit <Root><Host><CMD>...</CMD></Host></Root>
    parts = path.strip('/').split('/')   # Root, Host, Cmd
    cmd = parts[-1]
    d = OrderedDict((k, None) for k in fields)
    root = {parts[0]: {parts[1]: {cmd: d}}}
    xml = dicttoxml2.dicttoxml(root, attr_type=False, root=False)
    s = socket.socket(); s.settimeout(4)
    try:
        s.connect((HOST, PORT))
        seq = 1
        msg = b'@ieM%04d%04d0000%s%04d' % (len(xml), seq, xor(xml), seq)
        s.send(msg)
        data = s.recv(4096)
        s.close()
        if not data or len(data) < 20:
            return "(pas de reponse)"
        return xor(data[16:-4]).decode(errors='replace')
    except Exception as e:
        try: s.close()
        except: pass
        return f"(erreur: {e!r})"

# Commandes candidates pour le Wi-Fi + quelques connues pour calibrer.
CANDIDATES = [
    ("/Root/Host/GetNet",   ["Mac","Name","Ip","Gate","Subnet","Dns1","Dns2","Err"]),  # connue -> référence
    ("/Root/Host/GetWifi",  ["Err"]),
    ("/Root/Host/GetWlan",  ["Err"]),
    ("/Root/Host/GetWl",    ["Err"]),
    ("/Root/Host/GetAp",    ["Err"]),
    ("/Root/Host/GetSsid",  ["Err"]),
    ("/Root/Host/GetWifiList", ["Err"]),
    ("/Root/Host/GetWifiInfo", ["Err"]),
    ("/Root/Host/GetWifiStatus", ["Err"]),
    ("/Root/Host/GetSmartConfig", ["Err"]),
    ("/Root/Host/GetNetType", ["Err"]),
    ("/Root/Host/GetWlsList", ["Total","Offset","Ln","Err"]),  # capteurs sans fil (bonus)
    ("/Root/Host/GetSys",   ["Err"]),
    ("/Root/Host/GetPairServ", ["Ip","Port","Uid","Pwd","Err"]),
]

print(f"Interrogation de {HOST}:{PORT}\n")
for path, fields in CANDIDATES:
    resp = ask(path, fields)
    # on raccourcit les réponses très longues
    short = resp if len(resp) < 400 else resp[:400] + " …[coupé]"
    print(f"### {path}")
    print(short)
    print()
print("Terminé. Les commandes qui renvoient autre chose que 'err' ou 'pas de reponse' existent.")
