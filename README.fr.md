# open-ipeos

🇬🇧 [English](README.md) · 🇫🇷 **Français**

Serveur et interface web maison pour piloter une centrale d'alarme **Atlantic'S IPEOS**
(fabricant LM2 Group liquidé en 2025, cloud et application d'origine hors service).

Ce projet redonne le **contrôle local complet** de la centrale, sans l'application ni le
cloud disparus, par rétro-ingénierie du protocole (OEM **Meian**, protocole « iAlarm »
sur TCP port 18034, XML chiffré par XOR).

| Alarme en cours | Zones | Historique | Réglages (thème sombre) |
|---|---|---|---|
| ![Accueil pendant une alarme](docs/screenshots/alarm-clair.png) | ![Zones](docs/screenshots/zones-clair.png) | ![Historique](docs/screenshots/history-clair.png) | ![Réglages, thème sombre](docs/screenshots/settings-sombre.png) |

<sub>Captures prises avec la centrale simulée (`tools/fake_panel.py`), zones fictives.</sub>

> ⚠️ **Projet indépendant, non affilié** à Atlantic'S, LM2 Group ou Meian. Les noms de
> marque ne servent qu'à indiquer la compatibilité. Une alarme protège des biens et des
> personnes : ce logiciel est fourni **sans aucune garantie** (cf. [LICENSE](LICENSE)),
> utilisez-le à vos risques. N'exposez jamais les ports 18034 et 8080 sur Internet :
> accès distant par VPN uniquement.
>
> Testé avec une seule centrale Atlantic'S IPEOS. D'autres centrales Meian / iAlarm qui
> permettent de régler l'IP du « serveur appli » pourraient fonctionner : retours bienvenus.
>
> Travaux antérieurs sur le protocole, merci à eux : [pyialarm](https://github.com/RyuzakiKK/pyialarm)
> (Apache 2.0), node-ialarm et meian-client.

> 🔐 **Interface protégée par des comptes personnels** (un par membre de la famille), dès
> qu'un compte existe. Sans compte, elle n'est accessible que depuis la machine elle-même.
> Voir [Comptes et connexion](#comptes-et-connexion).

## Fonctionnalités

- **Comptes personnels** : page de connexion, session de 30 jours par appareil,
  déconnexion ; l'historique indique **qui** a armé, désarmé, coupé la sirène ou modifié
  un réglage.
- **Lien permanent avec la centrale** : la centrale appelle le serveur, qui l'appaire
  (uniquement si elle annonce l'Id attendu), garde le lien (keepalive toutes les 8 s) et
  relit l'état en continu.
- **État et armement** : armé total / partiel / désarmé, depuis la page ou l'API.
- **Zones** (jusqu'à 40) : état de chaque détecteur (en service, alarme, défaut, pile
  faible, perte radio, bypass), son de sirène, type de zone de la centrale.
- **Noms de zone synchronisés** : le nom saisi dans l'appli est aussi écrit dans la
  centrale (visible au clavier). Chaque carte indique s'il est synchronisé, en cours
  d'écriture ou différent (cf. [Noms et types de zone](#noms-et-types-de-zone)).
- **Types de zone** (Temporisation, Périmétrique, Intérieure) réglables par l'API : de quoi
  séparer les contacts d'ouverture des volumétriques pour l'armement partiel de nuit.
- **Historique** des événements (armements, intrusions, réglages, incidents de sécurité),
  conservé en base SQLite. Chaque événement lié à une zone affiche son numéro **et son nom**
  (« Z3 Salon »).
- **Réglages** : délais d'entrée et de sortie, durée de sirène, coupure / rétablissement de
  la sirène. Toute écriture relit d'abord la config de la centrale et ne change que le champ
  demandé.
- **Température** de la centrale, lue à la demande.
- **Alerte** (webhook : ntfy, Gotify…) quand la centrale ne répond plus, puis quand elle revient.
- **Notifications** sur le téléphone (même webhook) : alarme avec sirène déclenchée (priorité
  urgente, zone nommée), armement / désarmement (depuis l'appli par qui, sinon « au clavier ou
  par télécommande »), pile faible / perte radio d'un détecteur, changement de durée de sirène.
  En plus, **SMS gratuits Free Mobile** (alarmes seulement par défaut) vers chaque ligne
  de la famille. Bouton de test dans Réglages.
- **Diagnostic** du lien en clair : `/api/debug/link`.
- **Sécurité** : audit OWASP Top 10 fait et corrigé.
- **Service permanent** dans une VM Ubuntu sur la Freebox (systemd, cf.
  [exemple 6](#6-service-permanent-sur-la-vm-systemd)).
- **Accès depuis le téléphone hors de la maison** par le VPN WireGuard de la Freebox (un
  utilisateur WireGuard par téléphone), testé en 4G.

### Non supporté pour l'instant

Le serveur ne sait pas encore faire ce qui suit ; ces réglages se font au clavier de la
centrale :

- Rendre écrivibles les types **Inactif, Urgence et 24h** (jeton à relever, cf.
  [Noms et types de zone](#noms-et-types-de-zone)).
- Ajout / suppression de détecteurs (`GetSensor` liste déjà leurs codes radio).
- Réglages GSM.
- **Associer les télécommandes** à des personnes (savoir qui arme ou désarme avec sa
  télécommande) : `GetRemote` liste bien les codes radio des télécommandes, mais la
  centrale ne transmet pas laquelle a servi. Seules les actions faites depuis l'appli sont
  attribuées (nom du compte).

Choix d'installation, sans intention de le faire :

- **HTTPS** (reverse proxy devant le serveur) : l'accès hors de la maison passe par le VPN
  WireGuard de la Freebox, qui chiffre déjà le trafic. Le port 8080 n'est pas ouvert sur
  Internet.

## Prérequis

- **Python 3.12** (version testée) et `git`.
- Une machine **toujours allumée** sur le même réseau que la centrale, avec une **IP LAN
  fixe** (cible : la VM Freebox, cf. [docs/architecture.md](docs/architecture.md)).
- La centrale configurée pour appeler cette machine : menu admin **SMS-Tél-APP** →
  « IP serveur Appli » = IP de la machine, port **18034**.
- L'**Id de la centrale** (`IPEOS_CENTRAL_ID`, obligatoire). Le serveur refuse toute
  centrale qui annonce un autre Id. Pour le retrouver : lancer le serveur avec une valeur
  quelconque ; le log « appairage refusé : Id annoncé '…' » (et `/api/debug/link`, champ
  `last_refused_id`) affiche l'Id réel. Dans les exemples ci-dessous, remplacer `VOTRE_ID`.
- De préférence, une **adresse IP fixe pour la centrale** (bail DHCP fixe sur la box),
  à indiquer dans `IPEOS_PANEL_IPS`.

## Installation

```bash
git clone https://github.com/jfauffret/open-ipeos.git
cd open-ipeos
python3 -m venv .venv                      # obligatoire sous Ubuntu 24.04 / Debian 12
.venv/bin/pip install -r requirements.txt
```

Trois fichiers de dépendances, aux versions épinglées :

| Fichier | Contenu | Pour qui |
|---|---|---|
| `requirements.txt` | FastAPI, Uvicorn | le serveur |
| `requirements-dev.txt` | serveur + pytest, httpx, quickjs, ruff | développement, tests et CI |
| `requirements-tools.txt` | pyialarm, dicttoxml2 | anciens scripts de `tools/` |

## Exemples de lancement

Toutes les commandes se lancent depuis la racine du dépôt. Les variables sont décrites dans
[Configuration](#configuration).

### 0. Essayer sans centrale

`tools/fake_panel.py` simule une centrale avec des zones fictives (cf.
[CONTRIBUTING.md](CONTRIBUTING.md)) :

```bash
IPEOS_CENTRAL_ID=DEMO000001 IPEOS_DB=/tmp/demo.db .venv/bin/python -m server.app   # terminal 1
.venv/bin/python tools/fake_panel.py                                              # terminal 2
```

### 1. Premier lancement (sur la machine elle-même)

```bash
IPEOS_CENTRAL_ID=VOTRE_ID .venv/bin/python -m server.app
```

Ouvrir **http://localhost:8080**. Par défaut, le serveur n'écoute que sur la machine
elle-même (`127.0.0.1`) : tant qu'aucun compte n'existe, la page s'ouvre sans connexion.
Il n'y a rien à faire côté serveur pour la liaison avec la centrale : c'est elle qui
appelle. Une fois appairée, la page affiche « Connectée ».

Libellés de zones (facultatif) : copier le modèle et l'adapter. Le fichier local n'est
pas commité, il est ajouté à la base au démarrage pour les zones qui n'y sont pas encore.

```bash
cp server/zones_seed.example.json server/zones_seed.json
```

### 1 bis. Accès depuis les téléphones de la famille

Créer un compte par personne (le mot de passe est demandé deux fois, 10 caractères
minimum), puis écouter sur le réseau :

```bash
.venv/bin/python -m server.accounts add Sam
.venv/bin/python -m server.accounts add Alex
IPEOS_CENTRAL_ID=VOTRE_ID IPEOS_WEB_HOST=0.0.0.0 .venv/bin/python -m server.app
```

Ouvrir `http://<ip-de-la-machine>:8080` sur le téléphone : la page de connexion s'affiche,
et la session reste ouverte 30 jours. Sans aucun compte, le serveur **refuse de démarrer**
avec `IPEOS_WEB_HOST=0.0.0.0`.

### 2. Avec un fichier `.env`

Pour ne pas retaper les variables, les mettre dans un fichier `.env` à la racine (il est
ignoré par git). Le modèle commenté `.env.example` liste toutes les variables :

```bash
cp .env.example .env        # puis le remplir, par exemple :
```

```bash
# .env
IPEOS_CENTRAL_ID=VOTRE_ID
IPEOS_PANEL_IPS=192.168.1.50
IPEOS_WEB_HOST=0.0.0.0
IPEOS_ALERT_URL=https://ntfy.sh/ipeos-maison-7f3k9q
IPEOS_LOG_LEVEL=INFO
```

Le serveur ne lit pas ce fichier lui-même. Le charger dans le shell avant de lancer :

```bash
set -a; . ./.env; set +a
.venv/bin/python -m server.app
```

Sous VS Code, la configuration de débogage `F5` le charge automatiquement.

### 3. Avec alertes et notifications sur le téléphone (ntfy)

1. Installer l'application **ntfy** sur le téléphone et s'abonner à un sujet difficile à
   deviner (un sujet ntfy.sh est public : qui connaît son nom lit les messages).
2. Lancer le serveur avec ce sujet :

```bash
IPEOS_CENTRAL_ID=VOTRE_ID \
IPEOS_ALERT_URL=https://ntfy.sh/ipeos-maison-7f3k9q \
.venv/bin/python -m server.app
```

Le serveur envoie « PLUS DE RÉPONSE » quand la centrale ne répond plus depuis plus d'une
minute, puis « lien rétabli » à son retour. Sans `IPEOS_ALERT_URL`, la perte du lien est
seulement écrite dans les logs.

Le même sujet reçoit les **événements de l'alarme** : « ALARME : sirène déclenchée » (priorité
urgente : dans l'appli ntfy, autoriser les notifications urgentes à passer le « Ne pas
déranger »), armement / désarmement, défauts des détecteurs, réglage de la sirène. Choix des
catégories : `IPEOS_NOTIFY_EVENTS` (tableau des variables). Rappel : la centrale ne pousse
aucun événement, ils sont déduits de l'état relu toutes les quelques secondes ; une alarme est
donc notifiée avec quelques secondes de retard.

Pour tester : bouton **🔔 Envoyer une notification de test** dans Réglages, ou sans le serveur :

```bash
curl -d "Test d'alerte IPEOS" https://ntfy.sh/ipeos-maison-7f3k9q
```

### 3 bis. SMS gratuits Free Mobile (famille)

Pour chaque ligne Free Mobile qui doit être prévenue :

1. Espace abonné Free Mobile > **Mes options** > activer **Notifications par SMS**.
2. Noter l'**identifiant** de la ligne et la **clé** affichée.

Puis, dans le `.env` de la VM (jamais dans le dépôt) :

```bash
IPEOS_SMS_FREE=12345678:cleLigne1,87654321:cleLigne2
IPEOS_SMS_EVENTS=alarme          # défaut ; ex. alarme,armement pour plus
```

Chaque ligne ne reçoit que **ses propres** SMS (limite du service Free) : une clé par
personne. Un SMS d'alarme ressemble à « ALARME : sirène déclenchée / Intrusion : Z08 Salon /
Sirène pendant 180 s. ». Le bouton de test des Réglages envoie aussi un SMS à chaque ligne.
En cas d'erreur, le journal du serveur indique la cause (403 = option non activée ou clé
fausse, 402 = trop de SMS en peu de temps).

### 4. Diagnostiquer un problème de lien

Logs détaillés :

```bash
IPEOS_CENTRAL_ID=VOTRE_ID IPEOS_LOG_LEVEL=DEBUG .venv/bin/python -m server.app
```

Dans un autre terminal, le verdict du lien et les dernières trames échangées. Dès qu'un
compte existe, toute l'API exige une session (sinon : `{"error":"connexion requise"}`) :
l'ouvrir une fois comme au [§ 5](#5-piloter-depuis-la-ligne-de-commande), puis passer le
cookie avec `-b` :

```bash
curl -s -b ~/.ipeos-cookie http://localhost:8080/api/debug/link | python3 -m json.tool --no-ensure-ascii
curl -s -b ~/.ipeos-cookie "http://localhost:8080/api/debug/frames?contains=Pair&limit=5" | python3 -m json.tool --no-ensure-ascii
```

Sans compte (premier lancement en local), `-b` est inutile mais sans effet gênant.

Ce que veut dire `verdict` :

| Verdict | Signification | Que faire |
|---|---|---|
| `OK : la centrale répond …` | Tout fonctionne | Rien |
| `DÉCONNECTÉ : la centrale n'est pas reliée au serveur` | Aucune connexion de la centrale | Vérifier « IP serveur Appli », le port 18034, le pare-feu de la machine |
| `DÉCONNECTÉ : appairage refusé, Id annoncé '…'` | Une centrale s'est connectée avec un autre Id | Corriger `IPEOS_CENTRAL_ID` avec l'Id affiché, si c'est bien votre centrale |
| `PROBLÈME : aucune réponse de la centrale depuis plus de 30s` | Connectée mais muette | Redémarrer le serveur ; si ça persiste, redémarrer la centrale |

### 5. Piloter depuis la ligne de commande

Dès qu'un compte existe, ouvrir d'abord une session ; `curl` garde le cookie dans
`~/.ipeos-cookie` (`-c` pour l'enregistrer, `-b` pour le renvoyer). La session dure
30 jours ; la commande de connexion est à relancer ensuite :

```bash
curl -s -c ~/.ipeos-cookie http://localhost:8080/api/login -H 'Content-Type: application/json' \
     -d '{"name": "Sam", "password": "…"}'
curl -s -b ~/.ipeos-cookie http://localhost:8080/api/me
```

```bash
# État complet (armement, zones, historique, réglages)
curl -s -b ~/.ipeos-cookie http://localhost:8080/api/state | python3 -m json.tool --no-ensure-ascii

# Couper la sirène, puis la rétablir à 180 s
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/siren -H 'Content-Type: application/json' -d '{"seconds": 0}'
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/siren -H 'Content-Type: application/json' -d '{"seconds": 180}'

# Armer en partiel, puis désarmer
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/alarm -H 'Content-Type: application/json' -d '{"action": "STAY"}'
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/alarm -H 'Content-Type: application/json' -d '{"action": "DISARM"}'

# Délai d'entrée à 30 s (les autres réglages restent inchangés)
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/settings -H 'Content-Type: application/json' -d '{"in_delay": 30}'

# Renommer la zone 4 (appli + centrale), puis passer la zone 12 en Périmétrique
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/zones/4 -H 'Content-Type: application/json' -d '{"name": "Salle à manger"}'
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/zones/12/type -H 'Content-Type: application/json' -d '{"type": "perimetrique"}'
```

Les écritures répondent **503** quand la centrale n'est pas connectée : rien n'est mis en
attente pour être envoyé plus tard (seul le nom local est enregistré, cf. plus bas).

### 6. Service permanent sur la VM (systemd)

> ⚠️ Lire d'abord [Avant la production](#avant-la-production) : un service permanent rend
> l'interface accessible à tout le réseau, en continu.

Exemple avec un utilisateur de service `ipeos` (sans mot de passe ni shell) dont le
dossier personnel est `/opt/open-ipeos` ; `git clone` y crée le sous-dossier
`open-ipeos`, qui contient le dépôt et son venv :

```bash
sudo useradd --system --create-home --home-dir /opt/open-ipeos --shell /usr/sbin/nologin ipeos
sudo -u ipeos sh -c 'cd /opt/open-ipeos && git clone https://github.com/jfauffret/open-ipeos.git \
     && cd open-ipeos && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt'
```

```ini
# /etc/systemd/system/open-ipeos.service
[Unit]
Description=Serveur IPEOS (centrale d'alarme)
After=network-online.target
Wants=network-online.target

[Service]
User=ipeos
WorkingDirectory=/opt/open-ipeos/open-ipeos
EnvironmentFile=/etc/open-ipeos.env
ExecStart=/opt/open-ipeos/open-ipeos/.venv/bin/python -m server.app
Restart=always
RestartSec=5
StateDirectory=open-ipeos
UMask=0077

[Install]
WantedBy=multi-user.target
```

```bash
# /etc/open-ipeos.env  (mêmes variables que .env, sans « export »)
IPEOS_CENTRAL_ID=VOTRE_ID
IPEOS_PANEL_IPS=192.168.1.50
IPEOS_WEB_HOST=0.0.0.0
IPEOS_DB=/var/lib/open-ipeos/ipeos.db
# alias de la VM dans /etc/hosts du PC (sinon 400) ; pas de commentaire en fin de ligne,
# systemd l'inclurait dans la valeur
IPEOS_ALLOWED_HOSTS=ipeos-vm
IPEOS_ALERT_URL=https://ntfy.sh/ipeos-maison-7f3k9q
```

`sudo chmod 600 /etc/open-ipeos.env` : il contient l'Id de la centrale.

Créer les comptes **dans la même base que le service**, avant son premier démarrage (sans
compte, il refuse de démarrer avec `IPEOS_WEB_HOST=0.0.0.0`) :

```bash
sudo install -d -o ipeos -g ipeos /var/lib/open-ipeos
sudo -u ipeos sh -c 'cd /opt/open-ipeos/open-ipeos && IPEOS_DB=/var/lib/open-ipeos/ipeos.db \
     .venv/bin/python -m server.accounts add Sam'
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now open-ipeos
journalctl -u open-ipeos -f          # suivre les logs
```

Après une modification du fichier `.service` : `sudo systemctl daemon-reload` puis
`sudo systemctl restart open-ipeos`. Enfin, régler « IP serveur Appli » de la centrale
sur l'IP de la VM, port 18034 : `journalctl` doit montrer l'appairage.

`StateDirectory` crée `/var/lib/open-ipeos` pour la base, hors du dépôt : un `git pull`
ne la touche pas. Les ports 18034 et 8080 sont au-dessus de 1024 : pas besoin de root.

### 7. Lancer les tests et le contrôle statique

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check ipeos server tests tools     # code mort, noms indéfinis
.venv/bin/python -m pytest -q tests
```

Les tests n'ouvrent aucune socket vers la centrale et utilisent une base temporaire : on
peut les lancer pendant que le serveur tourne. Ils couvrent le protocole, le connecteur,
la base, les comptes et la connexion, l'API et le JavaScript des pages (syntaxe et
affichage, via le moteur `quickjs`, sans navigateur). La CI GitHub
(`.github/workflows/tests.yml`) lance les mêmes contrôles à chaque pull request et à
chaque push sur `main`.

## Comptes et connexion

Un compte par personne, **tous avec les mêmes droits**. Les comptes se gèrent sur le
serveur, en ligne de commande (avec le même environnement que le serveur, pour viser la
même base `IPEOS_DB`) :

| Commande | Effet |
|---|---|
| `python -m server.accounts add Alex` | crée le compte (mot de passe demandé deux fois, 10 caractères minimum) |
| `python -m server.accounts passwd Alex` | change le mot de passe et **ferme toutes ses sessions** |
| `python -m server.accounts logout Alex` | ferme ses sessions (téléphone perdu…) sans changer le mot de passe |
| `python -m server.accounts remove Alex` | supprime le compte et ses sessions |
| `python -m server.accounts list` | liste les comptes, leurs sessions ouvertes et leur dernière activité |

Fonctionnement :

- **Quand la connexion est-elle demandée ?** Dès qu'un compte existe, sur toutes les pages
  et toute l'API. Sans compte, l'interface reste ouverte **uniquement** si le serveur
  n'écoute que sur la machine (`127.0.0.1`, par défaut) ; avec `IPEOS_WEB_HOST=0.0.0.0` et
  aucun compte, il refuse de démarrer.
- **Session** : cookie valable 30 jours, prolongé à l'usage, inaccessible au JavaScript
  (`HttpOnly`), jamais envoyé depuis un autre site (`SameSite=Strict`), et marqué
  `Secure` dès que la page est servie en HTTPS. Le bouton « Se déconnecter » est dans
  Réglages → Infos.
- **Mots de passe** : seule leur empreinte scrypt est stockée ; le jeton de session n'est
  stocké que sous forme d'empreinte SHA-256.
- **Essais en série** : 10 échecs en 5 minutes depuis une même adresse bloquent celle-ci
  5 minutes. Un nom inconnu et un mauvais mot de passe donnent la même réponse.
- **Requêtes d'un autre site** : toute écriture dont l'origine n'est pas cette page est
  refusée (403), même sans compte.
- **Nom d'hôte** : seuls `localhost`, l'adresse IP et le nom de la machine (plus
  `IPEOS_ALLOWED_HOSTS`) sont acceptés dans l'en-tête `Host` ; tout autre nom reçoit 400.
  Un site malveillant ne peut donc pas viser le serveur en faisant pointer son propre nom
  vers cette machine (« DNS rebinding »).
- **En-têtes de sécurité** sur toutes les réponses : la page ne peut pas être affichée
  dans une iframe (anti-clickjacking), `nosniff`, aucun `Referer` envoyé.
- **Base de données** lisible par son seul propriétaire (`600`) : elle contient les
  empreintes des mots de passe et l'historique.
- **Durée de vie** : une session dure 30 jours sans usage, et 90 jours au plus même
  utilisée chaque jour.
- **Historique** : chaque commande est tracée avec le nom du compte, par exemple
  « Désarmement demandé (Alex) » ou « Sirène coupée (Sam) ». Les incidents de sécurité
  (connexion refusée sur le port de la centrale, appairage refusé…) y figurent aussi.

## Noms et types de zone

### Noms : l'appli est la référence

Enregistrer un nom dans la page (ou `POST /api/zones/{n}`) l'enregistre dans la base locale
**et** l'écrit dans la centrale s'il diffère du sien. Sous chaque nom, la carte indique :

| Affichage | Signification |
|---|---|
| ✓ centrale | la centrale porte ce nom |
| ⏳ écriture dans la centrale… | écriture envoyée, en attente de relecture (jusqu'à une minute) |
| ⚠ centrale : « … » + **Envoyer vers la centrale** | la centrale porte un autre nom (par exemple renommé au clavier) |
| ⚠ centrale déconnectée : à synchroniser | nom enregistré dans l'appli, à envoyer quand la centrale sera reconnectée |

Contraintes de la centrale :
- **16 octets** au plus (un caractère accentué en compte 2) : au-delà, la centrale reçoit
  le nom raccourci, et la page l'affiche (« 16 caractères max : « … » »).
- Caractères **`< > & |`** refusés (ils casseraient la trame).

### Types de zone

Types proposés par le clavier de la centrale, dans l'ordre de leur numéro :

| N° | Type | Écrivible par l'API | Usage |
|---|---|---|---|
| 0 | Inactif | non | — |
| 1 | Temporisation | `temporisation` | détecteur sur le trajet d'entrée : laisse le délai d'entrée pour désarmer |
| 2 | Périmétrique | `perimetrique` | contacts d'ouverture (portes, fenêtres) |
| 3 | Intérieure | `interieure` | volumétriques des pièces de vie |
| 4 | Urgence | non | — |
| 5 | 24h | non | — |

Seuls les jetons relevés sur la vraie centrale sont écrivibles (`TYP,DE|1`, `TYP,SI|2`,
`TYP,IN|3`). Pour en ajouter un : régler ce type sur une zone **au clavier**, relire le jeton
avec `curl -s -b ~/.ipeos-cookie http://localhost:8080/api/debug/zone/<n>`, puis l'ajouter à
`ZONE_TYPE_TOKENS` dans `ipeos/protocol.py`.

### Armement partiel de nuit

**Validé sur une vraie centrale** : en armement **partiel**, les zones **Intérieure** sont
ignorées et les zones **Périmétrique** restent actives. Les volumétriques en Intérieure
laissent donc circuler, et l'ouverture d'une porte ou d'une fenêtre déclenche l'alarme.

Essai à refaire après tout changement de type de zone : couper la sirène (🔇) → armer en partiel → passer devant un volumétrique
(rien ne doit se passer) → passer devant la zone en Temporisation → ouvrir une fenêtre
(l'alarme doit se déclencher) → désarmer → rétablir la sirène (🔊). L'historique de la page
garde la trace de chaque déclenchement.

> ⚠️ `<Pos>` de `SetZone` est compté **à partir de 0** (zone 1 → `Pos` 0). Avant le
> correctif de SetZone, chaque écriture « zone N » modifiait la zone N+1 : en cas de doute
> sur une ancienne installation, vérifier types et sons au clavier.

## Configuration

Toutes les variables sont lues dans `server/config.py`.

| Variable | Défaut | Rôle |
|---|---|---|
| `IPEOS_CENTRAL_ID` | *(obligatoire)* | Id de la centrale. **Seule une centrale annonçant cet Id peut s'appairer.** Sans lui, le serveur refuse de démarrer |
| `IPEOS_PANEL_PORT` | `18034` | Port appelé par la centrale |
| `IPEOS_PANEL_IPS` | *(vide)* | Adresses IP autorisées sur le port de la centrale, séparées par des virgules. **Conseillé** : sans elle, tout appareil du réseau peut s'y connecter (avertissement au démarrage) |
| `IPEOS_WEB_HOST` | `127.0.0.1` | Interface d'écoute de la page web : `127.0.0.1` = cette machine seulement, `0.0.0.0` = tout le réseau (exige au moins un compte, cf. [Comptes et connexion](#comptes-et-connexion)) |
| `IPEOS_WEB_PORT` | `8080` | Port de la page web |
| `IPEOS_ALLOWED_HOSTS` | *(vide)* | Noms d'hôte acceptés **en plus** de localhost, de l'IP et du nom de la machine (ex. nom d'un reverse proxy HTTPS) |
| `IPEOS_DB` | `server/ipeos.db` | Base SQLite (noms des zones + historique) |
| `IPEOS_ALERT_URL` | *(vide)* | Webhook appelé quand la centrale ne répond plus / revient, et pour les notifications d'événements |
| `IPEOS_NOTIFY_EVENTS` | `alarme,armement,technique,reglages` | Événements notifiés, parmi `alarme`, `armement`, `technique` (pile faible, perte radio, secteur), `reglages` (durée de sirène), `securite` (connexions refusées) ; ou `toutes`, `aucune` |
| `IPEOS_SMS_FREE` | *(vide)* | SMS Free Mobile : `identifiant:clé` par ligne, séparés par des virgules (secret, `.env` seulement) |
| `IPEOS_SMS_EVENTS` | `alarme` | Événements envoyés en SMS (mêmes catégories que `IPEOS_NOTIFY_EVENTS`) |
| `IPEOS_LOG_LEVEL` | `INFO` | Niveau des logs (`DEBUG`, `INFO`, `WARNING`…) |
| `IPEOS_MAX_ZONE` | `12` | Les zones libres au-delà de ce numéro sont masquées |
| `IPEOS_SEQ_START` | `10` | Diagnostic uniquement : n° de séquence de départ (ex. `9980` pour vérifier en une minute, dans `/api/debug/link`, que la centrale accepte le passage de 9999 à 1) |

Une seule instance peut écouter sur le port de la centrale, et la centrale n'appelle qu'une
adresse : pour un second serveur de test, changer `IPEOS_PANEL_PORT`, `IPEOS_WEB_PORT` et
`IPEOS_DB`. Il ne recevra pas la vraie centrale, mais permet de tester la page et l'API.

## API

| Méthode et route | Rôle |
|---|---|
| `GET /api/state` | État complet : connexion, armement, zones visibles (dont `name_sync`), historique, réglages, température |
| `POST /api/alarm` | `{"action": "ARM" \| "STAY" \| "DISARM" \| "CLEAR"}` |
| `POST /api/siren` | `{"seconds": 0}` coupe la sirène, `{"seconds": N}` la règle (0 à 3600) |
| `POST /api/settings` | `in_delay`, `out_delay` (0 à 600 s), `alarm_time` (0 à 3600 s) ; seuls les champs fournis changent |
| `POST /api/temperature/read` | Déclenche une lecture ; la valeur apparaît ensuite dans `/api/state` |
| `POST /api/zones/{num}` | Nom et nature du détecteur d'une zone (1 à 40) : `{"name": "Salon", "kind": "volumetrique"}`. Le nom est aussi écrit dans la centrale (réponse : `panel.status` = `sent` \| `unchanged` \| `offline`) |
| `POST /api/zones/{num}/panel_name` | Écrit un nom dans la centrale ; sans `name`, celui de l'appli (bouton « Envoyer vers la centrale ») |
| `POST /api/zones/{num}/type` | Type de zone : `{"type": "interieure" \| "perimetrique" \| "temporisation"}` |
| `POST /api/zones/{num}/siren` | Son de sirène d'une zone : `{"mode": "continu" \| "intermittent" \| "muet"}` |
| `GET /api/events?limit=100` | Historique (500 au plus) ; `zone_name` = nom actuel de la zone concernée |
| `GET /api/debug/link` | Verdict du lien, en clair |
| `GET /api/debug/frames?contains=…` | Dernières trames brutes échangées |
| `GET /api/debug/zone/{num}` | Bloc brut d'une zone lu sur la centrale |
| `GET /login` | Page de connexion (seule page accessible sans session) |
| `POST /api/login` | `{"name", "password"}` → cookie de session (401 si refusé, 429 après trop d'échecs) |
| `POST /api/logout` | Ferme la session de cet appareil |
| `GET /api/me` | Compte connecté (`name`) et connexion obligatoire ou non (`auth_required`) |

Dès qu'un compte existe, toute autre route répond **401** sans session (les pages
redirigent vers `/login`). Une écriture venant d'un autre site répond **403**.

`kind` accepte `volumetrique`, `ouverture`, `autre` ou une chaîne vide. Les écritures
répondent **400** pour une valeur invalide et **503** si la centrale n'est pas connectée ou
si la zone n'a pas encore été relue (quelques secondes après une reconnexion). Toute
écriture de zone (`SetZone`) relit d'abord la zone et ne change que le champ demandé.

## Avant la production

L'authentification est en place (cf. [Comptes et connexion](#comptes-et-connexion)).
Avant de mettre le serveur en service :

- **Créer un compte par personne** et choisir des mots de passe longs (10 caractères au
  minimum, une phrase de passe est l'idéal).
- **Ne pas rediriger le port 8080 depuis la box.** En HTTP simple, les mots de passe et le
  cookie de session circulent en clair sur le réseau. Pour un accès depuis l'extérieur,
  passer par un reverse proxy **HTTPS** (Caddy, nginx…) devant le serveur, ou par un VPN
  (WireGuard, intégré à la Freebox) : c'est le choix retenu.
- **Derrière un reverse proxy**, l'adresse vue par le serveur est celle du proxy : le
  blocage après trop d'échecs s'applique alors à tous les accès passant par lui.
- Garder `IPEOS_WEB_HOST=127.0.0.1` si seule la machine du serveur doit accéder à la page.
- **Fixer l'adresse de la centrale** (bail DHCP fixe sur la box) et la mettre dans
  `IPEOS_PANEL_IPS` : un appareil du réseau ne peut alors ni se faire passer pour la
  centrale, ni bloquer sa connexion. Toute tentative refusée apparaît dans l'historique
  (« Connexion refusée sur le port de la centrale », « Appairage concurrent refusé »…).
- **Limite du protocole de la centrale**, non corrigeable côté serveur : ses échanges ne
  sont protégés que par un XOR à clé fixe et publique. Quelqu'un qui intercepte le trafic du
  réseau local peut les lire et les modifier ; isoler la centrale et le serveur sur un
  réseau dédié réduit ce risque.

## Avec VS Code

```bash
code open-ipeos.code-workspace
```

1. Installer les extensions recommandées (VS Code le propose à l'ouverture).
2. `Ctrl+Maj+P` → **Tasks: Run Task** → « Créer le venv + installer les dépendances »
   (crée `.venv/` avec les dépendances de développement).
3. Créer le fichier `.env` (`cp .env.example .env`) avec au moins `IPEOS_CENTRAL_ID`.
4. `F5` → « Serveur IPEOS (http://localhost:8080) » : lance `server.app` sous débogueur
   (points d'arrêt dans `ipeos/connector.py`, `server/app.py`…). Le fichier `.env` est
   chargé automatiquement (et aussi par la tâche « Lancer le serveur IPEOS »).
5. Les tests (`tests/`) apparaissent dans l'onglet **Tests** (pytest).

## Mapper les contacts d'ouverture (couper la sirène, armer)

Les détecteurs d'ouverture ne remontent rien tant que la centrale est désarmée : il faut
un **test armé**. Pour le faire sans réveiller tout le quartier :

1. **Couper la sirène** (bouton 🔇). Le serveur relit toute la config système (`GetSys`),
   met uniquement `AlarmTime` à 0 et réécrit le tout (`SetSys`), sans toucher aux autres
   réglages. La valeur d'origine est mémorisée pour la rétablir (bouton 🔊).
2. **Armer** depuis la page, ouvrir chaque porte / fenêtre : la zone passe en **ALARME**
   avec son numéro → la nommer → **désarmer** → recommencer.
3. **Rétablir la sirène** à la fin.

Rien n'est déclenché automatiquement : ces actions partent toujours d'un clic.

## Comment ça marche

En fonctionnement normal la centrale **n'écoute pas** : c'est **elle qui appelle** le
serveur (celui qu'on pointe via « IP serveur Appli »). Le serveur joue donc le rôle de
l'ancien cloud. `ipeos/connector.py` écoute sur 18034, vérifie l'Id annoncé, appaire la
centrale à chaque (re)connexion, maintient le lien et rafraîchit en continu l'état et les
zones ; la page web lit ce cache via l'API. Le protocole est décrit (en anglais) dans
[docs/protocol.md](docs/protocol.md).

## Arborescence

```
ipeos/protocol.py       protocole Meian (chiffrement, trames, commandes, décodage)
ipeos/connector.py      connecteur centrale : lien permanent + cache d'état thread-safe
server/app.py           API web FastAPI + sert l'interface
server/config.py        configuration (variables IPEOS_*)
server/accounts.py      comptes et sessions + commande de gestion des comptes
server/auth.py          empreintes de mots de passe, jetons, anti-force brute
server/name_sync.py     synchronisation des noms de zone appli -> centrale
server/link_watch.py    surveillance du lien centrale + alerte webhook
server/notify.py        notifications push des événements (ntfy…)
server/db.py            base SQLite (noms des zones, historique)
server/zones_seed.example.json  modèle de libellés de zones ; copier en zones_seed.json
                        (non commité) : zones ajoutées au démarrage si elles manquent
web/index.html          interface web responsive (état, zones, historique, réglages)
web/login.html          page de connexion
tests/                  tests (protocole, connecteur, base, comptes, API, synchro, JavaScript)
tools/fake_panel.py     centrale simulée, pour développer et tester sans matériel
tools/                  scripts de rétro-ingénierie et d'administration ponctuelle
docs/protocol.md        le protocole Meian / iAlarm tel qu'implémenté (en anglais)
docs/architecture.md    architecture cible
docs/screenshots/       captures d'écran du README
ruff.toml               contrôle statique (code mort, noms indéfinis)
```

## Contribuer

Signalements de bugs, rapports de compatibilité avec d'autres centrales et pull requests
sont bienvenus : voir [CONTRIBUTING.md](CONTRIBUTING.md).

## Avertissement

Projet personnel de rétro-ingénierie à des fins d'interopérabilité avec du matériel
légitimement possédé, dont le service d'origine n'existe plus. Aucune donnée sensible
(mots de passe Wi-Fi, identifiants) ne doit être commitée.
