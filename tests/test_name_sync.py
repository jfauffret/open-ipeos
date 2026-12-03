"""Tests de la logique de synchronisation des noms (sans HTTP ni centrale)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.name_sync import DIFFERS, NONE, SYNCED, SYNCING, UNKNOWN, WRITE_TIMEOUT_S, NameSync  # noqa: E402,E501

ZONE = {'_raw': '<Type>TYP,IN|3</Type><Name>STR,16|ancien</Name>', 'panel_name': 'ancien'}


class FakePanel:
    def __init__(self, online=True):
        self.online, self.writes = online, []

    def set_zone_config(self, num, name=None):
        if self.online:
            self.writes.append((num, name))
        return self.online


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_status_cases():
    sync = NameSync(FakePanel())
    assert sync.status(1, '', ZONE) == NONE
    assert sync.status(1, 'Salon', {}) == UNKNOWN            # zone jamais relue
    assert sync.status(1, 'ancien', ZONE) == SYNCED
    assert sync.status(1, 'Salon', ZONE) == DIFFERS


def test_push_then_syncing_until_readback_or_timeout():
    clock = Clock()
    panel = FakePanel()
    sync = NameSync(panel, clock=clock)
    assert sync.push(1, 'Salon', ZONE) == {'status': 'sent', 'name': 'Salon', 'truncated': False}
    assert panel.writes == [(1, 'Salon')]
    assert sync.status(1, 'Salon', ZONE) == SYNCING
    clock.t = WRITE_TIMEOUT_S + 1                             # jamais relu : écriture perdue
    assert sync.status(1, 'Salon', ZONE) == DIFFERS
    sync.push(1, 'Salon', ZONE)
    assert sync.status(1, 'Salon', {**ZONE, 'panel_name': 'Salon'}) == SYNCED


def test_push_unchanged_offline_truncated_and_invalid():
    assert NameSync(FakePanel()).push(1, ' ancien ', ZONE)['status'] == 'unchanged'
    assert NameSync(FakePanel(online=False)).push(1, 'Salon', ZONE)['status'] == 'offline'
    long = NameSync(FakePanel()).push(1, 'Fenetre salon - droite', ZONE)
    assert long == {'status': 'sent', 'name': 'Fenetre salon', 'truncated': True}
    with pytest.raises(ValueError):
        NameSync(FakePanel()).push(1, 'a<b', ZONE)
