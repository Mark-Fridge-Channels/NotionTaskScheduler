from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime
from html import escape
import re
from typing import Any
from zoneinfo import ZoneInfo

from notion_client import Client

from scheduler.notion.api_compat import get_data_source_schema, query_database
from scheduler.notion.config import NotionConfig, load_notion_config
from scheduler.notion.interaction_log import _write_retryable
from scheduler.notion.properties import rich_text
from scheduler.notion.schema import _extract_property_value

QUOTE_MARKER = "\n\nOn "
QUOTE_HEADER_RE = re.compile(r"\n\nOn .+? wrote:\n", re.DOTALL)


def _prop_type_map(client: Client, database_id: str) -> dict[str, str]:
    ds = get_data_source_schema(client, database_id)
    return {n: m.get("type", "rich_text") for n, m in ds.get("properties", {}).items()}


def _status_filter(name: str, status: str, prop_type: str) -> dict[str, Any]:
    if prop_type == "status":
        return {"property": name, "status": {"equals": status}}
    if prop_type == "select":
        return {"property": name, "select": {"equals": status}}
    return {"property": name, "rich_text": {"equals": status}}


def _query_target_status_pages(
    client: Client,
    config: NotionConfig,
    *,
    target_statuses: list[str],
) -> list[dict[str, Any]]:
    prop_types = _prop_type_map(client, config.interaction_log_database_id)
    target_prop = config.fields.target_status
    target_type = prop_types.get(target_prop, "status")
    filt = {
        "or": [
            _status_filter(target_prop, target, target_type)
            for target in target_statuses
        ]
    }

    pages: list[dict[str, Any]] = []
    cursor = None
    while True:
        resp = query_database(
            client,
            config.interaction_log_database_id,
            filter=filt,
            start_cursor=cursor,
            page_size=100,
        )
        pages.extend(resp.get("results", []))
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
    return pages


def _page_record(page: dict[str, Any], config: NotionConfig) -> dict[str, Any]:
    props = page.get("properties", {})
    f = config.fields
    trigger = _extract_property_value(props.get(f.trigger_time, {})) or {}
    return {
        "page_id": page.get("id"),
        "target_status": _extract_property_value(props.get(f.target_status, {})) or "",
        "entity_ids": _extract_property_value(props.get(f.dtc_entity, {})) or [],
        "body": _extract_property_value(props.get("Outreach Body", {})) or "",
        "trigger_start": trigger.get("start") if isinstance(trigger, dict) else None,
        "sender": _extract_property_value(props.get(f.fc_account, {})) or "",
    }


def _parse_notion_date(value: str | None, timezone: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _quote_header(first: dict[str, Any], *, timezone: str) -> str:
    dt = _parse_notion_date(first.get("trigger_start"), timezone)
    sender = _quote_sender(first.get("sender") or "")
    if dt is not None:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(timezone))
        local = dt.astimezone(ZoneInfo(timezone))
        hour = local.hour % 12 or 12
        stamp = (
            f"{local:%a}, {local:%b} {local.day}, {local:%Y} "
            f"at {hour}:{local:%M} {local:%p}"
        )
    else:
        stamp = "the previous email"

    if sender:
        return f"On {stamp} {sender} wrote:\n"
    return f"On {stamp} wrote:\n"


def _quote_sender(raw: str) -> str:
    """Prefer bare sender email in the quoted header."""
    sender = raw.strip()
    match = re.search(r"<([^<>@\s]+@[^<>\s]+)>", sender)
    if match:
        return match.group(1)
    return sender


def _already_appended(body: str, first_body: str) -> bool:
    if "gmail_quote" in body or "<blockquote" in body:
        return first_body.strip()[:80] in body
    if QUOTE_MARKER.strip() not in body:
        return False
    # Avoid appending again even if whitespace changed around the quoted content.
    return first_body.strip()[:200] in body


def _body_without_existing_quote(body: str) -> str:
    html_idx = body.find('<div class="gmail_quote">')
    if html_idx >= 0:
        return body[:html_idx].rstrip()
    match = QUOTE_HEADER_RE.search(body)
    if not match:
        return body.rstrip()
    return body[: match.start()].rstrip()


def _update_page_body_with_retry(
    client: Client,
    config: NotionConfig,
    page_id: str,
    body: str,
) -> None:
    last_err: BaseException | None = None
    for attempt in range(config.write_max_retries):
        try:
            client.pages.update(
                page_id=page_id,
                properties={"Outreach Body": rich_text(body)},
            )
            return
        except BaseException as exc:
            last_err = exc
            if _write_retryable(exc) and attempt < config.write_max_retries - 1:
                time.sleep(config.write_batch_pause_seconds * (2**attempt))
                continue
            raise
    raise last_err  # type: ignore[misc]


