#!/usr/bin/env python3
# Serveur local pour la centrale IPEOS (émule le "serveur appli" du cloud mort).
# La centrale a été configurée pour appeler ce PC (IP serveur Appli = .159, port 18034).
# Ce script : accepte la connexion, lit l'enregistrement de la centrale, renvoie un ack,
# puis lui demande son état (GetAlarmStatus). LECTURE SEULE : aucune commande d'armement.
# Il journalise tout en clair pour qu'on comprenne le dialogue.
#
# Usage : sudo python3 server_ipeos.py        (port 18034)
import os, re, socket, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ipeos.protocol import xor_cipher as xor  # noqa: E402  (clé + XOR partagés avec le serveur)

PORT = 18034

def frame(magic, payload_xml, seq=0):
    """Construit une trame : magic(4) + len(4) + seq/zéros(8) + payload chiffré."""
    xml = payload_xml.encode()
    body = xor(xml)
    if magic == b'@ieM':
        head = b'@ieM%04d%04d0000' % (len(xml), seq)   # 16 o
        return head + body + (b'%04d' % seq)            # + trailer 4 o
    else:  # @naP style
        head = magic + (b'%04d' % len(xml)) + b'00000000'
        return head + body

def read_frame(sock):
    """Lit une trame et renvoie (magic, xml_decode_str, raw)."""
    head = recvn(sock, 16)
    if not head or len(head) < 16:
        return None
    magic = head[:4]
    try:
        length = int(head[4:8])
    except ValueError:
        return (magic, "(entete illisible)", head)
    payload = recvn(sock, length)
    xml = xor(payload).decode('utf-8', 'replace')
    # @ieM a un trailer de 4 octets ; on tente de le consommer sans bloquer
    sock.settimeout(0.3)
    try:
        sock.recv(4)
    except Exception:
        pass
    sock.settimeout(8)
    return (magic, xml, head + payload)

def recvn(sock, n):
    buf = b''
    while len(buf) < n:
        try:
            d = sock.recv(n - len(buf))
        except Exception:
            break
        if not d:
            break
        buf += d
    return buf

def handle(conn, addr):
    print(f"\n==== Connexion de {addr} ====")
    conn.settimeout(8)
    try:
        # 1) lire l'enregistrement de la centrale
        f = read_frame(conn)
        if not f:
            print("  (rien reçu)"); conn.close(); return
        magic, xml, _ = f
        print(f"  <- {magic.decode(errors='replace')} : {xml}")

        # 2) répondre un ack (même type, Device avec Err|00) en reprenant l'Id annoncé
        m = re.search(r'<Id>(.*?)</Id>', xml)
        announced = m.group(1) if m else 'STR,0|'
        ack_xml = "<Root><Pair><Device><Id>%s</Id><Err>ERR|00</Err></Device></Pair></Root>" % announced
        conn.sendall(frame(b'@naP', ack_xml))
        print("  -> ack @naP envoyé")

        # 3) demander l'état (lecture seule) via @ieM
        time.sleep(0.5)
        get = "<Root><Host><GetAlarmStatus><DevStatus></DevStatus><Err></Err></GetAlarmStatus></Host></Root>"
        conn.sendall(frame(b'@ieM', get, seq=1))
        print("  -> GetAlarmStatus envoyé")

        # 4) lire ce que la centrale répond, en boucle, pour apprendre
        for _ in range(10):
            g = read_frame(conn)
            if not g:
                break
            m2, x2, _ = g
            print(f"  <- {m2.decode(errors='replace')} : {x2}")
    except Exception as e:
        print("  erreur:", repr(e))
    finally:
        conn.close()

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(('0.0.0.0', PORT))
srv.listen(5)
print(f"Serveur IPEOS en écoute sur 0.0.0.0:{PORT}. Ctrl-C pour arrêter.")
try:
    while True:
        c, a = srv.accept()
        threading.Thread(target=handle, args=(c, a), daemon=True).start()
except KeyboardInterrupt:
    print("\nArrêt.")
    srv.close()
