from __future__ import annotations

import csv
from pathlib import Path


COMPANY_CSV_FIELDS = [
    "company_id",
    "company_name",
    "contact_a_name",
    "contact_a_email",
    "contact_b_name",
    "contact_b_email",
    "priority",
]


def load_companies_csv(path: str | Path) -> list[dict]:
    path = Path(path)
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError(f"Empty CSV: {path}")
        rows = []
        for row in reader:
            rows.append({k: (row.get(k) or "").strip() for k in row})
        return rows


def generate_placeholder_companies(count: int) -> list[dict]:
    """占位公司数据（无真实联系人时使用，便于预览导出格式）。"""
    rows = []
    for i in range(1, count + 1):
        cid = f"C{i:04d}"
        rows.append(
            {
                "company_id": cid,
                "company_name": f"Company {i}",
                "contact_a_name": f"Contact A {i}",
                "contact_a_email": f"contact_a_{i}@example.com",
                "contact_b_name": f"Contact B {i}",
                "contact_b_email": f"contact_b_{i}@example.com",
                "priority": "Normal",
            }
        )
    return rows


def sort_companies(companies: list[dict]) -> list[dict]:
    priority_rank = {"high": 0, "normal": 1, "low": 2}

    def key(c: dict) -> tuple:
        p = (c.get("priority") or "normal").lower()
        return (priority_rank.get(p, 1), c.get("company_id", ""))

    return sorted(companies, key=key)
