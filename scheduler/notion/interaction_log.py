from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from notion_client import APIResponseError, Client
from notion_client.errors import RequestTimeoutError

from scheduler.notion.api_compat import get_data_source_schema
from scheduler.notion.config import NotionConfig
from scheduler.notion.properties import build_property, date_range_from_start
from scheduler.notion.push_state import (
    load_push_state,
    save_push_state,
    task_push_key,
)


def _prop_type_map(client: Client, database_id: str) -> dict[str, str]:
    ds = get_data_source_schema(client, database_id)
    return {n: m.get("type", "rich_text") for n, m in ds.get("properties", {}).items()}


def _set_prop(
    props: dict[str, Any],
    prop_types: dict[str, str],
    name: str,
    value: Any,
    *,
    display_timezone: str,
) -> None:
    if name not in prop_types or value is None:
        return
    props[name] = build_property(
        prop_types[name], value, display_timezone=display_timezone
    )


def build_log_title(task: dict[str, Any]) -> str:
    company = task.get("company_name") or task.get("company_id", "")
    touch = int(task.get("touch_number", 1))
    subject = (task.get("subject") or "").strip()
    if subject:
        return subject[:2000]
    return f"{company} - Email Touch {touch}/3"


def resolve_trigger_datetime(
    task: dict[str, Any], config: NotionConfig
) -> datetime | None:
    trigger_dt = task.get("trigger_time_utc_dt")
    if trigger_dt is None and task.get("trigger_time_utc"):
        trigger_dt = datetime.fromisoformat(str(task["trigger_time_utc"]))
    if trigger_dt is None and task.get("trigger_time_shanghai"):
        try:
            trigger_dt = datetime.strptime(
                task["trigger_time_shanghai"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=ZoneInfo(config.display_timezone))
        except ValueError:
            return None
    if trigger_dt and trigger_dt.tzinfo is None:
        trigger_dt = trigger_dt.replace(tzinfo=ZoneInfo(config.schedule_timezone))
    return trigger_dt


def build_log_properties(
    task: dict[str, Any],
    config: NotionConfig,
    prop_types: dict[str, str],
) -> dict[str, Any]:
    f = config.fields
    touch = int(task["touch_number"])
    current, target = config.status_by_touch.get(touch, ("0 letters", "1 letters"))
    tz = config.display_timezone

    title = build_log_title(task)
    trigger_dt = resolve_trigger_datetime(task, config)
    sender = (task.get("sender_email") or "").strip()

    props: dict[str, Any] = {}

    _set_prop(props, prop_types, f.log_title, title, display_timezone=tz)
    _set_prop(props, prop_types, f.platform, config.platform_value, display_timezone=tz)
    _set_prop(props, prop_types, f.action, config.action_value, display_timezone=tz)
    _set_prop(props, prop_types, f.who, config.who_value, display_timezone=tz)
    _set_prop(
        props, prop_types, f.outreach_status, config.outreach_status_value, display_timezone=tz
    )
    _set_prop(props, prop_types, f.in_n_out, config.in_n_out_value, display_timezone=tz)
    _set_prop(props, prop_types, f.fc_account, sender, display_timezone=tz)
    _set_prop(props, prop_types, f.cc, task.get("cc", ""), display_timezone=tz)
    _set_prop(props, prop_types, f.owner, task.get("owner"), display_timezone=tz)

    if f.trigger_time in prop_types and trigger_dt:
        local_start = trigger_dt.astimezone(ZoneInfo(tz))
        props[f.trigger_time] = date_range_from_start(
            local_start,
            window_minutes=config.trigger_window_minutes,
            timezone=tz,
        )

    if f.dtc_entity in prop_types:
        entity_id = task.get("notion_entity_id") or task.get("company_id")
        _set_prop(props, prop_types, f.dtc_entity, [entity_id], display_timezone=tz)

    if f.dtc_key_person in prop_types:
        ptype = prop_types[f.dtc_key_person]
        if ptype == "relation":
            ids = (
                task.get("contact_b_relation_ids", [])
                if touch >= 3
                else task.get("contact_a_relation_ids", [])
            )
            _set_prop(props, prop_types, f.dtc_key_person, ids, display_timezone=tz)
        else:
            person = task.get("recipient_email") or task.get("recipient_name", "")
            _set_prop(props, prop_types, f.dtc_key_person, person, display_timezone=tz)

    if f.current_status in prop_types:
        _set_prop(props, prop_types, f.current_status, current, display_timezone=tz)

    if f.target_status in prop_types:
        _set_prop(props, prop_types, f.target_status, target, display_timezone=tz)

    if f.sender_email in prop_types and sender:
        _set_prop(props, prop_types, f.sender_email, sender, display_timezone=tz)

    if f.touch_number in prop_types:
        _set_prop(props, prop_types, f.touch_number, touch, display_timezone=tz)

    # These columns are intentionally left blank for downstream/manual content handling.
    _set_prop(props, prop_types, "Outreach Subject", "", display_timezone=tz)
    _set_prop(props, prop_types, "Outreach Body", "", display_timezone=tz)

    return props


def _write_retryable(exc: BaseException) -> bool:
    if isinstance(exc, RequestTimeoutError):
        return True
    if isinstance(exc, APIResponseError):
        if exc.code == "rate_limited":
            return True
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return status in (502, 503, 504)
    if isinstance(exc, (httpx.ReadTimeout, httpx.ConnectError, httpx.RemoteProtocolError)):
        return True
    return False


def create_log_page(
    client: Client,
    config: NotionConfig,
    task: dict[str, Any],
    prop_types: dict[str, str],
    *,
    dry_run: bool = False,
) -> str | None:
    props = build_log_properties(task, config, prop_types)
    if dry_run:
        return None

    last_err: BaseException | None = None
    for attempt in range(config.write_max_retries):
        try:
            page = client.pages.create(
                parent={"database_id": config.interaction_log_database_id},
                properties=props,
            )
            return page.get("id")
        except BaseException as exc:
            last_err = exc
            if _write_retryable(exc) and attempt < config.write_max_retries - 1:
                time.sleep(config.write_batch_pause_seconds * (2**attempt))
                continue
            raise
    raise last_err  # type: ignore[misc]


def push_tasks_to_interaction_log(
    client: Client,
    config: NotionConfig,
    tasks: list[dict[str, Any]],
    *,
    dry_run: bool = False,
    limit: int | None = None,
    resume: bool = True,
    push_state_path: str | None = None,
) -> dict[str, int]:
    if not config.interaction_log_database_id:
        raise ValueError(
            "interaction_log_database_id missing. Run --inspect-notion to infer from sample page."
        )

    state_path = push_state_path or config.push_state_file
    pushed = load_push_state(state_path) if resume and not dry_run else {}
    prop_types = _prop_type_map(client, config.interaction_log_database_id)
    stats = {"created": 0, "skipped": 0, "errors": 0}
    subset = tasks[:limit] if limit else tasks

    if resume and pushed and not dry_run:
        print(
            f"  断点续传: 已记录 {len(pushed)} 条 InteractionLOG，将跳过已推送任务",
            flush=True,
        )

    for i, task in enumerate(subset, 1):
        if config.owner_values:
            task["owner"] = config.owner_values[(i - 1) % len(config.owner_values)]
        key = task_push_key(task)
        if key in pushed:
            stats["skipped"] += 1
            continue
        try:
            page_id = create_log_page(client, config, task, prop_types, dry_run=dry_run)
            if not dry_run and page_id:
                pushed[key] = {
                    "notion_page_id": page_id,
                    "task_id": task.get("task_id"),
                    "company_id": task.get("company_id"),
                    "touch_number": task.get("touch_number"),
                }
                save_push_state(state_path, pushed)
            stats["created"] += 1
        except Exception:
            stats["errors"] += 1
            if not dry_run:
                save_push_state(state_path, pushed)
            raise
        if not dry_run and i % 50 == 0:
            time.sleep(config.write_batch_pause_seconds * 10)
        elif not dry_run:
            time.sleep(config.write_batch_pause_seconds)

    if not dry_run:
        save_push_state(
            state_path,
            pushed,
            meta={"last_run_created": stats["created"], "last_run_skipped": stats["skipped"]},
        )
    return stats
