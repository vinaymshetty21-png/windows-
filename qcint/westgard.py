"""Westgard multirule QC evaluation (pure functions, no I/O).

z-scores are (value - mean) / SD for the control's target. A rule is either
configured as 'reject' (run is out of control) or 'warning' (investigate).
"""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_RULES: dict[str, str] = {
    "1_2s": "warning",
    "1_3s": "reject",
    "2_2s": "reject",
    "R_4s": "reject",
    "4_1s": "reject",
    "10_x": "reject",
}

RULE_DESCRIPTIONS = {
    "1_2s": "One control beyond ±2 SD (warning)",
    "1_3s": "One control beyond ±3 SD",
    "2_2s": "Two consecutive controls beyond the same ±2 SD limit (same level or across levels)",
    "R_4s": "Range between two controls in a run exceeds 4 SD (one above +2 SD, one below -2 SD)",
    "4_1s": "Four consecutive controls beyond the same ±1 SD limit",
    "10_x": "Ten consecutive controls on the same side of the mean",
}

_EPS = 1e-9


@dataclass
class Point:
    z: float
    level: int


def _beyond(z: float, k: float) -> int:
    """+1 if z > k, -1 if z < -k, else 0."""
    if z > k + _EPS:
        return 1
    if z < -k - _EPS:
        return -1
    return 0


def _streak_same_side(series: list[Point], n: int, k: float) -> bool:
    """Last n points all beyond +k, or all beyond -k."""
    if len(series) < n:
        return False
    sides = [_beyond(p.z, k) for p in series[-n:]]
    return sides[0] != 0 and all(s == sides[0] for s in sides)


def evaluate(
    new: Point,
    level_history: list[Point],
    cross_history: list[Point],
    run_others: list[Point],
    rules: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return {rule: 'warning'|'reject'} for rules violated by `new`.

    level_history  earlier points, same control level, chronological
    cross_history  earlier points of all levels of this analyte, chronological
    run_others     latest points from the *other* levels measured in the same run
    """
    rules = DEFAULT_RULES if rules is None else rules   # {} means every rule is off
    found: dict[str, str] = {}

    def hit(name: str) -> None:
        if name in rules and rules[name] in ("warning", "reject"):
            found[name] = rules[name]

    side = _beyond(new.z, 2)
    if side != 0:
        hit("1_2s")
    if abs(new.z) > 3 + _EPS:
        hit("1_3s")

    # 2_2s: with the previous point on this level, or with a same-run point on another level
    if side != 0:
        if level_history and _beyond(level_history[-1].z, 2) == side:
            hit("2_2s")
        if any(_beyond(o.z, 2) == side for o in run_others):
            hit("2_2s")

    # R_4s: opposite sides of ±2 SD within a run
    if side != 0 and any(_beyond(o.z, 2) == -side for o in run_others):
        hit("R_4s")

    # 4_1s / 10_x: evaluated on this level and across levels
    for series in (level_history + [new], cross_history + [new]):
        if _streak_same_side(series, 4, 1):
            hit("4_1s")
        if len(series) >= 10 and (
            all(p.z > 0 for p in series[-10:]) or all(p.z < 0 for p in series[-10:])
        ):
            hit("10_x")

    return found


def overall_status(violations: dict[str, str]) -> str:
    if any(v == "reject" for v in violations.values()):
        return "rejected"
    if violations:
        return "warning"
    return "accepted"
