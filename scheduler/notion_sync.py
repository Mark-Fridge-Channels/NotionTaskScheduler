from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from notion_client import Client

from scheduler.assign import build_full_schedule, trim_cohorts_to_company_count
from scheduler.companies import sort_companies
from scheduler.config_loader import build_schedule_config, load_yaml_config
from scheduler.export import build_tasks_from_cohorts, cohorts_from_csv, enrich_tasks_for_export
from scheduler.model import solve_cohort_schedule
from scheduler.notion.config import NotionConfig, load_notion_config
from scheduler.notion.entities import iter_entity_pages
from scheduler.notion.interaction_log import push_tasks_to_interaction_log
from scheduler.notion.push_state import clear_push_state
from scheduler.notion.persons import (
    build_person_cache,
    enrich_companies_with_person_details,
    load_person_cache_file,
    parse_year_month,
)
from scheduler.notion.schema import dump_schema, write_schema_report
from scheduler.trigger_time import assign_trigger_times_utc


def _person_month_range(ncfg: NotionConfig) -> tuple[tuple[int, int], tuple[int, int]]:
    return (
        parse_year_month(ncfg.person_fetch_month_start),
        parse_year_month(ncfg.person_fetch_month_end),
    )


def get_client(config: NotionConfig) -> Client:
    return Client(auth=config.api_key, timeout_ms=config.request_timeout_ms)


def fetch_companies_from_notion(
    config: NotionConfig,
    *,
    resolve_persons: bool = False,
) -> list[dict]:
    client = get_client(config)
    companies = list(iter_entity_pages(client, config))
    companies = sort_companies(companies)
    if resolve_persons:
        unique_ids = {
            pid
            for c in companies
            for pid in (c.get("contact_a_relation_ids") or [])
            + (c.get("contact_b_relation_ids") or [])
        }
        print(
            f"CC 需要邮箱：涉及 {len(unique_ids)} 个 Key Person，"
            f"将批量查询库（非逐个 retrieve）…",
            flush=True,
        )
        month_start, month_end = _person_month_range(config)
        companies = enrich_companies_with_person_details(
            client,
            companies,
            database_id=config.key_person_database_id,
            cache_file=config.person_cache_file,
            page_size=config.person_query_page_size,
            pause_seconds=max(config.write_batch_pause_seconds, 0.35),
            month_start=month_start,
            month_end=month_end,
        )
    return companies


def prepare_tasks_with_triggers(
    tasks: list[dict],
    notion_config: NotionConfig,
) -> list[dict]:
    tasks = assign_trigger_times_utc(tasks, notion_config)
    utc = ZoneInfo(notion_config.schedule_timezone)
    for t in tasks:
        if t.get("trigger_time_utc"):
            t["trigger_time_utc_dt"] = datetime.fromisoformat(t["trigger_time_utc"]).replace(
                tzinfo=utc
            )
    return tasks


def run_build_person_cache(
    raw: dict,
    *,
    refresh: bool = False,
) -> dict:
    """仅批量拉取 Key Person 库并写入 person_cache_file，不写 InteractionLOG。"""
    ncfg = load_notion_config(raw.get("notion"))
    if not ncfg:
        raise ValueError("Set NOTION_API_KEY and notion: section in config")
    client = get_client(ncfg)
    month_start, month_end = _person_month_range(ncfg)
    cache = build_person_cache(
        client,
        database_id=ncfg.key_person_database_id,
        cache_file=ncfg.person_cache_file,
        use_cache_file=True,
        refresh=refresh,
        page_size=ncfg.person_query_page_size,
        pause_seconds=max(ncfg.write_batch_pause_seconds, 0.35),
        month_start=month_start,
        month_end=month_end,
    )
    _, meta = load_person_cache_file(ncfg.person_cache_file)
    return {
        "person_count": len(cache),
        "cache_file": ncfg.person_cache_file,
        "database_id": ncfg.key_person_database_id,
        "refreshed": refresh,
        "complete": meta.get("complete", True),
    }


def run_inspect(raw: dict, output_path: Path) -> dict:
    ncfg = load_notion_config(raw.get("notion"))
    if not ncfg:
        raise ValueError("Set NOTION_API_KEY and notion: section in config")
    client = get_client(ncfg)
    sample_id = ncfg.sample_log_page_id
    if sample_id:
        sample_id = sample_id.replace("-", "")
        if len(sample_id) == 32:
            sample_id = (
                f"{sample_id[:8]}-{sample_id[8:12]}-{sample_id[12:16]}-"
                f"{sample_id[16:20]}-{sample_id[20:]}"
            )
    data = dump_schema(
        client,
        entity_database_id=ncfg.entity_database_id,
        interaction_log_database_id=ncfg.interaction_log_database_id or None,
        sample_log_page_id=sample_id,
    )
    write_schema_report(data, str(output_path))
    return data


