from __future__ import annotations

from scheduler.config_loader import day_to_calendar
from scheduler.model import CohortRow, ScheduleConfig, SolveResult

RECIPIENT_RULE = {1: "contact_a", 2: "contact_a", 3: "contact_b"}


def pick_recipient(company: dict, touch: int) -> tuple[str, str, str]:
    """Return (recipient_type, email, name)."""
    a = (company.get("contact_a_email") or "").strip()
    b = (company.get("contact_b_email") or "").strip()
    an = (company.get("contact_a_name") or "").strip()
    bn = (company.get("contact_b_name") or "").strip()
    rule = RECIPIENT_RULE.get(touch, "contact_a")

    if rule == "contact_a":
        if a:
            return "Contact A", a, an
        if b:
            return "Contact B", b, bn
        return "", "", ""

    if b:
        return "Contact B", b, bn
    if a:
        return "Contact A", a, an
    return "", "", ""


def cc_emails_for_touch(company: dict, touch: int, config: ScheduleConfig) -> list[str]:
    """Resolve configured cc contacts to comma-ready email list."""
    if not config.cc_enabled:
        return []

    if _same_contact(company, "contact_a", "contact_b"):
        return []

    emails: list[str] = []
    for contact_key in config.cc_rules.get(touch, []):
        email = (company.get(f"{contact_key}_email") or "").strip()
        if email and email not in emails:
            emails.append(email)
    return emails


def _same_contact(company: dict, left: str, right: str) -> bool:
    left_ids = set(company.get(f"{left}_relation_ids") or [])
    right_ids = set(company.get(f"{right}_relation_ids") or [])
    if left_ids and right_ids and left_ids.intersection(right_ids):
        return True

    left_email = (company.get(f"{left}_email") or "").strip().lower()
    right_email = (company.get(f"{right}_email") or "").strip().lower()
    if left_email and right_email and left_email == right_email:
        return True

    return False


def filter_schedulable_companies(companies: list[dict]) -> list[dict]:
    out = []
    for c in companies:
        a = (c.get("contact_a_email") or "").strip()
        b = (c.get("contact_b_email") or "").strip()
        ar = c.get("contact_a_relation_ids") or []
        br = c.get("contact_b_relation_ids") or []
        if a or b or ar or br:
            out.append(c)
    return out


def trim_cohorts_to_company_count(
    cohorts: list[CohortRow],
    company_count: int,
) -> tuple[list[CohortRow], int]:
    """
    If cohort slots exceed available companies, drop slots from the end
    (latest start_day / sender order) so sum(company_count) == company_count.
    Returns (trimmed cohorts, number of slots removed).
    """
    total_slots = sum(c.company_count for c in cohorts)
    if total_slots <= company_count:
        return cohorts, 0

    ordered = sorted(
        cohorts, key=lambda c: (c.start_day, c.sender_email, c.touch_offsets)
    )
    keep_slots = company_count
    trimmed: list[CohortRow] = []
    used = 0
    for cohort in ordered:
        if used >= keep_slots:
            break
        take = min(cohort.company_count, keep_slots - used)
        if take > 0:
            trimmed.append(
                CohortRow(
                    sender_email=cohort.sender_email,
                    start_day=cohort.start_day,
                    company_count=take,
                    touch_offsets=cohort.touch_offsets,
                )
            )
            used += take
    return trimmed, total_slots - used


def assign_companies_to_cohorts(
    companies: list[dict],
    cohorts: list[CohortRow],
) -> list[dict]:
    """Assign concrete companies to cohort slots (priority order preserved)."""
    pool = list(companies)
    assigned: list[dict] = []
    idx = 0
    for cohort in sorted(
        cohorts, key=lambda c: (c.start_day, c.sender_email, c.touch_offsets)
    ):
        for _ in range(cohort.company_count):
            if idx >= len(pool):
                raise ValueError(
                    f"Not enough companies: need more at cohort {cohort.sender_email} day {cohort.start_day}"
                )
            c = pool[idx]
            idx += 1
            assigned.append(
                {
                    "company_id": c["company_id"],
                    "company_name": c.get("company_name", ""),
                    "sender_email": cohort.sender_email,
                    "start_day": cohort.start_day,
                    "contact_a_name": c.get("contact_a_name", ""),
                    "contact_a_email": c.get("contact_a_email", ""),
                    "contact_a_relation_ids": c.get("contact_a_relation_ids", []),
                    "contact_b_name": c.get("contact_b_name", ""),
                    "contact_b_email": c.get("contact_b_email", ""),
                    "contact_b_relation_ids": c.get("contact_b_relation_ids", []),
                    "touch_offsets": list(cohort.touch_offsets),
                }
            )
    return assigned


def expand_to_email_tasks(
    assigned: list[dict],
    config: ScheduleConfig,
    offsets: list[int] | None = None,
) -> list[dict]:
    tasks: list[dict] = []
    task_id = 1
    for row in assigned:
        start = int(row["start_day"])
        row_offsets = row.get("touch_offsets") or offsets or config.touch_offsets
        for touch_idx, offset in enumerate(row_offsets, start=1):
            send_day = start + offset
            rtype, remail, rname = pick_recipient(row, touch_idx)
            cc_emails = cc_emails_for_touch(row, touch_idx, config)
            rel_ids = (
                row.get("contact_b_relation_ids", [])
                if touch_idx >= 3
                else row.get("contact_a_relation_ids", [])
            )
            if not remail and not rel_ids:
                continue
            send_date = day_to_calendar(
                send_day,
                config.start_date,
                config.send_on_weekends,
            )
            tasks.append(
                {
                    "task_id": f"T{task_id:06d}",
                    "company_id": row["company_id"],
                    "company_name": row.get("company_name", ""),
                    "sender_email": row["sender_email"],
                    "touch_number": touch_idx,
                    "recipient_type": rtype,
                    "recipient_email": remail,
                    "recipient_name": rname,
                    "cc": ",".join(cc_emails),
                    "cc_emails": cc_emails,
                    "contact_a_relation_ids": row.get("contact_a_relation_ids", []),
                    "contact_b_relation_ids": row.get("contact_b_relation_ids", []),
                    "send_day": send_day,
                    "send_date": send_date.isoformat(),
                    "touch_offset": offset,
                    "status": "Scheduled",
                }
            )
            task_id += 1
    return tasks


def build_full_schedule(
    config: ScheduleConfig,
    result: SolveResult,
    companies: list[dict],
) -> tuple[list[dict], list[dict]]:
    schedulable = filter_schedulable_companies(companies)
    if len(schedulable) < config.total_companies:
        raise ValueError(
            f"Only {len(schedulable)} schedulable companies, need {config.total_companies}"
        )
    assigned = assign_companies_to_cohorts(schedulable[: config.total_companies], result.cohorts)
    tasks = expand_to_email_tasks(assigned, config)
    return assigned, tasks
