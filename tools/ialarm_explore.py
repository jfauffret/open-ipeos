#!/usr/bin/env python3
# Exploration LECTURE SEULE de la centrale IPEOS (Meian) via pyialarm.
# N'arme/ne désarme rien. Affiche : config réseau (GetNet), liste des zones,
# noms des zones, et journal d'événements.
# Usage : python3 ialarm_explore.py 192.168.1.1
import sys, json
from collections import OrderedDict
from pyialarm import IAlarm

host = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
a = IAlarm(host)

def show(title, obj):
    print(f"\n===== {title} =====")
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))

# --- Config réseau complète ---
try:
    cmd = OrderedDict((k, None) for k in
          ["Mac","Name","Ip","Gate","Subnet","Dns1","Dns2","Err"])
    show("GetNet (config réseau)", a._send_request('/Root/Host/GetNet', cmd))
except Exception as e:
    print("GetNet:", repr(e))

# --- Liste des zones (états) ---
try:
    cmd = OrderedDict([("Total",None),("Offset","S32,0,0|0"),("Ln",None),("Err",None)])
    show("GetByWay (états des zones)", a._send_request_list('/Root/Host/GetByWay', cmd))
except Exception as e:
    print("GetByWay:", repr(e))

# --- Noms / types des zones ---
try:
    cmd = OrderedDict([("Total",None),("Offset","S32,0,0|0"),("Ln",None),("Err",None)])
    show("GetZone (noms/types des zones)", a._send_request_list('/Root/Host/GetZone', cmd))
except Exception as e:
    print("GetZone:", repr(e))

# --- Journal d'événements ---
try:
    cmd = OrderedDict([("Total",None),("Offset","S32,0,0|0"),("Ln",None),("Err",None)])
    show("GetLog (journal)", a._send_request_list('/Root/Host/GetLog', cmd))
except Exception as e:
    print("GetLog:", repr(e))

print("\nTerminé (lecture seule).")
