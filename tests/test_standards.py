import json
from pathlib import Path

import pytest

from loudstream_core.standards import FALLBACK, MeteringStandard, Zone, load_standards, pick_standard

SHIPPED = Path(__file__).parents[1] / "src/customization/metering_standards/standards.json"


@pytest.mark.parametrize("lufs, zone", [
    (-70, Zone.NO_SIGNAL), (-60, Zone.NO_SIGNAL), (-59.9, Zone.BAD), (-28.1, Zone.BAD), (-28, Zone.WARNING),
    (-25.1, Zone.WARNING), (-25, Zone.GOOD), (-23, Zone.GOOD), (-21, Zone.GOOD), (-20.9, Zone.WARNING),
    (-18, Zone.WARNING), (-17.9, Zone.BAD)])
def test_loudness_zones(lufs, zone):
    assert MeteringStandard("R128", -23).lufs_zone(lufs) is zone


@pytest.mark.parametrize("corr, zone", [
    (1, Zone.GOOD), (0.3, Zone.GOOD), (0.29, Zone.WARNING), (0, Zone.WARNING), (-0.01, Zone.BAD)])
def test_phase_zones(corr, zone):
    assert MeteringStandard("R128", -23).corr_zone(corr) is zone


def test_shipped_file_loads_completely():
    standards = load_standards(SHIPPED)
    assert list(standards) == list(json.loads(SHIPPED.read_text(encoding="utf-8")))
    assert standards["EBU R128"].lufs_target == -23
    assert all(s.description for s in standards.values())


@pytest.mark.parametrize("content", [None, "", "[]", "{}", '{"X": 5}', '{"X": {"description": "no target"}}'])
def test_unusable_file_falls_back(tmp_path, content):
    path = tmp_path / "standards.json"
    if content is not None:
        path.write_text(content)
    assert load_standards(path) == {"EBU R128": FALLBACK}


def test_unknown_fields_are_ignored(tmp_path):
    path = tmp_path / "standards.json"
    path.write_text('{"Mine": {"lufs_target": -16, "note": "x"}}')
    assert load_standards(path)["Mine"].lufs_target == -16


def test_a_saved_name_that_no_longer_exists():
    standards = load_standards(SHIPPED)
    assert pick_standard(standards, "AES71").name == next(iter(standards))
