from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo


def rich_text_chunks(content: str, *, chunk_size: int = 2000) -> list[dict[str, Any]]:
    if not content:
        return []
    return [
        {"type": "text", "text": {"content": content[i : i + chunk_size]}}
        for i in range(0, len(content), chunk_size)
    ]


def rich_text(content: str) -> dict[str, Any]:
    if not content:
        return {"rich_text": []}
    return {"rich_text": rich_text_chunks(content)}


def title_prop(content: str) -> dict[str, Any]:
    return {
        "title": [{"type": "text", "text": {"content": content[:2000]}}],
    }


def email_prop(value: str) -> dict[str, Any]:
    return {"email": value or None}


def select_prop(value: str) -> dict[str, Any]:
    return {"select": {"name": value}}


def status_prop(value: str) -> dict[str, Any]:
    return {"status": {"name": value}}


def relation_prop(page_ids: list[str]) -> dict[str, Any]:
    return {"relation": [{"id": pid} for pid in page_ids]}


def _to_local(dt: datetime, timezone: str) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(ZoneInfo(timezone))
    return dt.replace(tzinfo=ZoneInfo(timezone))


def date_prop_shanghai(
    dt: datetime,
    timezone: str = "Asia/Shanghai",
    *,
    end_dt: datetime | None = None,
) -> dict[str, Any]:
    """Notion date with start/end + timezone (Shanghai display)."""
    start = _to_local(dt, timezone)
    payload: dict[str, Any] = {
        "start": start.strftime("%Y-%m-%dT%H:%M:%S"),
        "time_zone": timezone,
    }
    if end_dt is not None:
        end = _to_local(end_dt, timezone)
        payload["end"] = end.strftime("%Y-%m-%dT%H:%M:%S")
    return {"date": payload}


def date_range_from_start(
    start: datetime,
    *,
    window_minutes: int,
    timezone: str = "Asia/Shanghai",
) -> dict[str, Any]:
    end = start + timedelta(minutes=window_minutes)
    return date_prop_shanghai(start, timezone, end_dt=end)


def build_property(
    prop_type: str,
    value: Any,
    *,
    display_timezone: str = "Asia/Shanghai",
) -> dict[str, Any]:
    if value is None:
        return {}
    if prop_type == "title":
        return title_prop(str(value))
    if prop_type == "rich_text":
        return rich_text(str(value))
    if prop_type == "email":
        return email_prop(str(value))
    if prop_type == "select":
        return select_prop(str(value))
    if prop_type == "status":
        return status_prop(str(value))
    if prop_type == "relation":
        ids = value if isinstance(value, list) else [value]
        return relation_prop([i for i in ids if i])
    if prop_type == "date":
        if isinstance(value, tuple) and len(value) == 2:
            start, end = value
            return date_prop_shanghai(start, display_timezone, end_dt=end)
        if isinstance(value, datetime):
            return date_prop_shanghai(value, display_timezone)
        return date_prop_shanghai(datetime.fromisoformat(str(value)), display_timezone)
    if prop_type == "number":
        return {"number": value}
    if prop_type == "checkbox":
        return {"checkbox": bool(value)}
    return rich_text(str(value))
