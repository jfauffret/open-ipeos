# open-ipeos

🇬🇧 **English** · 🇫🇷 [Français](README.fr.md)

Self-hosted server and web interface to control an **Atlantic'S IPEOS** alarm panel
(the manufacturer, LM2 Group, was liquidated in 2025; the original cloud and mobile app
are gone).

This project gives you back **full local control** of the panel, without the defunct app
or cloud, by reverse-engineering its protocol (OEM **Meian**, "iAlarm" protocol over
TCP port 18034, XOR-encrypted XML).

| Alarm in progress | Zones | History | Settings (dark theme) |
|---|---|---|---|
| ![Home screen during an alarm](docs/screenshots/alarm-clair.png) | ![Zones](docs/screenshots/zones-clair.png) | ![Event history](docs/screenshots/history-clair.png) | ![Settings, dark theme](docs/screenshots/settings-sombre.png) |

<sub>Screenshots taken with the simulated panel (`tools/fake_panel.py`), fictional zones.</sub>

> ⚠️ **Independent project, not affiliated** with Atlantic'S, LM2 Group or Meian. Brand
> names are only used to state compatibility. An alarm protects property and people: this
> software comes **with no warranty whatsoever** (see [LICENSE](LICENSE)); use it at your
> own risk. Never expose ports 18034 and 8080 to the Internet: remote access through a VPN
> only.
>
> Tested with a single Atlantic'S IPEOS panel. Other Meian / iAlarm panels that let you set
> the "app server" IP address may work: feedback welcome.
>
> Prior work on the protocol, many thanks to: [pyialarm](https://github.com/RyuzakiKK/pyialarm)
> (Apache 2.0), node-ialarm and meian-client.

> 🔐 **The interface is protected by personal accounts** (one per family member) as soon as
> one account exists. With no account, it is only reachable from the server machine itself.
> See [Accounts and login](#accounts-and-login).

> 🇫🇷 The web interface, log messages and code comments are in **French** for now.
> Translations are welcome.

## Features

- **Personal accounts**: login page, 30-day session per device, logout; the history shows
  **who** armed, disarmed, silenced the siren or changed a setting.
- **Permanent link with the panel**: the panel calls the server, which pairs it (only if
  it announces the expected Id), keeps the link alive (keepalive every 8 s) and keeps
  reading its state.
- **Status and arming**: full arm / partial (stay) arm / disarm, from the page or the API.
- **Zones** (up to 40): state of each detector (in use, alarm, fault, low battery, radio
  loss, bypass), siren sound, panel zone type.
- **Synchronised zone names**: a name entered in the app is also written to the panel
  (visible on its keypad). Each card shows whether it is in sync, being written, or
  different (see [Zone names and types](#zone-names-and-types)).
- **Zone types** (Delay, Perimeter, Interior) settable through the API: enough to separate
  door/window contacts from motion detectors for night-time partial arming.
- **History** of events (arming, intrusions, settings, security incidents), stored in
  SQLite. Each zone-related event shows the zone number **and name** ("Z3 Living room").
- **Settings**: entry and exit delays, siren duration, silencing / restoring the siren.
  Every write first reads the panel configuration back and only changes the requested
  field.
- **Panel temperature**, read on demand.
- **Alert** (webhook: ntfy, Gotify…) when the panel stops answering, then when it is back.
- **Phone notifications** (same webhook): alarm with siren triggered (urgent priority,
  named zone), arming / disarming (from the app: by whom; otherwise "from the keypad or a
  remote"), low battery / radio loss of a detector, siren duration change. Optionally,
  **free Free Mobile SMS** (French carrier; alarms only by default) to each family line.
  Test button in Settings.
- **Plain-language link diagnostics**: `/api/debug/link`.
- **Security**: OWASP Top 10 review done and fixed.
- **Always-on service** with systemd, e.g. in an Ubuntu VM on the home router (see
  [example 6](#6-always-on-service-systemd)).
- **Access from a phone outside the home** through a WireGuard VPN (one WireGuard peer per
  phone), tested over 4G.

### Not supported yet

The server cannot do the following yet; use the panel keypad instead:

- Making zone types **Inactive, Emergency and 24h** writable (token to capture, see
  [Zone names and types](#zone-names-and-types)).
- Adding / removing detectors (`GetSensor` already lists their radio codes).
- GSM settings.
- **Linking remote controls** to people (knowing who armed or disarmed with their remote):
  `GetRemote` does list the remotes' radio codes, but the panel does not report which one
  was used. Only actions made from the app are attributed (account name).

Deployment choice, not planned:

- **HTTPS** (reverse proxy in front of the server): remote access goes through a WireGuard
  VPN, which already encrypts traffic. Port 8080 is not opened to the Internet.

## Requirements

- **Python 3.12** (tested version) and `git`.
- An **always-on** machine on the same network as the panel, with a **fixed LAN IP**
  (for example a VM on the home router, see [docs/architecture.md](docs/architecture.md)).
- The panel set up to call this machine: admin menu **SMS-Tél-APP** →
  "IP serveur Appli" (app server IP) = the machine's IP, port **18034**.
- The **panel Id** (`IPEOS_CENTRAL_ID`, mandatory). The server rejects any panel announcing
  another Id. To find it: start the server with any value; the log line
  `appairage refusé : Id annoncé '…'` (pairing refused, announced Id) and
  `/api/debug/link` (field `last_refused_id`) show the real Id. In the examples below,
  replace `YOUR_ID`.
- Preferably, a **fixed IP address for the panel** (static DHCP lease on the router), to put
  in `IPEOS_PANEL_IPS`.

## Installation

```bash
git clone https://github.com/jfauffret/open-ipeos.git
cd open-ipeos
python3 -m venv .venv                      # mandatory on Ubuntu 24.04 / Debian 12
.venv/bin/pip install -r requirements.txt
```

Three dependency files, with pinned versions:

| File | Contents | For |
|---|---|---|
| `requirements.txt` | FastAPI, Uvicorn | the server |
| `requirements-dev.txt` | server + pytest, httpx, quickjs, ruff | development, tests and CI |
| `requirements-tools.txt` | pyialarm, dicttoxml2 | the old scripts in `tools/` |

## Running examples

Run every command from the repository root. Variables are described in
[Configuration](#configuration).

### 0. Try it without a panel

`tools/fake_panel.py` simulates a panel with fictional zones (see
[CONTRIBUTING.md](CONTRIBUTING.md)):

```bash
IPEOS_CENTRAL_ID=DEMO000001 IPEOS_DB=/tmp/demo.db .venv/bin/python -m server.app   # terminal 1
.venv/bin/python tools/fake_panel.py                                              # terminal 2
```

### 1. First run (on the machine itself)

```bash
IPEOS_CENTRAL_ID=YOUR_ID .venv/bin/python -m server.app
```

Open **http://localhost:8080**. By default the server only listens on the machine itself
(`127.0.0.1`): as long as no account exists, the page opens without login. Nothing needs
to be done server-side for the panel link: the panel calls in. Once paired, the page shows
"Connectée" (connected).

Zone labels (optional): copy the template and edit it. The local file is not committed;
at startup it is added to the database for zones that are not there yet.

```bash
cp server/zones_seed.example.json server/zones_seed.json
```

### 1b. Access from the family's phones

Create one account per person (the password is asked twice, 10 characters minimum), then
listen on the network:

```bash
.venv/bin/python -m server.accounts add Sam
.venv/bin/python -m server.accounts add Alex
IPEOS_CENTRAL_ID=YOUR_ID IPEOS_WEB_HOST=0.0.0.0 .venv/bin/python -m server.app
```

Open `http://<machine-ip>:8080` on the phone: the login page appears, and the session
stays open for 30 days. With no account at all, the server **refuses to start** with
`IPEOS_WEB_HOST=0.0.0.0`.

### 2. With a `.env` file

To avoid retyping variables, put them in a `.env` file at the root (ignored by git). The
commented template `.env.example` lists every variable:

```bash
cp .env.example .env        # then fill it in, for example:
```

```bash
# .env
IPEOS_CENTRAL_ID=YOUR_ID
IPEOS_PANEL_IPS=192.168.1.50
IPEOS_WEB_HOST=0.0.0.0
IPEOS_ALERT_URL=https://ntfy.sh/ipeos-maison-7f3k9q
IPEOS_LOG_LEVEL=INFO
```

The server does not read this file itself. Load it into the shell before starting:

```bash
set -a; . ./.env; set +a
.venv/bin/python -m server.app
```

In VS Code, the `F5` debug configuration loads it automatically.

### 3. With alerts and phone notifications (ntfy)

1. Install the **ntfy** app on the phone and subscribe to a hard-to-guess topic (an
   ntfy.sh topic is public: anyone who knows its name can read the messages).
2. Start the server with that topic:

```bash
IPEOS_CENTRAL_ID=YOUR_ID \
IPEOS_ALERT_URL=https://ntfy.sh/ipeos-maison-7f3k9q \
.venv/bin/python -m server.app
```

The server sends "PLUS DE RÉPONSE" (no more answer) when the panel has not answered for
more than a minute, then "lien rétabli" (link restored) when it comes back. Without
`IPEOS_ALERT_URL`, a lost link is only written to the logs.

The same topic receives **alarm events**: "ALARME : sirène déclenchée" (siren triggered;
urgent priority: in the ntfy app, allow urgent notifications to bypass Do Not Disturb),
arming / disarming, detector faults, siren setting. Choose categories with
`IPEOS_NOTIFY_EVENTS` (see the variables table). Reminder: the panel pushes no events;
they are deduced from the state read every few seconds, so an alarm is notified a few
seconds late.

To test: **🔔 Envoyer une notification de test** button in Settings, or without the server:

```bash
curl -d "IPEOS alert test" https://ntfy.sh/ipeos-maison-7f3k9q
```

### 3b. Free Mobile SMS (France only)

For each Free Mobile line that should be notified:

1. Free Mobile customer area > **Mes options** > enable **Notifications par SMS**.
2. Note the line's **login** and the displayed **key**.

Then, in the server's `.env` (never in the repository):

```bash
IPEOS_SMS_FREE=12345678:keyLine1,87654321:keyLine2
IPEOS_SMS_EVENTS=alarme          # default; e.g. alarme,armement for more
```

Each line only receives **its own** SMS (a limit of the Free service): one key per person.
An alarm SMS looks like "ALARME : sirène déclenchée / Intrusion : Z08 Salon / Sirène
pendant 180 s.". The Settings test button also sends an SMS to each line. On error, the
server log gives the cause (403 = option not enabled or wrong key, 402 = too many SMS in a
short time).

### 4. Diagnosing a link problem

Detailed logs:

```bash
IPEOS_CENTRAL_ID=YOUR_ID IPEOS_LOG_LEVEL=DEBUG .venv/bin/python -m server.app
```

In another terminal, the link verdict and the latest frames exchanged. As soon as an
account exists, the whole API requires a session (otherwise:
`{"error":"connexion requise"}`): open one once as in
[§ 5](#5-command-line-control), then pass the cookie with `-b`:

```bash
curl -s -b ~/.ipeos-cookie http://localhost:8080/api/debug/link | python3 -m json.tool --no-ensure-ascii
curl -s -b ~/.ipeos-cookie "http://localhost:8080/api/debug/frames?contains=Pair&limit=5" | python3 -m json.tool --no-ensure-ascii
```

With no account (first local run), `-b` is not needed but does no harm.

What `verdict` means:

| Verdict | Meaning | What to do |
|---|---|---|
| `OK : la centrale répond …` | Everything works | Nothing |
| `DÉCONNECTÉ : la centrale n'est pas reliée au serveur` | The panel has not connected | Check "IP serveur Appli", port 18034, the machine's firewall |
| `DÉCONNECTÉ : appairage refusé, Id annoncé '…'` | A panel connected with another Id | Set `IPEOS_CENTRAL_ID` to the Id shown, if it really is your panel |
| `PROBLÈME : aucune réponse de la centrale depuis plus de 30s` | Connected but silent | Restart the server; if it persists, restart the panel |

### 5. Command-line control

As soon as an account exists, open a session first; `curl` keeps the cookie in
`~/.ipeos-cookie` (`-c` to save it, `-b` to send it). The session lasts 30 days; run the
login command again after that:

```bash
curl -s -c ~/.ipeos-cookie http://localhost:8080/api/login -H 'Content-Type: application/json' \
     -d '{"name": "Sam", "password": "…"}'
curl -s -b ~/.ipeos-cookie http://localhost:8080/api/me
```

```bash
# Full state (arming, zones, history, settings)
curl -s -b ~/.ipeos-cookie http://localhost:8080/api/state | python3 -m json.tool --no-ensure-ascii

# Silence the siren, then restore it to 180 s
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/siren -H 'Content-Type: application/json' -d '{"seconds": 0}'
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/siren -H 'Content-Type: application/json' -d '{"seconds": 180}'

# Partial (stay) arm, then disarm
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/alarm -H 'Content-Type: application/json' -d '{"action": "STAY"}'
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/alarm -H 'Content-Type: application/json' -d '{"action": "DISARM"}'

# Entry delay to 30 s (other settings unchanged)
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/settings -H 'Content-Type: application/json' -d '{"in_delay": 30}'

# Rename zone 4 (app + panel), then set zone 12 to Perimeter
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/zones/4 -H 'Content-Type: application/json' -d '{"name": "Dining room"}'
curl -s -b ~/.ipeos-cookie -X POST http://localhost:8080/api/zones/12/type -H 'Content-Type: application/json' -d '{"type": "perimetrique"}'
```

Writes answer **503** when the panel is not connected: nothing is queued to be sent later
(only the local name is saved, see below).

### 6. Always-on service (systemd)

> ⚠️ Read [Before going live](#before-going-live) first: an always-on service makes the
> interface reachable from the whole network, all the time.

Example with a service user `ipeos` (no password, no shell) whose home directory is
`/opt/open-ipeos`; `git clone` creates the `open-ipeos` subdirectory there, which holds
the repository and its venv:

```bash
sudo useradd --system --create-home --home-dir /opt/open-ipeos --shell /usr/sbin/nologin ipeos
sudo -u ipeos sh -c 'cd /opt/open-ipeos && git clone https://github.com/jfauffret/open-ipeos.git \
     && cd open-ipeos && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt'
```

```ini
# /etc/systemd/system/open-ipeos.service
[Unit]
Description=open-ipeos (alarm panel server)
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
# /etc/open-ipeos.env  (same variables as .env, without "export")
IPEOS_CENTRAL_ID=YOUR_ID
IPEOS_PANEL_IPS=192.168.1.50
IPEOS_WEB_HOST=0.0.0.0
IPEOS_DB=/var/lib/open-ipeos/ipeos.db
# host alias of the server in the PC's /etc/hosts (otherwise 400); no trailing comment,
# systemd would include it in the value
IPEOS_ALLOWED_HOSTS=ipeos-vm
IPEOS_ALERT_URL=https://ntfy.sh/ipeos-maison-7f3k9q
```

`sudo chmod 600 /etc/open-ipeos.env`: it contains the panel Id.

Create the accounts **in the same database as the service**, before its first start
(with no account, it refuses to start with `IPEOS_WEB_HOST=0.0.0.0`):

```bash
sudo install -d -o ipeos -g ipeos /var/lib/open-ipeos
sudo -u ipeos sh -c 'cd /opt/open-ipeos/open-ipeos && IPEOS_DB=/var/lib/open-ipeos/ipeos.db \
     .venv/bin/python -m server.accounts add Sam'
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now open-ipeos
journalctl -u open-ipeos -f          # follow the logs
```

After changing the `.service` file: `sudo systemctl daemon-reload` then
`sudo systemctl restart open-ipeos`. Finally, set the panel's "IP serveur Appli" to the
server's IP, port 18034: `journalctl` should show the pairing.

`StateDirectory` creates `/var/lib/open-ipeos` for the database, outside the repository:
a `git pull` does not touch it. Ports 18034 and 8080 are above 1024: no root needed.

### 7. Running the tests and static checks

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check ipeos server tests tools     # dead code, undefined names
.venv/bin/python -m pytest -q tests
```

The tests open no socket to the panel and use a temporary database: they can run while
the server is running. They cover the protocol, the connector, the database, accounts and
login, the API and the pages' JavaScript (syntax and rendering, through the `quickjs`
engine, no browser). GitHub CI (`.github/workflows/tests.yml`) runs the same checks on
every pull request and every push to `main`.

## Accounts and login

One account per person, **all with the same rights**. Accounts are managed on the server
from the command line (with the same environment as the server, to target the same
`IPEOS_DB` database):

| Command | Effect |
|---|---|
| `python -m server.accounts add Alex` | creates the account (password asked twice, 10 characters minimum) |
| `python -m server.accounts passwd Alex` | changes the password and **closes all its sessions** |
| `python -m server.accounts logout Alex` | closes its sessions (lost phone…) without changing the password |
| `python -m server.accounts remove Alex` | deletes the account and its sessions |
| `python -m server.accounts list` | lists accounts, their open sessions and last activity |

How it works:

- **When is login required?** As soon as one account exists, on every page and the whole
  API. With no account, the interface stays open **only** if the server listens on the
  machine alone (`127.0.0.1`, the default); with `IPEOS_WEB_HOST=0.0.0.0` and no account,
  it refuses to start.
- **Session**: cookie valid for 30 days, extended on use, not readable by JavaScript
  (`HttpOnly`), never sent from another site (`SameSite=Strict`), and flagged `Secure` as
  soon as the page is served over HTTPS. The logout button is in Réglages → Infos.
- **Passwords**: only their scrypt hash is stored; the session token is only stored as a
  SHA-256 hash.
- **Brute force**: 10 failures in 5 minutes from one address block it for 5 minutes. An
  unknown name and a wrong password get the same answer.
- **Cross-site requests**: any write whose origin is not this page is refused (403), even
  without accounts.
- **Host name**: only `localhost`, the machine's IP address and name (plus
  `IPEOS_ALLOWED_HOSTS`) are accepted in the `Host` header; any other name gets 400. A
  malicious site therefore cannot target the server by pointing its own name at this
  machine ("DNS rebinding").
- **Security headers** on every response: the page cannot be shown in an iframe
  (anti-clickjacking), `nosniff`, no `Referer` sent.
- **Database** readable by its owner only (`600`): it holds password hashes and history.
- **Lifetime**: a session lasts 30 days without use, and 90 days at most even if used
  daily.
- **History**: each command is logged with the account name, for example
  "Désarmement demandé (Alex)" (disarm requested) or "Sirène coupée (Sam)" (siren
  silenced). Security incidents (connection refused on the panel port, pairing refused…)
  are listed too.

## Zone names and types

### Names: the app is the reference

Saving a name in the page (or `POST /api/zones/{n}`) stores it in the local database
**and** writes it to the panel if it differs. Under each name, the card shows:

| Display | Meaning |
|---|---|
| ✓ centrale | the panel has this name |
| ⏳ écriture dans la centrale… | write sent, waiting for read-back (up to a minute) |
| ⚠ centrale : « … » + **Envoyer vers la centrale** | the panel has another name (e.g. renamed on the keypad) |
| ⚠ centrale déconnectée : à synchroniser | name saved in the app, to be sent when the panel reconnects |

Panel constraints:
- **16 bytes** at most (an accented character counts as 2): beyond that the panel gets a
  shortened name, and the page shows it.
- Characters **`< > & |`** are refused (they would break the frame).

### Zone types

Types offered by the panel keypad, in numeric order:

| No. | Type (keypad) | Writable via API | Use |
|---|---|---|---|
| 0 | Inactif (inactive) | no | — |
| 1 | Temporisation (delay) | `temporisation` | detector on the entry path: leaves the entry delay to disarm |
| 2 | Périmétrique (perimeter) | `perimetrique` | door and window contacts |
| 3 | Intérieure (interior) | `interieure` | motion detectors in living areas |
| 4 | Urgence (emergency) | no | — |
| 5 | 24h | no | — |

Only tokens captured on a real panel are writable (`TYP,DE|1`, `TYP,SI|2`, `TYP,IN|3`).
To add one: set that type on a zone **from the keypad**, read the token back with
`curl -s -b ~/.ipeos-cookie http://localhost:8080/api/debug/zone/<n>`, then add it to
`ZONE_TYPE_TOKENS` in `ipeos/protocol.py`.

### Night-time partial arming

**Validated on a real panel**: in **partial** (stay) arming, **Interior** zones are ignored
and **Perimeter** zones stay active. Motion detectors set to Interior therefore let you
move around, while opening a door or window triggers the alarm.

Test to repeat after any zone type change: silence the siren (🔇) → partial arm → walk past
a motion detector (nothing should happen) → walk past the Delay zone → open a window (the
alarm must trigger) → disarm → restore the siren (🔊). The page history records every
trigger.

> ⚠️ `<Pos>` in `SetZone` is **0-based** (zone 1 → `Pos` 0). Before the SetZone fix, each
> "zone N" write changed zone N+1: if in doubt on an older installation, check types and
> sounds on the keypad.

## Configuration

All variables are read in `server/config.py`.

| Variable | Default | Role |
|---|---|---|
| `IPEOS_CENTRAL_ID` | *(mandatory)* | Panel Id. **Only a panel announcing this Id can pair.** Without it, the server refuses to start |
| `IPEOS_PANEL_PORT` | `18034` | Port the panel calls |
| `IPEOS_PANEL_IPS` | *(empty)* | IP addresses allowed on the panel port, comma-separated. **Recommended**: without it, any device on the network can connect (warning at startup) |
| `IPEOS_WEB_HOST` | `127.0.0.1` | Web page listening interface: `127.0.0.1` = this machine only, `0.0.0.0` = whole network (requires at least one account, see [Accounts and login](#accounts-and-login)) |
| `IPEOS_WEB_PORT` | `8080` | Web page port |
| `IPEOS_ALLOWED_HOSTS` | *(empty)* | Host names accepted **in addition to** localhost, the machine's IP and name (e.g. an HTTPS reverse proxy name) |
| `IPEOS_DB` | `server/ipeos.db` | SQLite database (zone names + history) |
| `IPEOS_ALERT_URL` | *(empty)* | Webhook called when the panel stops answering / comes back, and for event notifications |
| `IPEOS_NOTIFY_EVENTS` | `alarme,armement,technique,reglages` | Notified events, among `alarme` (alarm), `armement` (arming), `technique` (low battery, radio loss, mains), `reglages` (siren duration), `securite` (refused connections); or `toutes` (all), `aucune` (none) |
| `IPEOS_SMS_FREE` | *(empty)* | Free Mobile SMS: `login:key` per line, comma-separated (secret, `.env` only) |
| `IPEOS_SMS_EVENTS` | `alarme` | Events sent by SMS (same categories as `IPEOS_NOTIFY_EVENTS`) |
| `IPEOS_LOG_LEVEL` | `INFO` | Log level (`DEBUG`, `INFO`, `WARNING`…) |
| `IPEOS_MAX_ZONE` | `12` | Free zones above this number are hidden |
| `IPEOS_SEQ_START` | `10` | Diagnostics only: starting sequence number (e.g. `9980` to check within a minute, in `/api/debug/link`, that the panel accepts the 9999 → 1 wrap-around) |

Only one instance can listen on the panel port, and the panel calls a single address: for
a second test server, change `IPEOS_PANEL_PORT`, `IPEOS_WEB_PORT` and `IPEOS_DB`. It will
not get the real panel, but lets you test the page and the API.

## API

| Method and route | Role |
|---|---|
| `GET /api/state` | Full state: connection, arming, visible zones (including `name_sync`), history, settings, temperature |
| `POST /api/alarm` | `{"action": "ARM" \| "STAY" \| "DISARM" \| "CLEAR"}` |
| `POST /api/siren` | `{"seconds": 0}` silences the siren, `{"seconds": N}` sets it (0 to 3600) |
| `POST /api/settings` | `in_delay`, `out_delay` (0 to 600 s), `alarm_time` (0 to 3600 s); only the fields given change |
| `POST /api/temperature/read` | Triggers a reading; the value then appears in `/api/state` |
| `POST /api/zones/{num}` | Name and detector kind of a zone (1 to 40): `{"name": "Living room", "kind": "volumetrique"}`. The name is also written to the panel (response: `panel.status` = `sent` \| `unchanged` \| `offline`) |
| `POST /api/zones/{num}/panel_name` | Writes a name to the panel; without `name`, the app's one ("Envoyer vers la centrale" button) |
| `POST /api/zones/{num}/type` | Zone type: `{"type": "interieure" \| "perimetrique" \| "temporisation"}` |
| `POST /api/zones/{num}/siren` | Siren sound of a zone: `{"mode": "continu" \| "intermittent" \| "muet"}` (continuous, pulsed, silent) |
| `GET /api/events?limit=100` | History (500 max); `zone_name` = current name of the zone concerned |
| `GET /api/debug/link` | Link verdict, in plain language |
| `GET /api/debug/frames?contains=…` | Latest raw frames exchanged |
| `GET /api/debug/zone/{num}` | Raw block of a zone as read from the panel |
| `GET /login` | Login page (the only page reachable without a session) |
| `POST /api/login` | `{"name", "password"}` → session cookie (401 if refused, 429 after too many failures) |
| `POST /api/logout` | Closes this device's session |
| `GET /api/me` | Logged-in account (`name`) and whether login is required (`auth_required`) |

As soon as an account exists, any other route answers **401** without a session (pages
redirect to `/login`). A write coming from another site answers **403**.

`kind` accepts `volumetrique` (motion), `ouverture` (opening contact), `autre` (other) or
an empty string. Writes answer **400** for an invalid value and **503** if the panel is not
connected or the zone has not been read yet (a few seconds after a reconnection). Every
zone write (`SetZone`) reads the zone first and only changes the requested field.

## Before going live

Authentication is in place (see [Accounts and login](#accounts-and-login)). Before putting
the server into service:

- **Create one account per person** and choose long passwords (10 characters minimum; a
  passphrase is ideal).
- **Do not forward port 8080 on the router.** Over plain HTTP, passwords and the session
  cookie travel in clear text on the network. For access from outside, use an **HTTPS**
  reverse proxy (Caddy, nginx…) in front of the server, or a VPN (WireGuard): the latter
  is the recommended choice.
- **Behind a reverse proxy**, the address seen by the server is the proxy's: the lockout
  after too many failures then applies to every access going through it.
- Keep `IPEOS_WEB_HOST=127.0.0.1` if only the server machine needs the page.
- **Pin the panel's address** (static DHCP lease on the router) and put it in
  `IPEOS_PANEL_IPS`: a device on the network can then neither impersonate the panel nor
  block its connection. Every refused attempt appears in the history.
- **Protocol limitation**, not fixable server-side: the panel's traffic is only protected
  by an XOR with a fixed, public key. Someone intercepting local network traffic can read
  and modify it; isolating the panel and the server on a dedicated network reduces this
  risk.

## With VS Code

```bash
code open-ipeos.code-workspace
```

1. Install the recommended extensions (VS Code offers them on opening).
2. `Ctrl+Shift+P` → **Tasks: Run Task** → "Créer le venv + installer les dépendances"
   (creates `.venv/` with the development dependencies).
3. Create the `.env` file (`cp .env.example .env`) with at least `IPEOS_CENTRAL_ID`.
4. `F5` → "Serveur IPEOS (http://localhost:8080)": runs `server.app` under the debugger
   (breakpoints in `ipeos/connector.py`, `server/app.py`…). The `.env` file is loaded
   automatically (also by the "Lancer le serveur IPEOS" task).
5. Tests (`tests/`) show up in the **Testing** tab (pytest).

## Mapping door/window contacts (silence the siren, arm)

Opening detectors report nothing while the panel is disarmed: an **armed test** is needed.
To do it without waking up the whole neighbourhood:

1. **Silence the siren** (🔇 button). The server reads the whole system configuration
   (`GetSys`), sets only `AlarmTime` to 0 and writes everything back (`SetSys`), without
   touching other settings. The original value is remembered to restore it (🔊 button).
2. **Arm** from the page, open each door / window: the zone goes into **ALARM** with its
   number → name it → **disarm** → repeat.
3. **Restore the siren** at the end.

Nothing is triggered automatically: these actions always start from a click.

## How it works

In normal operation the panel **does not listen**: **it calls** the server (the one set
in "IP serveur Appli"). The server therefore plays the role of the old cloud.
`ipeos/connector.py` listens on 18034, checks the announced Id, pairs the panel on each
(re)connection, keeps the link alive and continuously refreshes state and zones; the web
page reads this cache through the API. The protocol is described in
[docs/protocol.md](docs/protocol.md).

## Repository layout

```
ipeos/protocol.py       Meian protocol (encryption, frames, commands, decoding)
ipeos/connector.py      panel connector: permanent link + thread-safe state cache
server/app.py           FastAPI web API + serves the interface
server/config.py        configuration (IPEOS_* variables)
server/accounts.py      accounts and sessions + account management command
server/auth.py          password hashes, tokens, brute-force protection
server/name_sync.py     zone name synchronisation app -> panel
server/link_watch.py    panel link monitoring + webhook alert
server/notify.py        event push notifications (ntfy…)
server/db.py            SQLite database (zone names, history)
server/zones_seed.example.json  zone label template; copy to zones_seed.json
                        (not committed): zones added at startup if missing
web/index.html          responsive web interface (status, zones, history, settings)
web/login.html          login page
tests/                  tests (protocol, connector, database, accounts, API, sync, JavaScript)
tools/fake_panel.py     simulated panel, to develop and test without hardware
tools/                  one-off reverse-engineering and admin scripts
docs/protocol.md        the Meian / iAlarm protocol as implemented
docs/architecture.md    target architecture (French)
docs/screenshots/       screenshots used in this README
ruff.toml               static checks (dead code, undefined names)
```

## Contributing

Bug reports, compatibility reports for other panels and pull requests are welcome: see
[CONTRIBUTING.md](CONTRIBUTING.md).

## Disclaimer

Personal reverse-engineering project for interoperability with lawfully owned hardware
whose original service no longer exists. No sensitive data (Wi-Fi passwords, credentials)
must ever be committed.
