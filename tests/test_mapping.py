import tomllib
from pathlib import Path

import pytest

from clickbridge import protocol as p
from clickbridge.mapping import DEFAULT_MAPPING, MappingError, PodMerger, load_mapping, parse_mapping

ROOT = Path(__file__).resolve().parents[1]
PRESS, RELEASE = 1, 0


def edge(button, pressed=True):
    return [p.Edge(button, pressed)]


def test_shipped_mapping_toml_matches_defaults():
    assert load_mapping(ROOT / "mapping.toml") == DEFAULT_MAPPING
    assert DEFAULT_MAPPING["Z"] == (0x16,)  # menu


def test_missing_file_uses_defaults(tmp_path):
    assert load_mapping(tmp_path / "nope.toml") == DEFAULT_MAPPING


def test_parse_names_numbers_lists_and_empty():
    m = parse_mapping(tomllib.loads('[buttons]\nZ = "home"\nA = [0x14, "shift_up"]\nB = []\nY = "0x40"'))
    assert m["Z"] == (0x17,)
    assert m["A"] == (0x14, 0x01)
    assert m["B"] == ()
    assert m["Y"] == (0x40,)
    assert m["up"] == DEFAULT_MAPPING["up"]  # unlisted keeps default


@pytest.mark.parametrize("doc", [
    '[buttons]\nX = "menu"',           # unknown Click button
    '[buttons]\nZ = "teleport"',       # unknown OBC name
    '[buttons]\nZ = 300',              # out of range
    '[buttons]\nZ = true',
])
def test_parse_errors(doc):
    with pytest.raises(MappingError):
        parse_mapping(tomllib.loads(doc))


def test_bad_toml_file(tmp_path):
    f = tmp_path / "m.toml"
    f.write_text("[buttons\n")
    with pytest.raises(MappingError):
        load_mapping(f)


def test_mirrored_press_sent_once():
    m = PodMerger(DEFAULT_MAPPING)
    # right pod reports, then the left pod relays the same press
    assert m.apply("right", edge("shift_right")) == [(0x01, PRESS)]
    assert m.apply("left", edge("shift_right")) == []
    assert m.apply("left", edge("shift_right", False)) == []      # still held per right pod
    assert m.apply("right", edge("shift_right", False)) == [(0x01, RELEASE)]


def test_relay_only_press_still_works():
    # right pod down: its buttons still arrive through the left pod
    m = PodMerger(DEFAULT_MAPPING)
    assert m.apply("left", edge("B")) == [(0x15, PRESS)]
    assert m.apply("left", edge("B", False)) == [(0x15, RELEASE)]


def test_pod_lost_releases_its_buttons_only():
    m = PodMerger(DEFAULT_MAPPING)
    m.apply("left", edge("shift_left"))
    m.apply("right", edge("A"))
    m.apply("left", edge("A"))
    assert m.pod_lost("right") == []                   # A still held via left
    assert m.pod_lost("left") == [(0x02, RELEASE), (0x14, RELEASE)]
    assert m.pod_lost("left") == []


def test_two_buttons_same_id_and_multi_id():
    mapping = dict(DEFAULT_MAPPING, A=(0x14, 0x01), shift_right=(0x01,))
    m = PodMerger(mapping)
    assert m.apply("right", edge("A")) == [(0x01, PRESS), (0x14, PRESS)]
    assert m.apply("right", edge("shift_right")) == []          # 0x01 already down
    assert m.apply("right", edge("A", False)) == [(0x14, RELEASE)]
    assert m.apply("right", edge("shift_right", False)) == [(0x01, RELEASE)]


def test_release_listed_before_press():
    m = PodMerger(DEFAULT_MAPPING)
    m.apply("left", edge("up"))
    out = m.apply("left", [p.Edge("up", False), p.Edge("down", True)])
    assert out == [(0x10, RELEASE), (0x11, PRESS)]


def test_unmapped_button_ignored():
    m = PodMerger(dict(DEFAULT_MAPPING, Z=()))
    assert m.apply("right", edge("Z")) == []
    assert m.apply("right", edge("bit_0x2000")) == []
