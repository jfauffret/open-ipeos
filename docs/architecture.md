# Architecture — serveur IPEOS

Ce document décrit le serveur **tel qu'il est** (branche `main`). Le guide d'utilisation
(installation, lancement, comptes, API) est dans le [README](../README.fr.md).

## 1. Vue d'ensemble

```
  Détecteurs radio 433 MHz ──> Centrale IPEOS
                                  │  la centrale APPELLE le serveur (TCP 18034),
                                  │  protocole Meian : XML chiffré par XOR à clé fixe
                                  ▼
  ┌──────────────────────── Serveur Python (un processus) ────────────────────────┐
  │ ipeos/connector.py   lien permanent, file de commandes, cache d'état          │
  │        │  événements                ▲ lecture du cache / commandes            │
  │        ▼                            │                                         │
  │ server/db.py (SQLite) ◄── server/app.py (FastAPI + uvicorn) ──► webhook alerte │
  │  zones, historique,                 │  pages web + API JSON                    │
  │  comptes, sessions                  │                                          │
  └─────────────────────────────────────┼──────────────────────────────────────────┘
                                        ▼
               Navigateur (PC, téléphone) : interroge /api/state toutes les 1,5 s
```

Point de départ du projet : en fonctionnement normal la centrale **n'écoute pas**, c'est
**elle qui appelle** le serveur désigné par son réglage « IP serveur Appli ». Le serveur
joue donc le rôle de l'ancien cloud du fabricant.

## 2. Modules

| Module | Rôle |
|---|---|
| `ipeos/protocol.py` | Protocole pur, sans réseau : chiffrement XOR, découpage des trames, construction des commandes, décodage des réponses, tables (types de zone, codes d'événement). |
| `ipeos/connector.py` | Lien avec la centrale : écoute du port 18034, appairage, keepalive, lectures périodiques, file d'envoi espacée, cache d'état protégé par un verrou, événements déduits des changements d'état. |
| `server/app.py` | Application FastAPI : middlewares de sécurité, routes de l'API, pages web, traçabilité des commandes. |
| `server/accounts.py` | Comptes et sessions, et la commande `python -m server.accounts`. |
| `server/auth.py` | Empreintes de mots de passe (scrypt), jetons de session, anti-force brute, noms d'hôte de la machine. |
| `server/name_sync.py` | Synchronisation des noms de zone, de l'appli (la référence) vers la centrale. |
| `server/link_watch.py` | Surveillance du lien et alerte par webhook. |
| `server/notify.py` | Notifications push des événements de l'historique (sirène en priorité). |
| `server/db.py` | Base SQLite : zones, historique, comptes, sessions. |
| `server/config.py` | Seul endroit où les variables `IPEOS_*` sont lues. |
| `web/index.html`, `web/login.html` | Interface (une page, quatre onglets) et page de connexion ; JavaScript sans dépendance. |

## 3. Le lien avec la centrale

### Trames

Chaque trame : en-tête de 16 octets (`@ieM`, `@naP` ou `@alA` + longueur + numéro de
séquence), corps XML chiffré par XOR (clé fixe de 128 octets), puis 4 octets de numéro de
séquence. `%maI` (4 octets, sans corps) sert de keepalive. Le numéro de séquence va de 1 à
9999 puis repart à 1 (rebouclage validé sur la vraie centrale).

### Appairage

1. La centrale ouvre une connexion TCP et envoie `@naP` `/Root/Pair/Device` avec son Id.
2. Le serveur vérifie : l'adresse de la centrale (`IPEOS_PANEL_IPS`, avant même de lui
   réserver un créneau), puis l'Id (`IPEOS_CENTRAL_ID`). Un lien qui répond n'est jamais
   remplacé par une connexion venant d'une autre adresse.
3. Le serveur répond par un accusé `@ieM` reprenant l'Id ; le lien est établi.

Au plus 4 connexions non appairées sont acceptées en même temps, chacune pendant 30 s au
plus.

### Lectures périodiques (uniquement quand la file d'envoi est vide)

| Commande | Fréquence | Contenu |
|---|---|---|
| `%maI` | toutes les 8 s | keepalive |
| `GetAlarmStatus` + `GetByWay` (4 pages de 10 zones) | environ toutes les 2 s | état d'armement, état de chaque zone (bits : en service, alarme, bypass, défaut, pile faible, perte radio) |
| `GetZone` (pages de taille variable, enchaînées) | toutes les 30 s | type, son de sirène et nom de chaque zone |
| `GetSys` | toutes les 30 s | réglages système (délais, durée de sirène…) |
| `GetTemperature` | à la demande | température de la centrale |

Les commandes partent **une à une, espacées d'au moins 0,5 s**, pour ne pas saturer la
centrale. Deux balayages `GetZone` ne se chevauchent jamais : un balayage demandé pendant un
autre attend sa fin.

### Événements

La centrale ne pousse spontanément (`@alA`) que le battement « Secteur OK ». Les autres
événements de l'historique sont **déduits** par le serveur :

- changement d'état d'armement relu par `GetAlarmStatus` ;
- apparition du bit « alarme » d'une zone, relue par `GetByWay` (intrusion) ;
- changement de la durée de sirène, relu par `GetSys` ;
- commande envoyée depuis l'appli, avec le nom du compte ;
- incident de sécurité (connexion ou appairage refusé), au plus un par adresse toutes les
  10 minutes.

Ils sont écrits dans SQLite par un thread dédié, pour qu'une base lente ne retarde jamais
le lien.

### Écritures (lecture-modification-écriture)

Toute écriture repart de la dernière lecture de la centrale et ne change que le champ
demandé :

