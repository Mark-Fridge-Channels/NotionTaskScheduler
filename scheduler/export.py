from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from scheduler.assign import expand_to_email_tasks, assign_companies_to_cohorts
from scheduler.model import CohortRow, ScheduleConfig, SolveResult
from scheduler.templates import render_template, touch_templates

# 对外导出 CSV 列名（中文）
EXPORT_COLUMNS = [
    "发信人",
    "客户公司",
    "收信人",
    "抄送",
    "发信时间",
    "标题",
    "正文",
    "当前状态（第几封）",
    "发送完成后状态（第几封）",
]

# 内部完整字段（便于程序处理）
INTERNAL_COLUMNS = [
    "task_id",
    "company_id",
    "sender_email",
    "company_name",
    "recipient_email",
    "recipient_name",
    "cc",
    "send_day",
    "send_date",
    "send_datetime",
    "touch_number",
    "total_touches",
    "workflow_status",
    "current_touch_status",
    "after_send_touch_status",
    "subject",
    "body",
]


def _touch_status_label(touch: int, total: int, prefix: str) -> str:
    return f"{prefix}第{touch}封/共{total}封"


def _after_send_status(touch: int, total: int) -> str:
    if touch >= total:
        return f"第{touch}封已完成（序列结束）"
    return f"第{touch}封已完成"


def _default_send_time(config: ScheduleConfig) -> time:
    t = getattr(config, "send_time_of_day", None)
    if t is None:
        return time(9, 0, 0)
    return t


def send_datetime_for(
    send_date: date,
    config: ScheduleConfig,
) -> datetime:
    return datetime.combine(send_date, _default_send_time(config))


def build_template_context(
    company: dict,
    *,
    sender_email: str,
    touch_number: int,
    total_touches: int,
    recipient_email: str,
    recipient_name: str,
    recipient_type: str,
    send_date: date,
    send_datetime: datetime,
) -> dict[str, Any]:
    return {
        "company_id": company.get("company_id", ""),
        "company_name": company.get("company_name", ""),
        "contact_a_name": company.get("contact_a_name", ""),
        "contact_a_email": company.get("contact_a_email", ""),
        "contact_b_name": company.get("contact_b_name", ""),
        "contact_b_email": company.get("contact_b_email", ""),
        "cc": company.get("cc", ""),
        "sender_email": sender_email,
        "recipient_email": recipient_email,
        "recipient_name": recipient_name,
        "recipient_type": recipient_type,
        "touch_number": touch_number,
        "total_touches": total_touches,
        "send_date": send_date.isoformat(),
        "send_datetime": send_datetime.strftime("%Y-%m-%d %H:%M:%S"),
    }


def enrich_tasks_for_export(
    tasks: list[dict],
    companies_by_id: dict[str, dict],
    config: ScheduleConfig,
    templates_raw: dict | None,
) -> list[dict]:
    total = len(config.touch_offsets)
    tpl = touch_templates(templates_raw, total)

    enriched: list[dict] = []
    for t in tasks:
        company = companies_by_id.get(t["company_id"], {})
        touch = int(t["touch_number"])
        send_date = date.fromisoformat(t["send_date"])
        send_dt = send_datetime_for(send_date, config)
        recipient_name = t.get("recipient_name", "")
        ctx = build_template_context(
            company,
            sender_email=t["sender_email"],
            touch_number=touch,
            total_touches=total,
            recipient_email=t["recipient_email"],
            recipient_name=recipient_name,
            recipient_type=t.get("recipient_type", ""),
            send_date=send_date,
            send_datetime=send_dt,
        )
        subject = render_template(tpl[touch]["subject"], ctx)
        body = render_template(tpl[touch]["body"], ctx)

        row = {
            **t,
            "recipient_name": recipient_name,
            "cc": t.get("cc", ""),
            "send_datetime": send_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "total_touches": total,
            "workflow_status": t.get("status", "Scheduled"),
            "current_touch_status": _touch_status_label(touch, total, "待发送-"),
            "after_send_touch_status": _after_send_status(touch, total),
            "subject": subject,
            "body": body,
        }
        enriched.append(row)
    return enriched


def task_to_export_row(task: dict) -> dict[str, str]:
    return {
        "发信人": task["sender_email"],
        "客户公司": task.get("company_name", ""),
        "收信人": task.get("recipient_email", ""),
        "抄送": task.get("cc", ""),
        "发信时间": task.get("send_datetime", task.get("send_date", "")),
        "标题": task.get("subject", ""),
        "正文": task.get("body", ""),
        "当前状态（第几封）": task.get("current_touch_status", ""),
        "发送完成后状态（第几封）": task.get("after_send_touch_status", ""),
    }


def write_email_tasks_csv(
    path: str | Path,
    tasks: list[dict],
    *,
    chinese_headers: bool = True,
    include_internal: bool = False,
) -> None:
    path = Path(path)
    if chinese_headers:
        fields = EXPORT_COLUMNS
        rows = [task_to_export_row(t) for t in tasks]
    else:
        fields = INTERNAL_COLUMNS
        rows = [{k: t.get(k, "") for k in fields} for t in tasks]

    if include_internal:
        fields = list(dict.fromkeys(INTERNAL_COLUMNS + EXPORT_COLUMNS))

        def full_row(t: dict) -> dict:
            base = {k: t.get(k, "") for k in INTERNAL_COLUMNS}
            base.update(task_to_export_row(t))
            return {k: base.get(k, "") for k in fields}

        rows = [full_row(t) for t in tasks]

    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def cohorts_from_csv(path: str | Path) -> list[CohortRow]:
    rows: list[CohortRow] = []
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            o2 = int(r.get("touch_2_offset") or 2)
            o3 = int(r.get("touch_3_offset") or 6)
            rows.append(
                CohortRow(
                    sender_email=r["sender_email"],
                    start_day=int(r["start_day"]),
                    company_count=int(r["company_count"]),
                    touch_offsets=(0, o2, o3),
                )
            )
    return rows


def build_tasks_from_cohorts(
    config: ScheduleConfig,
    cohorts: list[CohortRow],
    companies: list[dict],
    templates_raw: dict | None,
) -> list[dict]:
    assigned = assign_companies_to_cohorts(companies, cohorts)
    tasks = expand_to_email_tasks(assigned, config)
    by_id = {c["company_id"]: c for c in companies}
    return enrich_tasks_for_export(tasks, by_id, config, templates_raw)
