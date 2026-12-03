"""Surveillance du lien centrale : alerte (webhook) quand la centrale se tait ou revient.

Un système d'alarme qui perd sa centrale sans prévenir est le pire scénario :
sans ce garde-fou, une coupure Wi-Fi ou un plantage passe inaperçu tant que
personne n'ouvre la page.
"""
import asyncio
import logging

from .notify import send_push

log = logging.getLogger(__name__)

CHECK_PERIOD_S = 30.0
ALERT_AFTER_FAILED_CHECKS = 2      # ~1 min sans réponse avant d'alerter (anti faux positifs)

MSG_DOWN = 'Centrale IPEOS : PLUS DE RÉPONSE depuis plus d\'une minute'
MSG_UP = 'Centrale IPEOS : lien rétabli, la centrale répond de nouveau'


class LinkWatcher:
    """Machine à états pure (testable sans réseau ni horloge).

    `observe(responding)` est appelé à chaque contrôle et renvoie le message à
    envoyer lors d'un CHANGEMENT d'état confirmé, sinon None.
    """

    def __init__(self, alert_after=ALERT_AFTER_FAILED_CHECKS):
        self.alert_after = alert_after
        self.failed_checks = 0
        self.down = False

    def observe(self, responding: bool):
        if responding:
            self.failed_checks = 0
            if self.down:
                self.down = False
                return MSG_UP
            return None
        self.failed_checks += 1
        if not self.down and self.failed_checks >= self.alert_after:
            self.down = True
            return MSG_DOWN
        return None


def send_alert(url: str, message: str) -> bool:
    """Alerte de lien (titrée et prioritaire avec ntfy). Ne lève jamais."""
    down = message == MSG_DOWN
    return send_push(url, message, title='IPEOS : lien centrale',
                     priority=4 if down else 3, tags='warning' if down else 'white_check_mark')


async def watch_link(panel, alert_url: str, period=CHECK_PERIOD_S):
    """Boucle de surveillance (tâche asyncio lancée par le lifespan de l'app)."""
    watcher = LinkWatcher()
    while True:
        await asyncio.sleep(period)
        message = watcher.observe(panel.link_health()['responding'])
        if message is None:
            continue
        log.warning(message)
        if alert_url:
            await asyncio.to_thread(send_alert, alert_url, message)
