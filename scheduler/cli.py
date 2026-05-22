from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from scheduler.assign import build_full_schedule
from scheduler.companies import (
    generate_placeholder_companies,
    load_companies_csv,
    sort_companies,
)
from scheduler.config_loader import (
    build_schedule_config,
    generate_sample_accounts,
    load_yaml_config,
)
from scheduler.export import (
    build_tasks_from_cohorts,
    cohorts_from_csv,
    enrich_tasks_for_export,
    write_email_tasks_csv,
)
from scheduler.model import (
    ScheduleConfig,
    solve_cohort_schedule,
    theoretical_lower_bound_days,
    utilization_report,
)
from scheduler.validate import validate_schedule


def _write_cohorts(path: Path, result) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "sender_email",
                "start_day",
                "company_count",
                "touch_2_offset",
                "touch_3_offset",
                "touch_1_day",
                "touch_2_day",
                "touch_3_day",
            ],
        )
        w.writeheader()
        for c in result.cohorts:
            offs = c.touch_offsets
            w.writerow(
                {
                    "sender_email": c.sender_email,
                    "start_day": c.start_day,
                    "company_count": c.company_count,
                    "touch_2_offset": offs[1],
                    "touch_3_offset": offs[2],
                    "touch_1_day": c.touch_1_day,
                    "touch_2_day": c.touch_2_day,
                    "touch_3_day": c.touch_3_day,
                }
            )


def _write_utilization(path: Path, result, config: ScheduleConfig) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["sender_email", "day", "sent", "capacity", "unused", "utilization"],
        )
        w.writeheader()
        for row in utilization_report(result, config):
            w.writerow(row)


def _load_companies(
    config: ScheduleConfig,
    companies_path: Path | None,
    *,
    allow_placeholder: bool = False,
) -> list[dict]:
    path = companies_path
    if path is None and config.companies_file:
        path = Path(config.companies_file)
    if path is not None:
        if path.is_file():
            return sort_companies(load_companies_csv(path))
        if not allow_placeholder:
            raise FileNotFoundError(f"公司列表不存在: {path}")
    if allow_placeholder:
        print(
            f"使用占位公司数据 {config.total_companies} 条（--placeholder-companies）"
        )
        return generate_placeholder_companies(config.total_companies)
    raise FileNotFoundError(
        "未指定公司列表。请使用 --companies path/to/companies.csv "
        "或在 config 中设置 data.companies_file，或 --placeholder-companies 预览格式"
    )


def _export_email_tasks(
    config: ScheduleConfig,
    result,
    companies: list[dict],
    output_dir: Path,
    *,
    include_internal: bool = False,
) -> int:
    _, tasks = build_full_schedule(config, result, companies)
    by_id = {c["company_id"]: c for c in companies}
    tasks = enrich_tasks_for_export(tasks, by_id, config, config.email_templates)

    task_report = validate_schedule(config, result, tasks)
    write_email_tasks_csv(
        output_dir / "email_tasks.csv",
        tasks,
        chinese_headers=True,
        include_internal=include_internal,
    )
    write_email_tasks_csv(
        output_dir / "email_tasks_full.csv",
        tasks,
        chinese_headers=True,
        include_internal=True,
    )
    print(
        f"Wrote {output_dir}/email_tasks.csv ({len(tasks)} 行), "
        f"email_tasks_full.csv (含内部字段)"
    )
    if not task_report.ok:
        print("Task validation issues:")
        for issue in task_report.issues[:10]:
            print(f"  [{issue.code}] {issue.message}")
    return len(tasks)


