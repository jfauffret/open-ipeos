# Contributing to open-ipeos

🇬🇧 English below · 🇫🇷 [Version française plus bas](#contribuer-à-open-ipeos)

Thanks for your interest! This project keeps orphaned Atlantic'S IPEOS (and possibly other
Meian / iAlarm) alarm panels alive after their cloud shut down. Every report helps,
especially from people with a different panel model.

## Ways to help

- **Compatibility report**: you tried open-ipeos (or the fake panel) with your own panel?
  Open an issue with the *Compatibility report* template, even if it did not work.
- **Bug report**: use the *Bug report* template. Include `/api/debug/link` output and,
  if relevant, frames from `/api/debug/frames`.
- **Code, docs, translations**: pull requests are welcome. The web interface, log
  messages and code comments are in French for now: English translations are welcome.

## ⚠️ Never post personal data

Before pasting logs or frames, **remove or mask**: your panel Id (`IPEOS_CENTRAL_ID`,
also inside `<Id>` of pairing frames), IP addresses, Wi-Fi names, zone names that
identify people, ntfy topics, SMS keys, passwords. Replace them with `XXXX`.

## Development setup

No panel needed: `tools/fake_panel.py` simulates one with fictional zones.

```bash
git clone https://github.com/<you>/open-ipeos.git    # your fork
cd open-ipeos
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

# terminal 1: the server
IPEOS_CENTRAL_ID=DEMO000001 IPEOS_DB=/tmp/demo.db .venv/bin/python -m server.app
# terminal 2: the simulated panel
.venv/bin/python tools/fake_panel.py
```

Open http://localhost:8080: the page shows "Connectée" and 8 demo zones.

## Pull requests

1. **Fork** the repository, create a branch from `main`.
2. Keep changes focused: one topic per pull request.
3. Run the same checks as CI before pushing:
   ```bash
   .venv/bin/ruff check ipeos server tests tools
   .venv/bin/python -m pytest -q tests
   ```
4. Add or update tests when you change behaviour (`tests/` needs no hardware).
5. Open the pull request against `main` and describe what you tested, **on which panel**
   (model, firmware `DevVersion` if known) or with the fake panel.

`main` is protected: every change goes through a pull request with green CI, and the
maintainer merges. For a first contribution, GitHub asks the maintainer to approve the
CI run: that is normal.

## Protocol work

The protocol is documented in [docs/protocol.md](docs/protocol.md). Golden rules learned
on the real panel:

- **Read before write**: `SetSys` and `SetZone` rewrite every field verbatim from the last
  read and only change the requested one. Never invent a field or a token.
- **Never poll writes or rare commands** (temperature, etc.) in a loop.
- A new zone type token or command is only added once **observed on a real panel**.

---

# Contribuer à open-ipeos

Merci de votre intérêt ! Ce projet fait revivre les centrales Atlantic'S IPEOS (et peut-être
d'autres centrales Meian / iAlarm) orphelines de leur cloud. Chaque retour compte, surtout
venant d'un autre modèle de centrale.

## Comment aider

- **Rapport de compatibilité** : vous avez essayé open-ipeos avec votre centrale ? Ouvrez
  une issue avec le modèle *Compatibility report*, même si ça n'a pas marché.
- **Bug** : modèle *Bug report*, avec la sortie de `/api/debug/link` et, si utile, des
  trames de `/api/debug/frames`.
- **Code, docs, traductions** : les pull requests sont bienvenues.

## ⚠️ Jamais de données personnelles

Avant de coller des logs ou des trames, **masquez** : l'Id de la centrale
(`IPEOS_CENTRAL_ID`, aussi dans `<Id>` des trames d'appairage), les adresses IP, les noms
de Wi-Fi, les noms de zones qui identifient des personnes, les sujets ntfy, les clés SMS,
les mots de passe. Remplacez-les par `XXXX`.

## Environnement de développement

Pas besoin de centrale : `tools/fake_panel.py` en simule une avec des zones fictives (voir
les commandes ci-dessus, section *Development setup*).

## Pull requests

1. **Forkez** le dépôt et créez une branche depuis `main`.
2. Un sujet par pull request.
3. Lancez `ruff` et `pytest` comme la CI (commandes ci-dessus).
4. Ajoutez ou mettez à jour les tests si le comportement change.
5. Ouvrez la PR vers `main` en précisant ce qui a été testé, **sur quelle centrale**
   (modèle, `DevVersion` si connu) ou avec la centrale simulée.

`main` est protégée : tout passe par une pull request avec la CI au vert, et c'est le
mainteneur qui fusionne.
