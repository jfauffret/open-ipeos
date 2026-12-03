"""Synchronisation des noms de zone : appli (base locale) -> centrale.

Le nom saisi dans l'appli est la référence. À l'enregistrement, il est aussi écrit
dans la centrale (SetZone), puis confirmé par la relecture GetZone suivante. L'état
de chaque zone indique où en est cette synchronisation :

  synced   le nom de la centrale est celui de l'appli (tronqué à sa capacité)
  syncing  écriture envoyée, pas encore relue (au plus WRITE_TIMEOUT_S)
  differs  noms différents : centrale déconnectée lors de l'enregistrement, écriture
           non confirmée, ou renommage fait au clavier
  unknown  zone jamais relue dans la centrale
  none     aucun nom dans l'appli : rien à synchroniser
"""
import threading
import time

from ipeos import protocol as P

WRITE_TIMEOUT_S = 120.0          # au-delà, une écriture non relue est considérée perdue

SYNCED, SYNCING, DIFFERS, UNKNOWN, NONE = 'synced', 'syncing', 'differs', 'unknown', 'none'


def _same(a, b) -> bool:
    return (a or '').strip() == (b or '').strip()


class NameSync:
    def __init__(self, panel, clock=time.monotonic):
        self.panel = panel
        self.clock = clock
        self._lock = threading.Lock()
        # num -> (nom envoyé, instant d'envoi, nom de la centrale au moment de l'envoi)
        self._pending = {}

    @staticmethod
    def target(name, panel_zone):
        """Nom tel qu'il sera écrit dans la centrale, ou '' si rien d'écrivible."""
        try:
            return P.fit_zone_name(name, P.zone_name_capacity(panel_zone.get('_raw', '')))
        except ValueError:
            return ''

    def status(self, num, name, panel_zone) -> str:
        target = self.target(name, panel_zone)
        if not target:
            return NONE
        if not panel_zone.get('_raw'):
            return UNKNOWN
        current = panel_zone.get('panel_name')
        if _same(target, current):
            return SYNCED
        with self._lock:
            sent = self._pending.get(num)
        # « En cours » seulement tant que la centrale montre encore le nom d'AVANT
        # l'envoi : tout autre changement (renommage au clavier…) est un écart réel.
        if (sent and sent[0] == target and _same(current, sent[2])
                and self.clock() - sent[1] < WRITE_TIMEOUT_S):
            return SYNCING
        return DIFFERS

    def push(self, num, name, panel_zone) -> dict:
        """Écrit `name` dans la centrale si besoin.

        -> {'status': 'sent'|'unchanged'|'offline', 'name': nom écrit, 'truncated': bool}.
        Lève ValueError si le nom ne peut pas être écrit dans la centrale.
        """
        target = P.fit_zone_name(name, P.zone_name_capacity(panel_zone.get('_raw', '')))
        result = {'name': target, 'truncated': target != ' '.join(name.split())}
        if _same(target, panel_zone.get('panel_name')):
            return {**result, 'status': 'unchanged'}
        if not self.panel.set_zone_config(num, name=target):
            return {**result, 'status': 'offline'}
        with self._lock:
            self._pending[num] = (target, self.clock(), panel_zone.get('panel_name'))
        return {**result, 'status': 'sent'}
