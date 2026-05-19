from __future__ import annotations

import time
from typing import Any

from notion_client import APIResponseError, Client

from scheduler.notion.schema import _extract_property_value, _rich_text_plain


def fetch_person_profile(client: Client, page_id: str, *, max_retries: int = 5) -> dict[str, str]:
    """Load Key Person page: name (title) + Email."""
    last_err: Exception | None = None
    for attempt in range(max_retries):
        try:
            page = client.pages.retrieve(page_id=page_id)
            break
        except APIResponseError as e:
            last_err = e
            if e.code == "rate_limited" and attempt < max_retries - 1:
                time.sleep(2 ** attempt + 1)
                continue
            raise
    else:
        raise last_err  # type: ignore[misc]
    props = page.get("properties", {})
    name = ""
    email = ""
    for pname, meta in props.items():
        if meta.get("type") == "title":
            name = _rich_text_plain(meta.get("title", [])) or name
        elif meta.get("type") == "email" and pname.lower() == "email":
            email = (meta.get("email") or "").strip()
        elif meta.get("type") == "email" and not email:
            email = (meta.get("email") or "").strip()
    return {"name": name, "email": email, "page_id": page_id}


def enrich_companies_with_person_details(
    client: Client,
    companies: list[dict[str, Any]],
    *,
    pause_seconds: float = 0.2,
) -> list[dict[str, Any]]:
    """Resolve relation contacts to name/email (dedupe API calls by person page id)."""
    person_ids: set[str] = set()
    for c in companies:
        for pid in c.get("contact_a_relation_ids") or []:
            person_ids.add(pid)
        for pid in c.get("contact_b_relation_ids") or []:
            person_ids.add(pid)

    cache: dict[str, dict[str, str]] = {}
    total = len(person_ids)
    for i, pid in enumerate(sorted(person_ids), 1):
        cache[pid] = fetch_person_profile(client, pid)
        if i % 100 == 0 or i == total:
            print(f"  Key Person 解析: {i}/{total}", flush=True)
        if pause_seconds and i % 50 == 0:
            time.sleep(pause_seconds)

    for c in companies:
        aids = c.get("contact_a_relation_ids") or []
        bids = c.get("contact_b_relation_ids") or []
        if aids and aids[0] in cache:
            c["contact_a_name"] = cache[aids[0]]["name"]
            c["contact_a_email"] = cache[aids[0]]["email"]
        if bids and bids[0] in cache:
            c["contact_b_name"] = cache[bids[0]]["name"]
            c["contact_b_email"] = cache[bids[0]]["email"]
    return companies