def run_full_notion_push(
    config_path: Path,
    *,
    use_existing_cohorts: Path | None = None,
    dry_run: bool = False,
    limit: int | None = None,
    skip_solve: bool = False,
    resolve_person_emails: bool = False,
    resume_push: bool = True,
    fresh_push: bool = False,
) -> dict:
    load_dotenv()
    raw = load_yaml_config(config_path)
    sched = build_schedule_config(raw)
    ncfg = load_notion_config(raw.get("notion"))
    if not ncfg:
        raise ValueError("NOTION_API_KEY not set or notion config missing")

    needs_cc_emails = sched.cc_enabled and any(sched.cc_rules.values())
    companies = fetch_companies_from_notion(
        ncfg, resolve_persons=resolve_person_emails or needs_cc_emails
    )
    schedulable = [
        c
        for c in companies
        if (c.get("contact_a_email") or c.get("contact_b_email")
            or c.get("contact_a_relation_ids") or c.get("contact_b_relation_ids"))
    ]
    companies = schedulable
    sched.total_companies = len(companies)

    if use_existing_cohorts:
        cohorts = cohorts_from_csv(use_existing_cohorts)
        cohort_total = sum(c.company_count for c in cohorts)
        if cohort_total > len(companies):
            cohorts, dropped = trim_cohorts_to_company_count(cohorts, len(companies))
            print(
                f"警告: cohorts 需要 {cohort_total} 家，Notion 可排程 {len(companies)} 家，"
                f"已裁减 {dropped} 个 cohort 名额以匹配",
                flush=True,
            )
        from scheduler.model import compute_send_matrix, SolveResult, theoretical_lower_bound_days

        max_day = max(c.touch_3_day for c in cohorts)
        start_matrix = {}
        for c in cohorts:
            start_matrix[(c.sender_email, c.start_day, c.touch_offsets)] = c.company_count
        result = SolveResult(
            horizon_days=max_day,
            feasible=True,
            cohorts=cohorts,
            start_matrix=start_matrix,
            send_matrix=compute_send_matrix(sched, max_day, start_matrix),
            lower_bound_days=theoretical_lower_bound_days(sched),
            flexible_touches=True,
        )
        tasks = build_tasks_from_cohorts(sched, cohorts, companies, sched.email_templates)
    elif skip_solve:
        raise ValueError("Provide --cohorts or run solver")
    else:
        result = solve_cohort_schedule(sched)
        _, tasks = build_full_schedule(sched, result, companies)

    by_id = {c["company_id"]: c for c in companies}
    for t in tasks:
        ent = by_id.get(t.get("company_id", ""), {})
        t["notion_entity_id"] = ent.get("notion_entity_id", t.get("company_id"))
        t["company_name"] = ent.get("company_name", t.get("company_name", ""))
        t["contact_a_relation_ids"] = ent.get("contact_a_relation_ids", [])
        t["contact_b_relation_ids"] = ent.get("contact_b_relation_ids", [])

    if not tasks:
        with_email = sum(
            1 for c in companies if c.get("contact_a_email") or c.get("contact_b_email")
        )
        with_rel = sum(
            1 for c in companies
            if c.get("contact_a_relation_ids") or c.get("contact_b_relation_ids")
        )
        raise ValueError(
            f"未生成任何邮件任务（tasks=0）。可排程公司={len(companies)}，"
            f"有邮箱={with_email}，有联系人 relation={with_rel}。"
            "请确认 Entity 的 Frist Contact / Second Contact 已关联 Key Person。"
        )

    tasks = enrich_tasks_for_export(tasks, by_id, sched, sched.email_templates)
    tasks = prepare_tasks_with_triggers(tasks, ncfg)

    out_dir = Path("output")
    out_dir.mkdir(exist_ok=True)
    from scheduler.export import write_email_tasks_csv

    write_email_tasks_csv(out_dir / "email_tasks.csv", tasks)
    write_email_tasks_csv(
        out_dir / "email_tasks_full.csv", tasks, include_internal=True
    )

    client = get_client(ncfg)
    if fresh_push and not dry_run:
        clear_push_state(ncfg.push_state_file)
        print(f"  已清空推送记录: {ncfg.push_state_file}", flush=True)
    stats = push_tasks_to_interaction_log(
        client,
        ncfg,
        tasks,
        dry_run=dry_run,
        limit=limit,
        resume=resume_push,
        push_state_path=ncfg.push_state_file,
    )
    return {
        "companies": len(companies),
        "tasks": len(tasks),
        "notion_stats": stats,
        "dry_run": dry_run,
        "tasks_csv": str(out_dir / "email_tasks.csv"),
        "push_state_file": ncfg.push_state_file,
    }
