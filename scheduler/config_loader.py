from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml

from scheduler.model import AccountCapacity, ScheduleConfig
from scheduler.touch_plan import parse_touch_windows_from_schedule


@dataclass
class CalendarConfig:
    send_on_weekends: bool = True
    start_date: date = field(default_factory=lambda: date.today())


def load_yaml_config(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def parse_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def parse_time(value: str) -> time:
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"Invalid time: {value}")


def build_schedule_config(raw: dict[str, Any]) -> ScheduleConfig:
    sched = raw.get("schedule", {})
    accounts_raw = raw.get("accounts", [])
    calendar = raw.get("calendar", {})
    cc_raw = raw.get("cc_rules", {}) or {}

    accounts: list[AccountCapacity] = []
    for item in accounts_raw:
        accounts.append(
            AccountCapacity(
                account_id=str(item["id"]),
                daily_capacity=int(item["daily_capacity"]),
            )
        )

    per_day_overrides: dict[tuple[str, int], int] = {}
    for row in raw.get("per_day_capacity", []) or []:
        per_day_overrides[(str(row["account_id"]), int(row["day"]))] = int(row["capacity"])

    start = parse_date(calendar.get("start_date", date.today().isoformat()))
    send_time = parse_time(calendar.get("send_time", "09:00:00"))
    data = raw.get("data", {}) or {}

    touch_windows = parse_touch_windows_from_schedule(sched)

    return ScheduleConfig(
        total_companies=int(sched.get("total_companies", 4030)),
        touch_windows=touch_windows,
        cc_enabled=bool(raw.get("cc_enabled", False)),
        cc_rules={int(k): list(v or []) for k, v in cc_raw.items()}
        if cc_raw
        else {1: [], 2: ["contact_b"], 3: ["contact_a"]},
        accounts=accounts,
        per_day_overrides=per_day_overrides,
        send_on_weekends=bool(calendar.get("send_on_weekends", True)),
        start_date=start,
        send_time_of_day=send_time,
        email_templates=dict(raw.get("email_templates", {}) or {}),
        companies_file=data.get("companies_file"),
        horizon_search_extra_days=int(sched.get("horizon_search_extra_days", 30)),
        solver_timeout_seconds=float(sched.get("solver_timeout_seconds", 120)),
        solver_workers=int(sched.get("solver_workers", 8)),
    )


def day_to_calendar(
    day_index: int,
    start: date,
    send_on_weekends: bool,
) -> date:
    """Map 1-based schedule day index to calendar date."""
    if send_on_weekends:
        return start + timedelta(days=day_index - 1)

    current = start
    counted = 1
    while counted < day_index:
        current += timedelta(days=1)
        if current.weekday() < 5:
            counted += 1
    return current


def generate_sample_accounts(
    count: int = 47,
    min_cap: int = 5,
    max_cap: int = 8,
    seed: int = 42,
) -> list[dict[str, Any]]:
    import random

    rng = random.Random(seed)
    return [
        {
            "id": f"email_{i:02d}",
            "daily_capacity": rng.randint(min_cap, max_cap),
        }
        for i in range(1, count + 1)
    ]
