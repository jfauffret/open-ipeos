#!/usr/bin/env python3
# Envoie uniquement un Reset à la centrale (redémarrage) pour appliquer la config.
# À utiliser connecté au point d'accès IPEOS_WiFi, si besoin.
# Usage : python3 ipeos_reset.py 192.168.1.1
import os, sys, socket
from collections import OrderedDict
import dicttoxml2
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ipeos.protocol import xor_cipher as xor  # noqa: E402  (clé + XOR partagés avec le serveur)
HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
s=socket.socket(); s.settimeout(6); s.connect((HOST,18034))
root={'Root':{'Host':{'Reset':OrderedDict([('Ret',None)])}}}
xml=dicttoxml2.dicttoxml(root,attr_type=False,root=False)
s.send(b'@ieM%04d%04d0000%s%04d'%(len(xml),1,xor(xml),1))
try:
    d=s.recv(8192); print("Reset :", xor(d[16:-4]).decode(errors='replace') if d and len(d)>20 else "(pas de reponse, mais la centrale a probablement redémarré)")
except Exception as e:
    print("Pas de réponse (normal si la centrale redémarre déjà) :", e)
s.close()
print("Attends ~1 min puis : python3 ialarm_test.py 192.168.1.200")
