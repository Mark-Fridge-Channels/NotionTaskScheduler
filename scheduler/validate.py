from __future__ import annotations

from dataclasses import dataclass, field

from scheduler.model import ScheduleConfig, SolveResult


@dataclass
class ValidationIssue:
    code: str
    message: str
    context: dict = field(default_factory=dict)


@dataclass
class ValidationReport:
    ok: bool
    issues: list[ValidationIssue] = field(default_factory=list)

    def add(self, code: str, message: str, **context: object) -> None:
        self.issues.append(ValidationIssue(code=code, message=message, context=dict(context)))


def validate_cohort_solution(
    config: ScheduleConfig,
    result: SolveResult,
) -> ValidationReport:
    """Validate aggregate cohort schedule (before company assignment)."""
    report = ValidationReport(ok=True)

    total_starts = sum(result.start_matrix.values())
    if total_starts != config.total_companies:
        report.add(
            "TOTAL_COMPANIES",
            f"Sum of cohort starts {total_starts} != {config.total_companies}",
            expected=config.total_companies,
            actual=total_starts,
        )

    max_start = result.horizon_days - config.max_touch_offset
    for key, count in result.start_matrix.items():
        if count <= 0:
            continue
        aid = key[0]
        s = key[1]
        if s > max_start:
            report.add(
                "START_DAY_BOUND",
                f"Start day {s} exceeds max {max_start} for horizon {result.horizon_days}",
                account=aid,
                start_day=s,
            )

    for acc in config.accounts:
        aid = acc.account_id
        for d in range(1, result.horizon_days + 1):
            sent = result.send_matrix.get((aid, d), 0)
            cap = config.capacity(aid, d, result.horizon_days)
            if sent > cap:
                report.add(
                    "CAPACITY_EXCEEDED",
                    f"{aid} day {d}: sent {sent} > cap {cap}",
                    account=aid,
                    day=d,
                    sent=sent,
                    capacity=cap,
                )

    total_sent = sum(result.send_matrix.values())
    expected_emails = config.total_emails
    if total_sent != expected_emails:
        report.add(
            "TOTAL_EMAILS",
            f"Total sends {total_sent} != {expected_emails}",
            expected=expected_emails,
            actual=total_sent,
        )

    report.ok = len(report.issues) == 0
    return report


def validate_email_tasks(
    tasks: list[dict],
    config: ScheduleConfig,
    result: SolveResult,
) -> ValidationReport:
    """Validate expanded per-email task rows."""
    report = ValidationReport(ok=True)
    allowed_windows = config.touch_windows

    by_account_day: dict[tuple[str, int], int] = {}
    by_company_day: dict[tuple[str, int], int] = {}
    by_company: dict[str, list[dict]] = {}
    by_recipient_day: dict[tuple[str, int], int] = {}

    for t in tasks:
        key_ad = (t["sender_email"], int(t["send_day"]))
        by_account_day[key_ad] = by_account_day.get(key_ad, 0) + 1

        cid = t["company_id"]
        by_company.setdefault(cid, []).append(t)
        key_cd = (cid, int(t["send_day"]))
        by_company_day[key_cd] = by_company_day.get(key_cd, 0) + 1

        remail = t.get("recipient_email") or ""
        if remail:
            key_rd = (remail.lower(), int(t["send_day"]))
            by_recipient_day[key_rd] = by_recipient_day.get(key_rd, 0) + 1

    if len(tasks) != config.total_emails:
        report.add(
            "TASK_ROW_COUNT",
            f"Expected {config.total_emails} tasks, got {len(tasks)}",
        )

    for (aid, d), count in by_account_day.items():
        cap = config.capacity(aid, d, result.horizon_days)
        if count > cap:
            report.add(
                "TASK_CAPACITY",
                f"Tasks exceed cap: {aid} day {d}: {count} > {cap}",
                account=aid,
                day=d,
                count=count,
                capacity=cap,
            )

    for cid, rows in by_company.items():
        if len(rows) != len(allowed_windows):
            report.add("TOUCH_COUNT", f"Company {cid} has {len(rows)} touches", company_id=cid)
        senders = {r["sender_email"] for r in rows}
        if len(senders) > 1:
            report.add("MULTI_SENDER", f"Company {cid} multiple senders", company_id=cid)
        starts: set[int] = set()
        for r in rows:
            off = int(r.get("touch_offset", 0))
            starts.add(int(r["send_day"]) - off)
        if len(starts) > 1:
            report.add("MULTI_START", f"Company {cid} inconsistent start", company_id=cid)
        for r in rows:
            touch_i = int(r["touch_number"]) - 1
            off = int(r.get("touch_offset", 0))
            if off not in allowed_windows[touch_i]:
                report.add(
                    "TOUCH_WINDOW",
                    f"Company {cid} touch {touch_i+1} offset {off} not in {allowed_windows[touch_i]}",
                    company_id=cid,
                )

    for (cid, d), count in by_company_day.items():
        if count > 1:
            report.add(
                "COMPANY_SAME_DAY",
                f"Company {cid} has {count} emails on day {d}",
                company_id=cid,
                day=d,
            )

    for (email, d), count in by_recipient_day.items():
        if count > 1:
            report.add(
                "RECIPIENT_SAME_DAY",
                f"Recipient {email} has {count} emails on day {d}",
                recipient_email=email,
                day=d,
            )

    report.ok = len(report.issues) == 0
    return report


def validate_schedule(
    config: ScheduleConfig,
    result: SolveResult,
    tasks: list[dict] | None = None,
) -> ValidationReport:
    cohort_report = validate_cohort_solution(config, result)
    if not tasks:
        return cohort_report
    task_report = validate_email_tasks(tasks, config, result)
    merged = ValidationReport(
        ok=cohort_report.ok and task_report.ok,
        issues=cohort_report.issues + task_report.issues,
    )
    return merged
