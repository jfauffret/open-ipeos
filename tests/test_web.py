"""Tests de l'interface web (web/*.html) sans navigateur, via le moteur JS quickjs.

- syntaxe de chaque <script> inline de chaque page (une faute de frappe la casse) ;
- rendu de l'état de synchronisation des noms (syncLine), y compris l'échappement HTML.
Lancer :  python -m pytest tests/   (nécessite quickjs, cf requirements-dev.txt)
"""
import json
import os
import re

import pytest

quickjs = pytest.importorskip('quickjs')

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'web')
PAGES = sorted(f for f in os.listdir(WEB) if f.endswith('.html'))


def _scripts(page='index.html'):
    with open(os.path.join(WEB, page), encoding='utf-8') as f:
        return re.findall(r'<script>(.*?)</script>', f.read(), re.S)


def _top_level(src, name):
    """Source d'une déclaration de premier niveau (`const name` ou `function name`)."""
    m = re.search(r'^(?:const|function) %s\b.*?(?=^(?:const|let|function|async|//|\$|\())'
                  % name, src, re.S | re.M)
    assert m, name
    return m.group(0)


@pytest.mark.parametrize('page', PAGES)
def test_inline_scripts_compile(page):
    scripts = _scripts(page)
    assert scripts
    for src in scripts:
        # Compiler sans exécuter : le DOM n'existe pas ici.
        quickjs.Context().eval('new Function(%s)' % json.dumps(src))


@pytest.fixture
def sync_line():
    src = _scripts()[0]
    ctx = quickjs.Context()
    ctx.eval('\n'.join(_top_level(src, n) for n in
                       ('ESC_MAP', 'esc', 'PANEL_NAME_MAX', 'normName', 'syncLine')))
    ctx.eval('var lastState = {connected: true};')
    return lambda zone, connected=True: ctx.eval(
        'lastState.connected = %s; syncLine(%s)' % (json.dumps(connected), json.dumps(zone)))


@pytest.mark.parametrize('zone, expected', [
    ({'name': 'Salon', 'name_sync': 'synced', 'panel_name_target': 'Salon'}, '✓ centrale'),
    ({'name': 'Salon', 'name_sync': 'syncing', 'panel_name_target': 'Salon'}, 'écriture'),
    ({'name': 'Fenetre salon - droite', 'name_sync': 'synced',
      'panel_name_target': 'Fenetre salon'}, '16 caractères max : « Fenetre salon »'),
    ({'num': 3, 'name': 'Salon', 'name_sync': 'differs', 'panel_name': 'ancien',
      'panel_name_target': 'Salon'}, 'Envoyer vers la centrale'),
])
def test_sync_line_states(sync_line, zone, expected):
    assert expected in sync_line(zone)


def test_sync_line_empty_and_offline(sync_line):
    assert sync_line({'name': '', 'name_sync': 'none', 'panel_name_target': ''}) == ''
    offline = sync_line({'num': 3, 'name': 'Salon', 'name_sync': 'differs',
                         'panel_name': 'ancien', 'panel_name_target': 'Salon'}, connected=False)
    assert 'à synchroniser' in offline and 'Envoyer' not in offline


def test_sync_line_escapes_panel_name(sync_line):
    out = sync_line({'num': 3, 'name': 'Salon', 'name_sync': 'differs',
                     'panel_name': '<img src=x onerror=alert(1)>', 'panel_name_target': 'Salon'})
    assert '<img' not in out and '&lt;img' in out


def test_unknown_zone_flag_is_escaped():                                 # V9
    src = _scripts()[0]
    ctx = quickjs.Context()
    ctx.eval('\n'.join(_top_level(src, n) for n in ('ESC_MAP', 'esc', 'badge')))
    out = ctx.eval("badge('<img src=x onerror=alert(1)>')")
    assert '<img' not in out and '&lt;img' in out


def test_history_zone_label():
    src = _scripts()[0]
    ctx = quickjs.Context()
    ctx.eval('\n'.join(_top_level(src, n) for n in ('ESC_MAP', 'esc', 'evtZone')))
    zone = lambda e: ctx.eval('evtZone(%s)' % json.dumps(e))
    assert zone({'zone': '3', 'zone_name': 'Salon'}) == 'Z3<span class="zn"> Salon</span>'
    assert zone({'zone': '009', 'zone_name': ''}) == 'Z9'
    assert zone({'zone': '00'}) == '' and zone({'zone': ''}) == '' and zone({}) == ''
    assert '&lt;b&gt;' in zone({'zone': '2', 'zone_name': '<b>x</b>'})
