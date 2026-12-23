"""Metering standards: which loudness and phase values are good, borderline or bad."""

import json
import logging
from dataclasses import dataclass, fields
from enum import Enum
from pathlib import Path

log = logging.getLogger(__name__)

NO_SIGNAL_LUFS = -60.0


class Zone(Enum):
    NO_SIGNAL = "no signal"
    GOOD = "good"
    WARNING = "warning"
    BAD = "bad"


@dataclass(frozen=True)
class MeteringStandard:
    name: str
    lufs_target: float
    lufs_tolerance: float = 2.0     # good: target ± tolerance
    lufs_warning: float = 3.0       # borderline: this much beyond good
    corr_warning: float = 0.3       # phase correlation below this is borderline
    corr_critical: float = 0.0      # phase correlation below this is bad
    description: str = ""

    def lufs_zone(self, lufs: float) -> Zone:
        if lufs <= NO_SIGNAL_LUFS:
            return Zone.NO_SIGNAL
        good_min = self.lufs_target - self.lufs_tolerance
        good_max = self.lufs_target + self.lufs_tolerance
        if good_min <= lufs <= good_max:
            return Zone.GOOD
        if good_min - self.lufs_warning <= lufs <= good_max + self.lufs_warning:
            return Zone.WARNING
        return Zone.BAD

    def corr_zone(self, corr: float) -> Zone:
        if corr >= self.corr_warning:
            return Zone.GOOD
        return Zone.WARNING if corr >= self.corr_critical else Zone.BAD


FALLBACK = MeteringStandard("EBU R128", -23.0, description="European broadcast standard")


def load_standards(path: Path) -> dict[str, MeteringStandard]:
    """Read standards.json. Never empty: without a usable file only EBU R128 is offered."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        known = {f.name for f in fields(MeteringStandard)} - {"name"}
        standards = {name: MeteringStandard(name=name, **{k: v for k, v in values.items() if k in known})
                     for name, values in data.items()}
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        log.error("Could not load metering standards: %s", exc)
        standards = {}
    return standards or {FALLBACK.name: FALLBACK}


def pick_standard(standards: dict[str, MeteringStandard], name: str) -> MeteringStandard:
    """The named standard, or the first one if a saved name no longer exists."""
    return standards.get(name) or next(iter(standards.values()))
