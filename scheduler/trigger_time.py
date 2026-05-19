from __future__ import annotations

import random
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from scheduler.notion.config import NotionConfig, UtcTimeWindow


def _parse_hm(s: str) -> time:
    parts = s.strip().split(":")
    return time(int(parts[0]), int(parts[1]))


def _window_bounds(day: date, window: UtcTimeWindow, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start_t = _parse_hm(window.start)
    end_t = _parse_hm(window.end)
    start = datetime.combine(day, start_t, tzinfo=tz)
    end = datetime.combine(day, end_t, tzinfo=tz)
    if end <= start:
        end += timedelta(days=1)
    return start, end


def pick_utc_window(day: date, config: NotionConfig) -> UtcTimeWindow:
    wd = day.weekday()
    if wd < 5:
        return config.weekday_utc_window
    return config.weekend_utc_window


def assign_trigger_times_utc(
    tasks: list[dict],
    config: NotionConfig,
    *,
    seed: int = 42,
) -> list[dict]:
    """
    Assign Trigger Time in UTC within weekday/weekend windows.
    Enforce max_sends_per_minute across all accounts; store Shanghai display string.
    """
    rng = random.Random(seed)
    utc = ZoneInfo(config.schedule_timezone)
    shanghai = ZoneInfo(config.display_timezone)
    cap = config.max_sends_per_minute

    by_day: dict[date, list[dict]] = defaultdict(list)
    for t in tasks:
        d = date.fromisoformat(t["send_date"])
        by_day[d].append(t)

    for day, day_tasks in sorted(by_day.items()):
        window = pick_utc_window(day, config)
        w_start, w_end = _window_bounds(day, window, utc)
        total_seconds = int((w_end - w_start).total_seconds())
        if total_seconds <= 0:
            raise ValueError(f"Empty UTC window on {day}")

        minute_counts: dict[datetime, int] = defaultdict(int)
        # Spread tasks across minutes with cap
        slots: list[datetime] = []
        for _ in day_tasks:
            placed = False
            for _attempt in range(5000):
                offset = rng.randint(0, max(total_seconds - 1, 0))
                candidate = w_start + timedelta(seconds=offset)
                # truncate to minute bucket
                bucket = candidate.replace(second=0, microsecond=0)
                if minute_counts[bucket] < cap:
                    minute_counts[bucket] += 1
                    # random second within minute
                    sec = rng.randint(0, 59)
                    final = bucket + timedelta(seconds=sec)
                    if final < w_start:
                        final = w_start
                    if final >= w_end:
                        final = w_end - timedelta(seconds=1)
                    slots.append(final)
                    placed = True
                    break
            if not placed:
                # fallback: scan minutes in order
                t_cursor = w_start
                while t_cursor < w_end:
                    bucket = t_cursor.replace(second=0, microsecond=0)
                    if minute_counts[bucket] < cap:
                        minute_counts[bucket] += 1
                        slots.append(bucket + timedelta(seconds=rng.randint(0, 59)))
                        placed = True
                        break
                    t_cursor += timedelta(minutes=1)
                if not placed:
                    raise RuntimeError(f"Cannot place task on {day}; raise cap or widen window")

        rng.shuffle(slots)
        for task, trigger_utc in zip(day_tasks, slots):
            task["trigger_time_utc"] = trigger_utc.isoformat()
            sh = trigger_utc.astimezone(shanghai)
            task["trigger_time_shanghai"] = sh.strftime("%Y-%m-%d %H:%M:%S")
            task["发信时间"] = task["trigger_time_shanghai"]

    return tasks
