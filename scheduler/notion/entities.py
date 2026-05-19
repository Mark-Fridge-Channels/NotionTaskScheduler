from __future__ import annotations

from typing import Any, Iterator

from notion_client import Client

from scheduler.notion.api_compat import get_data_source_schema, query_database
from scheduler.notion.config import NotionConfig
from scheduler.notion.schema import _extract_property_value, _rich_text_plain


def _prop(meta: dict, name: str) -> Any:
    if name not in meta:
        return None
    return _extract_property_value(meta[name])


def _passes_formula_check(
    page: dict[str, Any],
    config: NotionConfig,
    prop_types: dict[str, str],
) -> bool:
    f = config.fields
    ptype = prop_types.get(f.formula, "checkbox")
    if ptype == "checkbox":
        return True
    meta = page.get("properties", {}).get(f.formula, {})
    if ptype == "formula":
        val = _extract_property_value(meta)
        return val in (True, "true", "True", 1, "1", "checked")
    return True


def build_entity_filter(config: NotionConfig, prop_types: dict[str, str]) -> dict[str, Any]:
    f = config.fields
    filters: list[dict[str, Any]] = []

    formula_type = prop_types.get(f.formula, "checkbox")
    if formula_type == "checkbox":
        filters.append({"property": f.formula, "checkbox": {"equals": True}})

    icp_type = prop_types.get(f.icp_status, "select")
    icp_val = config.icp_status_value
    if icp_type == "select":
        filters.append({"property": f.icp_status, "select": {"equals": icp_val}})
    elif icp_type == "status":
        filters.append({"property": f.icp_status, "status": {"equals": icp_val}})
    else:
        filters.append({"property": f.icp_status, "rich_text": {"equals": icp_val}})

    if len(filters) == 1:
        return filters[0]
    return {"and": filters}


def query_entities(
    client: Client,
    config: NotionConfig,
    prop_types: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    prop_types = prop_types or {}
    if not prop_types:
        ds = get_data_source_schema(client, config.entity_database_id)
        prop_types = {n: m.get("type", "") for n, m in ds.get("properties", {}).items()}

    filt = build_entity_filter(config, prop_types)
    results: list[dict[str, Any]] = []
    cursor = None
    while True:
        resp = query_database(
            client,
            config.entity_database_id,
            filter=filt,
            start_cursor=cursor,
            page_size=100,
        )
        for page in resp.get("results", []):
            company = page_to_company(page, config)
            if _passes_formula_check(page, config, prop_types):
                results.append(company)
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
    return results


def page_to_company(page: dict[str, Any], config: NotionConfig) -> dict[str, Any]:
    f = config.fields
    props = page.get("properties", {})
    title = ""
    if f.entity_title in props:
        title = _extract_property_value(props[f.entity_title]) or ""
    if not title:
        for pname, meta in props.items():
            if meta.get("type") == "title":
                title = _rich_text_plain(meta.get("title", []))
                break

    first = _contact_from_prop(props.get(f.first_contact))
    second = _contact_from_prop(props.get(f.second_contact))

    return {
        "company_id": page["id"],
        "notion_entity_id": page["id"],
        "company_name": title,
        "contact_a_name": first.get("name", ""),
        "contact_a_email": first.get("email", ""),
        "contact_a_relation_ids": first.get("relation_ids", []),
        "contact_b_name": second.get("name", ""),
        "contact_b_email": second.get("email", ""),
        "contact_b_relation_ids": second.get("relation_ids", []),
        "priority": "Normal",
        "notion_url": page.get("url", ""),
    }


def _contact_from_prop(meta: dict | None) -> dict[str, str]:
    if not meta:
        return {"name": "", "email": ""}
    t = meta.get("type")
    if t == "email":
        return {"name": "", "email": meta.get("email") or ""}
    if t == "rich_text":
        text = _rich_text_plain(meta.get("rich_text", []))
        return {"name": text, "email": text if "@" in text else ""}
    if t == "relation":
        ids = [r.get("id") for r in meta.get("relation", []) if r.get("id")]
        return {"name": "", "email": "", "relation_ids": ids}
    if t == "people":
        return {"name": "", "email": ""}
    val = _extract_property_value(meta)
    if isinstance(val, str):
        return {"name": val, "email": val if "@" in val else ""}
    return {"name": "", "email": ""}


def iter_entity_pages(
    client: Client,
    config: NotionConfig,
) -> Iterator[dict[str, Any]]:
    ds = get_data_source_schema(client, config.entity_database_id)
    prop_types = {n: m.get("type", "") for n, m in ds.get("properties", {}).items()}
    yield from query_entities(client, config, prop_types)
