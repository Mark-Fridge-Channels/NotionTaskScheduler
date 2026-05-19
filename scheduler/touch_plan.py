from __future__ import annotations

from itertools import product
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from scheduler.model import ScheduleConfig


def parse_touch_windows_from_schedule(sched: dict) -> list[list[int]]:
    if "touch_windows" in sched:
        return [list(map(int, w)) for w in sched["touch_windows"]]
    offsets = list(map(int, sched.get("touch_offsets", [0, 2, 6])))
    return [[o] for o in offsets]


def iter_touch_combos(config: ScheduleConfig) -> Iterator[tuple[int, ...]]:  # noqa: F821
    for combo in product(*config.touch_windows):
        yield combo


def is_flexible_schedule(config: ScheduleConfig) -> bool:  # noqa: F821
    return any(len(w) > 1 for w in config.touch_windows)


def combo_key(combo: tuple[int, ...]) -> str:
    return "-".join(str(o) for o in combo)
