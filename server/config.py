"""Configuration du serveur IPEOS : un seul point de lecture des variables d'environnement.

Toutes les variables `IPEOS_*` sont lues ici (et nulle part ailleurs), ce qui
documente d'un coup d'œil ce qui est réglable et permet aux tests de construire
une configuration explicite sans toucher à l'environnement.
"""
import os
from dataclasses import dataclass

_SERVER_DIR = os.path.dirname(os.path.abspath(__file__))


def _csv(value) -> tuple:
    """'a, b,,c' -> ('a', 'b', 'c') ; valeurs normalisées en minuscules."""
    return tuple(v.strip().lower() for v in str(value or '').split(',') if v.strip())


@dataclass(frozen=True)
class Settings:
    # Id annoncé par la centrale à l'appairage. OBLIGATOIRE, sans valeur par défaut :
    # le dépôt ne contient pas l'identifiant de l'installation (cf .env.example).
    central_id: str = ''                   # IPEOS_CENTRAL_ID
    panel_port: int = 18034                # IPEOS_PANEL_PORT : port appelé par la centrale
    # Adresses IP autorisées à se connecter au port de la centrale (bail DHCP fixe de la
    # centrale sur la box). Vide = toute adresse, avec un avertissement au démarrage.
    panel_ips: tuple = ()                  # IPEOS_PANEL_IPS (séparées par des virgules)
    # Écoute de l'interface web. Par défaut la machine locale seulement : pour un accès
    # depuis le réseau (téléphone…), IPEOS_WEB_HOST=0.0.0.0 ET au moins un compte
    # (python -m server.accounts add <nom>), sinon le serveur refuse de démarrer.
    web_host: str = '127.0.0.1'            # IPEOS_WEB_HOST
    web_port: int = 8080                   # IPEOS_WEB_PORT
    # Noms d'hôte acceptés dans l'en-tête Host (anti DNS rebinding), EN PLUS de
    # localhost, 127.0.0.1, ::1, l'adresse IP et le nom de cette machine.
    allowed_hosts: tuple = ()              # IPEOS_ALLOWED_HOSTS (séparés par des virgules)
    db_path: str = os.path.join(_SERVER_DIR, 'ipeos.db')   # IPEOS_DB
    # Au-delà de ce numéro, les zones libres (non nommées, sans anomalie) sont masquées :
    # l'installation compte 12 détecteurs, les slots suivants sont inutilisés.
    max_visible_unnamed: int = 12          # IPEOS_MAX_ZONE
    # Diagnostic : démarrer le seq près de 9999 pour tester le rebouclage tout de suite
    # (ex. 9980), puis consulter /api/debug/link.
    seq_start: int = 10                    # IPEOS_SEQ_START
    # Webhook appelé (POST, texte brut) quand la centrale cesse de répondre / revient.
    # Compatible ntfy (https://ntfy.sh/<sujet>), Gotify, etc. Vide = pas d'alerte.
    alert_url: str = ''                    # IPEOS_ALERT_URL
    # Événements de l'alarme notifiés sur ce même webhook (cf server/notify.py) :
    # catégories parmi alarme, armement, technique, reglages, securite ; « toutes »,
    # « aucune ». Vide = alarme, armement, technique, reglages.
    notify_events: str = ''                # IPEOS_NOTIFY_EVENTS
    # SMS gratuits Free Mobile (option « Notifications par SMS » de chaque ligne) :
    # « identifiant:clé » par ligne, séparés par des virgules. Secret : .env seulement.
    sms_free: str = ''                     # IPEOS_SMS_FREE
    # Catégories envoyées en SMS (mêmes noms que IPEOS_NOTIFY_EVENTS). Vide = alarme.
    sms_events: str = ''                   # IPEOS_SMS_EVENTS
    log_level: str = 'INFO'                # IPEOS_LOG_LEVEL

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        defaults = cls()

        def get(name, default):
            return env.get(name, default)

        return cls(
            central_id=get('IPEOS_CENTRAL_ID', defaults.central_id).strip(),
            panel_port=int(get('IPEOS_PANEL_PORT', defaults.panel_port)),
            panel_ips=_csv(get('IPEOS_PANEL_IPS', '')),
            web_host=get('IPEOS_WEB_HOST', defaults.web_host),
            web_port=int(get('IPEOS_WEB_PORT', defaults.web_port)),
            allowed_hosts=_csv(get('IPEOS_ALLOWED_HOSTS', '')),
            db_path=get('IPEOS_DB', defaults.db_path),
            max_visible_unnamed=int(get('IPEOS_MAX_ZONE', defaults.max_visible_unnamed)),
            seq_start=int(get('IPEOS_SEQ_START', defaults.seq_start)),
            alert_url=get('IPEOS_ALERT_URL', defaults.alert_url).strip(),
            notify_events=get('IPEOS_NOTIFY_EVENTS', defaults.notify_events).strip(),
            sms_free=get('IPEOS_SMS_FREE', defaults.sms_free).strip(),
            sms_events=get('IPEOS_SMS_EVENTS', defaults.sms_events).strip(),
            log_level=get('IPEOS_LOG_LEVEL', defaults.log_level).upper(),
        )


settings = Settings.from_env()
