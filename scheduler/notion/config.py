from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any


def _uuid(id_str: str) -> str:
    s = id_str.replace("-", "")
    if len(s) == 32:
        return f"{s[:8]}-{s[8:12]}-{s[12:16]}-{s[16:20]}-{s[20:]}"
    return id_str


@dataclass
class NotionFieldMap:
    """Notion property names — run --inspect-notion to confirm and override."""

    icp_status: str = "ICPStatus"
    formula: str = "Formula"
    first_contact: str = "Frist Contact"
    second_contact: str = "Second Contact"
    entity_title: str = "Entity Name"

    log_title: str = "title"
    platform: str = "Platform"
    action: str = "Action"
    who: str = "WhoWroteIt"
    trigger_time: str = "Trigger Time"
    fc_account: str = "FCAccount"
    cc: str = "cc"
    outreach_status: str = "OutReach Status"
    in_n_out: str = "InNOut"

    dtc_entity: str = "DTC Entity"
    dtc_key_person: str = "DTC Key Person"
    current_status: str = "Current Status"
    target_status: str = "Target Status"
    sender_email: str = "Sender Email"
    touch_number: str = "Touch"
    owner: str = "Owner"


@dataclass
class UtcTimeWindow:
    start: str  # HH:MM
    end: str


@dataclass
class NotionConfig:
    api_key: str
    entity_database_id: str
    interaction_log_database_id: str
    key_person_database_id: str = "35d9166f-d9fd-8005-9172-fea1f413b9a0"
    person_cache_file: str = "data/person_cache.json"
    person_query_page_size: int = 100
    person_fetch_month_start: str = "2026-04"
    person_fetch_month_end: str = "2027-06"
    push_state_file: str = "output/notion_push_state.json"
    request_timeout_ms: int = 120_000
    write_max_retries: int = 5
    sample_log_page_id: str | None = None
    display_timezone: str = "Asia/Shanghai"
    schedule_timezone: str = "UTC"
    max_sends_per_minute: int = 5
    weekday_utc_window: UtcTimeWindow = field(
        default_factory=lambda: UtcTimeWindow("07:50", "13:10")
    )
    weekend_utc_window: UtcTimeWindow = field(
        default_factory=lambda: UtcTimeWindow("10:05", "16:45")
    )
    icp_status_value: str = "Yes"
    status_labels: list[str] = field(
        default_factory=lambda: [
            "0 letters",
            "1 letters",
            "2 letters",
            "3 letters",
            "Human",
        ]
    )
    fields: NotionFieldMap = field(default_factory=NotionFieldMap)
    write_batch_pause_seconds: float = 0.35

    platform_value: str = "Email"
    action_value: str = "Send Email"
    who_value: str = "Brain"
    outreach_status_value: str = "Todo"
    in_n_out_value: str = "Out"
    trigger_window_minutes: int = 15
    owner_values: list[str] = field(
        default_factory=lambda: [
            "Mark",
            "Billy",
            "Kacey",
            "Peter",
            "Paula",
            "Beril",
            "William",
        ]
    )

    @property
    def status_by_touch(self) -> dict[int, tuple[str, str]]:
        labels = self.status_labels
        return {
            1: (labels[0], labels[1]),
            2: (labels[1], labels[2]),
            3: (labels[2], labels[3]),
        }


def load_notion_config(raw: dict[str, Any] | None) -> NotionConfig | None:
    if not raw:
        return None
    key_env = raw.get("api_key_env", "NOTION_API_KEY")
    api_key = os.environ.get(key_env) or raw.get("api_key", "")
    if not api_key:
        return None

    entity_id = _uuid(raw.get("entity_database_id", "35b9166fd9fd80818428c51054712b4d"))
    log_id = raw.get("interaction_log_database_id", "")
    if log_id:
        log_id = _uuid(log_id)
    kp_id = _uuid(
        raw.get("key_person_database_id", "35d9166f-d9fd-8005-9172-fea1f413b9a0")
    )

    from dataclasses import replace

    fm = NotionFieldMap()
    for section in (raw.get("fields", {}) or {}).values():
        if not isinstance(section, dict):
            continue
        for k, v in section.items():
            if hasattr(fm, k):
                fm = replace(fm, **{k: v})

    def win(key: str, default: UtcTimeWindow) -> UtcTimeWindow:
        w = raw.get(key, {}) or {}
        if not w:
            return default
        return UtcTimeWindow(str(w.get("start", default.start)), str(w.get("end", default.end)))

    return NotionConfig(
        api_key=api_key,
        entity_database_id=entity_id,
        interaction_log_database_id=log_id,
        key_person_database_id=kp_id,
        person_cache_file=str(raw.get("person_cache_file", "data/person_cache.json")),
        person_query_page_size=int(raw.get("person_query_page_size", 100)),
        person_fetch_month_start=str(raw.get("person_fetch_month_start", "2026-04")),
        person_fetch_month_end=str(raw.get("person_fetch_month_end", "2027-06")),
        push_state_file=str(raw.get("push_state_file", "output/notion_push_state.json")),
        request_timeout_ms=int(raw.get("request_timeout_ms", 120_000)),
        write_max_retries=int(raw.get("write_max_retries", 5)),
        sample_log_page_id=raw.get("sample_log_page_id"),
        display_timezone=raw.get("display_timezone", "Asia/Shanghai"),
        schedule_timezone=raw.get("schedule_timezone", "UTC"),
        max_sends_per_minute=int(raw.get("max_sends_per_minute", 5)),
        weekday_utc_window=win("weekday_utc_window", UtcTimeWindow("07:50", "13:10")),
        weekend_utc_window=win("weekend_utc_window", UtcTimeWindow("10:05", "16:45")),
        icp_status_value=str(raw.get("icp_status_value", "Yes")),
        status_labels=list(
            raw.get(
                "status_labels",
                ["0 letters", "1 letters", "2 letters", "3 letters", "Human"],
            )
        ),
        fields=fm,
        write_batch_pause_seconds=float(raw.get("write_batch_pause_seconds", 0.35)),
        platform_value=str(raw.get("platform_value", "Email")),
        action_value=str(raw.get("action_value", "Send Email")),
        who_value=str(raw.get("who_value", "Brain")),
        outreach_status_value=str(raw.get("outreach_status_value", "Todo")),
        in_n_out_value=str(raw.get("in_n_out_value", "Out")),
        trigger_window_minutes=int(raw.get("trigger_window_minutes", 15)),
        owner_values=list(
            raw.get(
                "owner_values",
                ["Mark", "Billy", "Kacey", "Peter", "Paula", "Beril", "William"],
            )
        ),
    )
