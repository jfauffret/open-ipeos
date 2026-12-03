#!/usr/bin/env python3
# Test LECTURE SEULE de la centrale IPEOS via le protocole Meian (pyialarm).
# La centrale Atlantic'S IPEOS est une Meian rebadgée : elle parle le protocole
# "iAlarm / Meian" sur le port 18034 (XML chiffré par XOR). Ce script lit juste
# le MAC et l'état : il N'ARME NI NE DÉSARME rien.
#
# Prérequis : pip install pyialarm
# Usage : python3 ialarm_test.py 192.168.1.1
import sys
from pyialarm import IAlarm

host = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.1"
print(f"Connexion Meian/iAlarm à {host}:18034 ...")
alarm = IAlarm(host)

labels = {0: "ARMÉ TOTAL", 1: "DÉSARMÉ", 2: "ARMÉ PARTIEL", 3: "ANNULÉ", 4: "ALARME DÉCLENCHÉE"}

try:
    mac = alarm.get_mac()
    print("MAC centrale :", mac)
except Exception as e:
    print("get_mac a échoué :", repr(e))

try:
    status = alarm.get_status()
    print("État :", status, "->", labels.get(status, "inconnu"))
    print("\n>>> Si tu vois un MAC et un état ci-dessus, c'est GAGNÉ :")
    print(">>> on peut piloter la centrale sans le cloud ni l'appli.")
except Exception as e:
    print("get_status a échoué :", repr(e))
    print("\nNote : en mode point d'accès la centrale ne répond peut-être qu'au")
    print("flux de config. Dans ce cas on réessaiera une fois qu'elle sera sur ton LAN.")
