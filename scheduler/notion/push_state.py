from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def task_push_key(task: dict[str, Any]) -> str:
    """稳定键：同一排班重复推送时跳过已写入任务。"""
    tid = (task.get("task_id") or "").strip()
    if tid:
        return tid
    return "|".join(
        [
            str(task.get("notion_entity_id") or task.get("company_id") or ""),
            str(task.get("touch_number") or ""),
            str(task.get("sender_email") or ""),
            str(task.get("trigger_time_utc") or task.get("send_date") or ""),
        ]
    )


def load_push_state(path: str | Path) -> dict[str, dict[str, Any]]:
    path = Path(path)
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    return dict(data.get("pushed", {}))


def save_push_state(
    path: str | Path,
    pushed: dict[str, dict[str, Any]],
    *,
    meta: dict[str, Any] | None = None,
) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "pushed": pushed,
        "meta": {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "count": len(pushed),
            **(meta or {}),
        },
    }
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def clear_push_state(path: str | Path) -> None:
    path = Path(path)
    if path.is_file():
        path.unlink()