def cmd_analyze(config: ScheduleConfig) -> int:
    lb = theoretical_lower_bound_days(config)
    total_cap = sum(a.daily_capacity for a in config.accounts)
    print("=== 排班可行性粗算 ===")
    print(f"账号数: {config.num_accounts}")
    print(f"公司数: {config.total_companies}")
    print(f"总邮件数: {config.total_emails}")
    print(f"每日总容量 Σ cap[a]: {total_cap}")
    print(f"理论最短天数下界 ceil(12090/Σcap): {lb}")
    print(f"Touch offsets: {config.touch_offsets}")
    print(f"周末发信: {config.send_on_weekends}")
    caps = [a.daily_capacity for a in config.accounts]
    if caps:
        print(f"单账号容量范围: {min(caps)} ~ {max(caps)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="47-mailbox email cohort scheduler")
    parser.add_argument("--config", type=Path, help="YAML config path")
    parser.add_argument("--sample-47", action="store_true", help="Use 47 generated accounts (5-8 cap)")
    parser.add_argument("--analyze-only", action="store_true", help="Print bounds only, no solve")
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--min-horizon", type=int, default=None)
    parser.add_argument("--max-horizon", type=int, default=None)
    parser.add_argument(
        "--companies",
        type=Path,
        help="公司联系人 CSV（列见 data/companies.example.csv）",
    )
    parser.add_argument(
        "--export-tasks",
        action="store_true",
        help="求解后导出邮件明细 email_tasks.csv（需 --companies 或 config.data.companies_file）",
    )
    parser.add_argument(
        "--export-only",
        action="store_true",
        help="仅从已有 cohorts.csv 导出邮件明细，不重新求解",
    )
    parser.add_argument(
        "--cohorts",
        type=Path,
        default=Path("output/cohorts.csv"),
        help="--export-only 时使用的 cohorts.csv",
    )
    parser.add_argument(
        "--tasks-internal-cols",
        action="store_true",
        help="email_tasks_full.csv 已默认包含内部列；保留此参数兼容",
    )
    parser.add_argument(
        "--placeholder-companies",
        action="store_true",
        help="无 CSV 时用占位公司数据导出（仅预览列格式）",
    )
    parser.add_argument(
        "--init-companies-csv",
        type=Path,
        metavar="PATH",
        help="生成占位公司 CSV（默认 data/companies.csv，4030 行）后退出",
    )
    parser.add_argument(
        "--inspect-notion",
        action="store_true",
        help="查询 Entity / InteractionLOG 数据库字段并写入 output/notion_schema.json",
    )
    parser.add_argument(
        "--push-notion",
        action="store_true",
        help="从 Notion Entity 拉取公司、分配 UTC Trigger Time、写入 InteractionLOG",
    )
    parser.add_argument(
        "--notion-dry-run",
        action="store_true",
        help="--push-notion 时不实际创建页面（仅准备任务）",
    )
    parser.add_argument(
        "--notion-limit",
        type=int,
        default=None,
        help="--push-notion 最多写入条数（测试用）",
    )
    parser.add_argument(
        "--fresh-notion-push",
        action="store_true",
        help="清空 output/notion_push_state.json 后重新写入（慎用，会重复创建 Notion 页）",
    )
    parser.add_argument(
        "--no-resume-notion-push",
        action="store_true",
        help="不使用推送断点文件，每条任务都尝试 pages.create",
    )
    parser.add_argument(
        "--assign-trigger-times",
        action="store_true",
        help="为 output/email_tasks 分配 UTC 触发时间并导出 CSV（不需 Notion 写入）",
    )
    parser.add_argument(
        "--resolve-person-emails",
        action="store_true",
        help="--push-notion 时强制重新拉 Key Person（默认 cc_enabled 时用本地缓存）",
    )
    parser.add_argument(
        "--build-person-cache",
        action="store_true",
        help="仅批量拉取 Key Person 写入 person_cache.json，不写 Notion",
    )
    parser.add_argument(
        "--refresh-person-cache",
        action="store_true",
        help="与 --build-person-cache 联用：忽略已有缓存，重新从 Notion 拉取",
    )
    parser.add_argument(
        "--append-first-body-to-second",
        action="store_true",
        help="把同 Entity 的第1封 Outreach Body 追加到第2封 Outreach Body",
    )
    parser.add_argument(
        "--apply-append-first-body",
        action="store_true",
        help="与 --append-first-body-to-second 联用：实际更新 Notion（默认 dry-run）",
    )
    parser.add_argument(
        "--rewrite-appended-first-body",
        action="store_true",
        help="与 --append-first-body-to-second 联用：重写已追加过的引用段",
    )
    parser.add_argument(
        "--gmail-quote-html",
        action="store_true",
        help="与 --append-first-body-to-second 联用：生成 Gmail blockquote HTML",
    )
    args = parser.parse_args(argv)

    if args.sample_47:
        raw = {
            "schedule": {
                "total_companies": 4030,
                "touch_windows": [[0], [2, 3], [6, 7]],
                "horizon_search_extra_days": 25,
                "solver_timeout_seconds": 180,
            },
            "calendar": {"send_on_weekends": True, "start_date": "2026-05-19"},
            "accounts": generate_sample_accounts(47, 5, 8),
        }
        config = build_schedule_config(raw)
    elif args.config:
        raw = load_yaml_config(args.config)
        config = build_schedule_config(raw)
    else:
        parser.error("Provide --config or --sample-47")
        return 2

    if args.build_person_cache:
        from dotenv import load_dotenv
        from scheduler.notion_sync import run_build_person_cache

        load_dotenv()
        if not args.config:
            parser.error("--build-person-cache requires --config")
            return 2
        stats = run_build_person_cache(raw, refresh=args.refresh_person_cache)
        complete = stats.get("complete", True)
        status = "完整" if complete else "未完整（可再次运行同一命令续拉）"
        print(
            f"Key Person 缓存: {stats['person_count']} 人 -> {stats['cache_file']}（{status}）"
        )
        return 0

    if args.inspect_notion:
        from dotenv import load_dotenv
        from scheduler.notion_sync import run_inspect

        load_dotenv()
        out = args.output_dir / "notion_schema.json"
        args.output_dir.mkdir(parents=True, exist_ok=True)
        data = run_inspect(raw, out)
        print(f"Wrote {out}")
        if data.get("interaction_log_database_inferred"):
            dbid = data["interaction_log_database_inferred"]["id"]
            print(f"Inferred InteractionLOG database_id: {dbid}")
            print("  -> 填入 config notion.interaction_log_database_id")
        return 0

    if args.append_first_body_to_second:
        from dotenv import load_dotenv
        from scheduler.notion.thread_body import run_append_first_touch_body

        load_dotenv()
        if not args.config:
            parser.error("--append-first-body-to-second requires --config")
            return 2
        stats = run_append_first_touch_body(
            raw,
            dry_run=not args.apply_append_first_body,
            limit=args.notion_limit,
            rewrite_existing=args.rewrite_appended_first_body,
            html_quote=args.gmail_quote_html,
        )
        mode = "dry-run" if not args.apply_append_first_body else "updated Notion"
        print(f"{mode}: {stats}")
        return 0

    if args.push_notion:
        from dotenv import load_dotenv
        from scheduler.notion_sync import run_full_notion_push

        load_dotenv()
        cohorts_path = args.cohorts if args.cohorts.exists() else None
        if not args.config:
            parser.error("--push-notion requires --config")
            return 2
        stats = run_full_notion_push(
            args.config,
            use_existing_cohorts=cohorts_path,
            dry_run=args.notion_dry_run,
            limit=args.notion_limit,
            resolve_person_emails=args.resolve_person_emails,
            resume_push=not args.no_resume_notion_push,
            fresh_push=args.fresh_notion_push,
        )
        print(stats)
        return 0

    if args.assign_trigger_times:
        from dotenv import load_dotenv
        import csv
        from scheduler.notion.config import load_notion_config
        from scheduler.notion_sync import prepare_tasks_with_triggers
        from scheduler.export import write_email_tasks_csv, enrich_tasks_for_export

        load_dotenv()
        ncfg = load_notion_config(raw.get("notion"))
        if not ncfg:
            print("需要 notion 配置与 NOTION_API_KEY", file=sys.stderr)
            return 1
        path = args.output_dir / "email_tasks_full.csv"
        if not path.exists():
            print(f"缺少 {path}，请先 --export-tasks", file=sys.stderr)
            return 1
        tasks = list(csv.DictReader(path.open(encoding="utf-8-sig")))
        for t in tasks:
            if "send_date" not in t and "发信时间" in t:
                t["send_date"] = t["发信时间"][:10]
            t["touch_number"] = int(t.get("touch_number") or 1)
        tasks = prepare_tasks_with_triggers(tasks, ncfg)
        write_email_tasks_csv(args.output_dir / "email_tasks.csv", tasks)
        print(f"Updated trigger times for {len(tasks)} tasks")
        return 0

    if args.init_companies_csv is not None:
        from scheduler.companies import COMPANY_CSV_FIELDS, generate_placeholder_companies

        out = args.init_companies_csv
        out.parent.mkdir(parents=True, exist_ok=True)
        rows = generate_placeholder_companies(config.total_companies)
        with out.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=COMPANY_CSV_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"已生成 {out}（{len(rows)} 行），请替换为真实联系人后导出")
        return 0

    args.output_dir.mkdir(parents=True, exist_ok=True)

    if args.export_only:
        try:
            companies = _load_companies(
                config, args.companies, allow_placeholder=args.placeholder_companies
            )
        except FileNotFoundError as e:
            print(f"导出失败: {e}", file=sys.stderr)
            return 1
        cohorts = cohorts_from_csv(args.cohorts)
        tasks = build_tasks_from_cohorts(
            config, cohorts, companies, config.email_templates
        )
        write_email_tasks_csv(
            args.output_dir / "email_tasks.csv", tasks, chinese_headers=True
        )
        write_email_tasks_csv(
            args.output_dir / "email_tasks_full.csv",
            tasks,
            chinese_headers=True,
            include_internal=True,
        )
        print(f"从 {args.cohorts} 导出 {len(tasks)} 条 -> {args.output_dir}/email_tasks.csv")
        return 0

    if args.analyze_only:
        return cmd_analyze(config)

    print("Solving for minimum horizon...")
    result = solve_cohort_schedule(config, args.min_horizon, args.max_horizon)
    report = validate_schedule(config, result)
    print(f"Horizon H = {result.horizon_days} (lower bound {result.lower_bound_days})")
    print(f"Cohort validation: {'OK' if report.ok else 'FAILED'}")
    if not report.ok:
        for issue in report.issues:
            print(f"  [{issue.code}] {issue.message}")

    _write_cohorts(args.output_dir / "cohorts.csv", result)
    _write_utilization(args.output_dir / "utilization.csv", result, config)

    summary = {
        "horizon_days": result.horizon_days,
        "lower_bound_days": result.lower_bound_days,
        "num_accounts": config.num_accounts,
        "total_companies": config.total_companies,
        "cohort_validation_ok": report.ok,
        "send_on_weekends": config.send_on_weekends,
    }
    (args.output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(f"Wrote {args.output_dir}/cohorts.csv, utilization.csv, summary.json")

    if args.export_tasks:
        try:
            companies = _load_companies(
                config, args.companies, allow_placeholder=args.placeholder_companies
            )
        except FileNotFoundError as e:
            print(f"导出失败: {e}", file=sys.stderr)
            return 1
        _export_email_tasks(
            config,
            result,
            companies,
            args.output_dir,
            include_internal=args.tasks_internal_cols,
        )

    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