def _html_paragraphs(text: str) -> str:
    paragraphs = [p.strip() for p in text.strip().split("\n\n") if p.strip()]
    return "\n".join(
        f"<div>{escape(p).replace(chr(10), '<br>')}</div>" for p in paragraphs
    )


def _quote_header_html(first: dict[str, Any], *, timezone: str) -> str:
    # Gmail quote headers are plain text inside a div, then the quoted body is a blockquote.
    return escape(_quote_header(first, timezone=timezone).strip())


def _build_plain_reply_body(
    current_body: str,
    first_body: str,
    first: dict[str, Any],
    *,
    timezone: str,
) -> str:
    return (
        f"{current_body.rstrip()}\n\n"
        f"{_quote_header(first, timezone=timezone)}"
        f"{first_body.strip()}"
    )


def _build_gmail_html_reply_body(
    current_body: str,
    first_body: str,
    first: dict[str, Any],
    *,
    timezone: str,
) -> str:
    return (
        f"{_html_paragraphs(current_body)}\n"
        '<div class="gmail_quote">\n'
        f'  <div dir="ltr" class="gmail_attr">{_quote_header_html(first, timezone=timezone)}</div>\n'
        '  <blockquote class="gmail_quote" '
        'style="margin:0 0 0 .8ex;border-left:1px #ccc solid;padding-left:1ex">\n'
        f"{_html_paragraphs(first_body)}\n"
        "  </blockquote>\n"
        "</div>"
    )


def append_first_touch_body_to_second(
    client: Client,
    config: NotionConfig,
    *,
    dry_run: bool = True,
    limit: int | None = None,
    rewrite_existing: bool = False,
    html_quote: bool = False,
) -> dict[str, int]:
    statuses = [config.status_labels[1], config.status_labels[2]]
    pages = _query_target_status_pages(client, config, target_statuses=statuses)
    by_entity: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for page in pages:
        rec = _page_record(page, config)
        for entity_id in rec["entity_ids"]:
            by_entity[entity_id][rec["target_status"]].append(rec)

    stats = {
        "queried": len(pages),
        "entities": len(by_entity),
        "updated": 0,
        "skipped": 0,
        "missing_pair": 0,
        "dry_run": int(dry_run),
    }

    for entity_id, grouped in by_entity.items():
        first_pages = grouped.get(config.status_labels[1], [])
        second_pages = grouped.get(config.status_labels[2], [])
        if not first_pages or not second_pages:
            stats["missing_pair"] += 1
            continue

        first = sorted(first_pages, key=lambda r: r.get("trigger_start") or "")[0]
        first_body = (first.get("body") or "").strip()
        if not first_body:
            stats["skipped"] += len(second_pages)
            continue

        for second in sorted(second_pages, key=lambda r: r.get("trigger_start") or ""):
            current_body = (second.get("body") or "").rstrip()
            if _already_appended(current_body, first_body):
                if not rewrite_existing:
                    stats["skipped"] += 1
                    continue
                current_body = _body_without_existing_quote(current_body)

            if html_quote:
                new_body = _build_gmail_html_reply_body(
                    current_body,
                    first_body,
                    first,
                    timezone=config.display_timezone,
                )
            else:
                new_body = _build_plain_reply_body(
                    current_body,
                    first_body,
                    first,
                    timezone=config.display_timezone,
                )
            if not dry_run:
                _update_page_body_with_retry(
                    client, config, str(second["page_id"]), new_body
                )
                time.sleep(config.write_batch_pause_seconds)
            stats["updated"] += 1

            if limit and stats["updated"] >= limit:
                return stats

    return stats


def run_append_first_touch_body(
    raw: dict[str, Any],
    *,
    dry_run: bool = True,
    limit: int | None = None,
    rewrite_existing: bool = False,
    html_quote: bool = False,
) -> dict[str, int]:
    config = load_notion_config(raw.get("notion"))
    if not config:
        raise ValueError("Set NOTION_API_KEY and notion: section in config")
    if not config.interaction_log_database_id:
        raise ValueError("notion.interaction_log_database_id is required")
    client = Client(auth=config.api_key, timeout_ms=config.request_timeout_ms)
    return append_first_touch_body_to_second(
        client,
        config,
        dry_run=dry_run,
        limit=limit,
        rewrite_existing=rewrite_existing,
        html_quote=html_quote,
    )
