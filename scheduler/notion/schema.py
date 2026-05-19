from __future__ import annotations

import json
from typing import Any

from notion_client import Client

from scheduler.notion.api_compat import get_data_source_schema


def _prop_summary(name: str, meta: dict[str, Any]) -> dict[str, Any]:
    ptype = meta.get("type", "unknown")
    out: dict[str, Any] = {"name": name, "type": ptype}
    if ptype in meta:
        detail = meta[ptype]
        if ptype == "select" and "options" in detail:
            out["options"] = [o["name"] for o in detail["options"]]
        elif ptype == "multi_select" and "options" in detail:
            out["options"] = [o["name"] for o in detail["options"]]
        elif ptype == "status" and "options" in detail:
            out["options"] = [o["name"] for o in detail["options"]]
        elif ptype == "relation":
            out["database_id"] = detail.get("database_id")
        elif ptype == "formula":
            out["expression"] = detail.get("expression", "")[:120]
    return out


def inspect_database(client: Client, database_id: str) -> dict[str, Any]:
    db = client.databases.retrieve(database_id=database_id)
    ds = get_data_source_schema(client, database_id)
    props = ds.get("properties", {})
    return {
        "id": db.get("id"),
        "data_source_id": ds.get("id"),
        "title": _rich_text_plain(db.get("title", [])),
        "url": db.get("url"),
        "properties": [_prop_summary(n, m) for n, m in sorted(props.items())],
        "properties_by_name": {n: _prop_summary(n, m) for n, m in props.items()},
    }


def inspect_page(client: Client, page_id: str) -> dict[str, Any]:
    page = client.pages.retrieve(page_id=page_id)
    parent = page.get("parent", {})
    out: dict[str, Any] = {
        "id": page.get("id"),
        "url": page.get("url"),
        "parent": parent,
        "properties": {},
    }
    for name, meta in page.get("properties", {}).items():
        out["properties"][name] = {
            "type": meta.get("type"),
            "value": _extract_property_value(meta),
        }
    if parent.get("type") == "database_id":
        out["database_id"] = parent["database_id"]
    return out


def _rich_text_plain(chunks: list) -> str:
    return "".join(c.get("plain_text", "") for c in chunks)


def _extract_property_value(meta: dict[str, Any]) -> Any:
    t = meta.get("type")
    if t == "title":
        return _rich_text_plain(meta.get("title", []))
    if t == "rich_text":
        return _rich_text_plain(meta.get("rich_text", []))
    if t == "select":
        s = meta.get("select")
        return s.get("name") if s else None
    if t == "status":
        s = meta.get("status")
        return s.get("name") if s else None
    if t == "checkbox":
        return meta.get("checkbox")
    if t == "number":
        return meta.get("number")
    if t == "date":
        return meta.get("date")
    if t == "email":
        return meta.get("email")
    if t == "relation":
        return [r.get("id") for r in meta.get("relation", [])]
    if t == "people":
        return [p.get("id") for p in meta.get("people", [])]
    if t == "formula":
        f = meta.get("formula", {})
        return f.get(f.get("type", "string"), None)
    return meta.get(t)


def dump_schema(
    client: Client,
    *,
    entity_database_id: str,
    interaction_log_database_id: str | None = None,
    sample_log_page_id: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "entity_database": inspect_database(client, entity_database_id),
    }
    if interaction_log_database_id:
        result["interaction_log_database"] = inspect_database(
            client, interaction_log_database_id
        )
    if sample_log_page_id:
        sample = inspect_page(client, sample_log_page_id)
        result["sample_log_page"] = sample
        if sample.get("database_id") and not interaction_log_database_id:
            result["interaction_log_database_inferred"] = inspect_database(
                client, sample["database_id"]
            )
    return result


def write_schema_report(data: dict[str, Any], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
