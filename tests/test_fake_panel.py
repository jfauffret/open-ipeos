"""La centrale simulée (tools/fake_panel.py) répond dans les formats que le serveur décode."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tools'))

from ipeos import protocol as P  # noqa: E402
from fake_panel import FakePanel, raw_frame  # noqa: E402


def test_frames_round_trip():
    frames, rest = P.parse_frames(raw_frame(b'@naP', '<a/>') + raw_frame(b'@alA', '<b/>')
                                  + raw_frame(b'@ieM', '<c/>', 42))
    assert [(m, x) for m, x, _ in frames] == [('@naP', '<a/>'), ('@alA', '<b/>'), ('@ieM', '<c/>')]
    assert rest == b'' and frames[2][2][8:12] == b'0042'


def test_status_zones_and_sys_are_decodable():
    panel = FakePanel()
    assert P.typ_label('DevStatus', panel.answer(P.GET_STATUS)) == 'DISARM'
    panel.answer(P.set_status('STAY'))
    assert P.typ_label('DevStatus', panel.answer(P.GET_STATUS)) == 'STAY'
    states = P.parse_byway(panel.answer(P.host_get('GetByWay', 0)))
    assert len(states) == 10 and states[1] == 1
    page = panel.answer(P.host_get('GetZone', 0))
    zones = P.parse_zone(page)
    assert sorted(zones) == [1, 2] and zones[1]['name'] == 'Entrée'
    assert P.next_page_offset(page, len(zones)) == 2
    fields = P.parse_sys(panel.answer(P.GET_SYS))
    panel.answer(P.set_sys(fields, {'AlarmTime': 0}))
    assert P.sys_value(P.parse_sys(panel.answer(P.GET_SYS))['AlarmTime']) == 0
    assert P.parse_temperature(panel.answer(P.GET_TEMPERATURE))[0]['value'] == '20.5'


def test_set_zone_uses_zero_based_pos():
    panel = FakePanel()
    raw = P.parse_zone(panel.answer(P.host_get('GetZone', 2)))[3]['raw']
    panel.answer(P.set_zone_config(3, raw, voice_mode='muet', name='Bureau'))
    zone = P.parse_zone(panel.answer(P.host_get('GetZone', 2)))[3]
    assert zone['voice_mode'] == 'muet' and zone['name'] == 'Bureau'
