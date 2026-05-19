from __future__ import annotations

from functools import lru_cache
from typing import Any

from notion_client import Client


@lru_cache(maxsize=32)
def resolve_data_source_id(client: Client, database_id: str) -> str:
    """Notion API v3: query via data_sources, not databases."""
    db = client.databases.retrieve(database_id=database_id)
    sources = db.get("data_sources") or []
    if not sources:
        raise ValueError(
            f"Database {database_id} has no data_sources; cannot query pages."
        )
    return sources[0]["id"]


def get_data_source_schema(client: Client, database_id: str) -> dict[str, Any]:
    """Return data source object (includes properties) for a database."""
    ds_id = resolve_data_source_id(client, database_id)
    return client.data_sources.retrieve(data_source_id=ds_id)


def query_database(
    client: Client,
    database_id: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Query pages in a database (Notion SDK 3.x data_sources.query)."""
    ds_id = resolve_data_source_id(client, database_id)
    return client.data_sources.query(data_source_id=ds_id, **kwargs)