- `SetSys` réécrit **tous** les champs lus par `GetSys`, avec la valeur modifiée ;
- `SetZone` réécrit `Type`, `Voice` et `Name` tels que relus par `GetZone`, sauf le champ
  modifié. `<Pos>` est compté **à partir de 0** (zone 1 → `Pos` 0).

Garde-fous : une écriture est refusée si la centrale est déconnectée, ou si la donnée de
départ n'a pas été relue sur la connexion courante. La file d'envoi est vidée à chaque
déconnexion : rien ne part en différé. La relecture suivante confirme l'écriture. La
« réponse » `ERR|00` de la centrale n'est qu'un accusé de réception et ne prouve rien.

## 4. Modèle d'exécution

| Fil d'exécution | Rôle |
|---|---|
| Thread d'acceptation | `accept()` sur le port 18034, filtrage des adresses |
| Un thread par connexion de la centrale | réception, découpage des trames, keepalive, lectures, envoi espacé |
| Thread de persistance | écriture des événements dans SQLite |
| Boucle asyncio d'uvicorn | middlewares, routes asynchrones, surveillance du lien (tâche toutes les 30 s) |
| Pool de threads d'uvicorn | routes synchrones (la plupart), avec la base SQLite |

L'état partagé du connecteur est protégé par un verrou, et SQLite par un verrou global
(une connexion par opération). Les horloges internes du lien sont monotones : un saut de
l'heure système ne fige pas le keepalive.

## 5. Données (SQLite)

| Table | Contenu |
|---|---|
| `zones` | nom (référence de l'appli), nature du détecteur (`volumetrique`, `ouverture`…) |
| `events` | historique ; seuls les messages poussés par la centrale sont dédoublonnés (`dedup_key`) ; au-delà de 20 000 lignes, les plus anciennes sont purgées |
| `users` | comptes : nom, empreinte scrypt du mot de passe |
| `sessions` | empreinte SHA-256 du jeton, échéance (30 jours sans usage, 90 jours au plus) |

La base est créée avec les droits `600`. `server/zones_seed.json` ajoute au démarrage les
zones connues absentes de la base, sans jamais écraser une zone existante.

## 6. Interface web et sécurité

Chaque requête traverse, dans cet ordre :

1. **contrôle du nom d'hôte** : seuls localhost, l'IP et le nom de la machine (plus
   `IPEOS_ALLOWED_HOSTS`) sont acceptés (anti « DNS rebinding ») ;
2. **en-têtes de sécurité** ajoutés à la réponse (pas d'iframe, `nosniff`, pas de
   `Referer`) ;
3. **contrôle d'origine** des écritures (anti-CSRF) puis **session** obligatoire dès qu'un
   compte existe (sans compte, l'interface n'est servie que sur la machine elle-même).

L'interface interroge `/api/state` toutes les 1,5 s : c'est plus simple qu'un WebSocket, et
assez rapide pour le test des détecteurs. Tous les comptes ont les mêmes droits ; chaque
commande est tracée avec le nom du compte.

**Risque résiduel** : le protocole de la centrale n'est protégé que par un XOR à clé fixe et
publique ; quelqu'un qui intercepte le trafic du réseau local peut le lire et le modifier.
Isoler la centrale et le serveur sur un réseau dédié réduit ce risque.

## 7. Déploiement et accès distant (à venir)

- **Hébergement** : la VM de la Freebox, toujours allumée, avec une IP fixe ; la centrale
  pointe son « IP serveur Appli » vers elle. Service `systemd` (exemple dans le README).
- **HTTPS** : reverse proxy (Caddy avec certificat interne, par exemple) devant le serveur,
  qui écoute alors sur `127.0.0.1`. Prérequis de tout accès hors du réseau local.
- **Accès distant** : de préférence par le **VPN WireGuard intégré à la Freebox** (la page
  reste privée) ; un accès web public via HTTPS reste possible, avec plus de surface
  d'attaque.

## 8. Commandes connues du protocole

Le protocole Meian expose l'essentiel du menu administrateur de l'appli d'origine. État
d'utilisation dans ce serveur :

| Domaine | Commandes | État |
|---|---|---|
| État et armement | `GetAlarmStatus`, `SetAlarmStatus` | **utilisées** |
| États des zones | `GetByWay` | **utilisée** |
| Zones (type, son, nom) | `GetZone`, `SetZone` | **utilisées** (types écrivibles : temporisation, périmétrique, intérieure) |
| Réglages système | `GetSys`, `SetSys` | **utilisées** (délais, durée de sirène) |
| Température | `GetTemperature` | **utilisée**, à la demande |
| Détecteurs radio | `GetSensor` | lue seulement : liste les codes radio des 32 emplacements |
| Apprentissage radio | `GetWlsList`, `GetWlsStatus`, `SetSensor` | non utilisées (`GetWlsList` répond vide) |
| Délais, horaires, armement auto | `GetDefense`/`SetDefense`, `GetTime`/`SetTime` | non essayées |
| GSM | `GetGprs`/`SetGprs`, `GetPhone`/`SetPhone`, `GetTel`/`SetTel` | non essayées |
| Serveurs (appli, télésurveillance) | `GetPairServ`/`SetPairServ`, `GetServ`/`SetServ` | non essayées |
| Badges, télécommandes, scénarios, e-mail | `GetRfid`, `GetRemote`, `GetSwitch`, `GetArea`, `GetEmail` (+ `Set…`) | non essayées |
| Journal de la centrale | `GetLog`, `GetEvents` | refusées par ce firmware : l'historique est donc construit par le serveur |

Toute nouvelle écriture suivra le même principe : lecture, modification d'un seul champ,
écriture, relecture de confirmation, validée d'abord sur la vraie centrale.
