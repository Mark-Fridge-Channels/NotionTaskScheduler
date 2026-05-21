from __future__ import annotations

import json
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterator

import httpx
from notion_client import APIResponseError, Client

from scheduler.notion.api_compat import query_database
from scheduler.notion.schema import _rich_text_plain

# Key Person 库（可从 Entity 的 Frist Contact relation 推断）
DEFAULT_KEY_PERSON_DATABASE_ID = "35d9166f-d9fd-8005-9172-fea1f413b9a0"

NOTION_QUERY_RESULT_LIMIT = 10_000
PERSON_CACHE_FETCH_VERSION = 2
_STALL_SHARDS_TO_STOP = 2
_SORT_LAST_EDITED = [{"timestamp": "last_edited_time", "direction": "ascending"}]
_SORT_CREATED = [{"timestamp": "created_time", "direction": "ascending"}]


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, APIResponseError):
        if exc.code == "rate_limited":
            return True
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return status in (502, 503, 504)
    if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadTimeout, httpx.ConnectError)):
        return True
    return False


def _call_with_retry(fn, *, max_retries: int = 6, base_sleep: float = 1.0):
    last_err: BaseException | None = None
    for attempt in range(max_retries):
        try:
            return fn()
        except BaseException as exc:
            last_err = exc
            if _retryable(exc) and attempt < max_retries - 1:
                time.sleep(base_sleep * (2**attempt))
                continue
            raise
    raise last_err  # type: ignore[misc]


def _query_limit_reached(resp: dict[str, Any]) -> bool:
    status = resp.get("request_status") or {}
    if status.get("type") == "incomplete":
        return status.get("incomplete_reason") == "query_result_limit_reached"
    return False


def _timestamp_on_or_after_filter(iso_time: str) -> dict[str, Any]:
    return {
        "timestamp": "last_edited_time",
        "last_edited_time": {"on_or_after": iso_time},
    }


def _timestamp_after_filter(iso_time: str) -> dict[str, Any]:
    return {
        "timestamp": "last_edited_time",
        "last_edited_time": {"after": iso_time},
    }


def _created_time_range_filter(start: str, end: str) -> dict[str, Any]:
    """按创建时间半开区间 [start, end) 切分，每段通常远小于 1 万条。"""
    return {
        "and": [
            {"timestamp": "created_time", "created_time": {"on_or_after": start}},
            {"timestamp": "created_time", "created_time": {"before": end}},
        ]
    }


def _format_month_range(
    month_start: tuple[int, int],
    month_end: tuple[int, int],
) -> tuple[str, str]:
    return (
        f"{month_start[0]}-{month_start[1]:02d}",
        f"{month_end[0]}-{month_end[1]:02d}",
    )


def cache_is_trusted(
    meta: dict[str, Any],
    cache: dict[str, dict[str, str]],
    month_start: tuple[int, int],
    month_end: tuple[int, int],
) -> tuple[bool, str]:
    """旧版 1 万条且 complete=true 的缓存不可信，需重新拉取。"""
    if not meta.get("complete"):
        return False, "未标记完整"
    if meta.get("fetch_version") != PERSON_CACHE_FETCH_VERSION:
        return False, "缓存版本过旧（将按 2026-04 起分月/拆周重拉）"
    n = len(cache)
    if n != meta.get("person_count"):
        return False, f"meta 人数 {meta.get('person_count')} 与实有 {n} 不一致"
    ms, me = _format_month_range(month_start, month_end)
    if meta.get("month_start") != ms or meta.get("month_end") != me:
        return (
            False,
            f"月份范围与配置不符（缓存 {meta.get('month_start')}～{meta.get('month_end')}，"
            f"配置 {ms}～{me}）",
        )
    if n >= NOTION_QUERY_RESULT_LIMIT and not meta.get("had_subdivision"):
        return (
            False,
            f"人数恰为 Notion 单次上限 {NOTION_QUERY_RESULT_LIMIT}，"
            "未记录拆周拉取，可能缺 2026-05 等数据",
        )
    return True, ""


def parse_year_month(value: str) -> tuple[int, int]:
    """解析 YYYY-MM，如 2026-04。"""
    parts = value.strip().split("-")
    if len(parts) != 2:
        raise ValueError(f"无效年月格式（应为 YYYY-MM）: {value!r}")
    return int(parts[0]), int(parts[1])


def _day_windows(
    start_iso: str,
    end_iso: str,
    *,
    step_days: int = 7,
) -> Iterator[tuple[str, str]]:
    """半开区间 [start, end) 按 step_days 切分。"""
    cur = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    step = max(1, step_days)
    while cur < end:
        nxt = min(cur + timedelta(days=step), end)
        yield cur.isoformat(), nxt.isoformat()
        cur = nxt


def _month_windows(
    start: tuple[int, int] = (2026, 4),
    end: tuple[int, int] = (2027, 6),
) -> Iterator[tuple[str, str]]:
    y, m = start
    ey, em = end
    while (y, m) <= (ey, em):
        start_iso = date(y, m, 1).isoformat()
        if m == 12:
            end_iso = date(y + 1, 1, 1).isoformat()
        else:
            end_iso = date(y, m + 1, 1).isoformat()
        yield start_iso, end_iso
        if m == 12:
            y, m = y + 1, 1
        else:
            m += 1


def _page_last_edited(page: dict[str, Any]) -> str:
    return (page.get("last_edited_time") or "").strip()


def profile_from_page(page: dict[str, Any]) -> dict[str, str]:
    page_id = page.get("id", "")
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
    return {
        "name": name,
        "email": email,
        "page_id": page_id,
        "last_edited_time": _page_last_edited(page),
    }


def _checkpoint_from_cache(cache: dict[str, dict[str, str]]) -> str | None:
    times = [p.get("last_edited_time", "") for p in cache.values() if p.get("last_edited_time")]
    return max(times) if times else None


def _merge_pages_into_cache(
    cache: dict[str, dict[str, str]], pages: list[dict[str, Any]]
) -> int:
    added = 0
    for page in pages:
        prof = profile_from_page(page)
        pid = prof["page_id"]
        if not pid:
            continue
        if pid not in cache:
            added += 1
        cache[pid] = prof
    return added


def _paginate_shard(
    client: Client,
    database_id: str,
    *,
    time_filter: dict[str, Any] | None,
    page_size: int,
    pause_seconds: float,
    sorts: list[dict[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """拉取一段查询（≤10000 条）。返回 (pages, limit_reached)。"""
    pages: list[dict[str, Any]] = []
    cursor = None
    limit_reached = False
    sorts = sorts or _SORT_LAST_EDITED

    while True:
        kwargs: dict[str, Any] = {
            "start_cursor": cursor,
            "page_size": page_size,
            "sorts": sorts,
        }
        if time_filter:
            kwargs["filter"] = time_filter

        def _query(kw=kwargs):
            return query_database(client, database_id, **kw)

        resp = _call_with_retry(_query)
        batch = resp.get("results", [])
        pages.extend(batch)

        if _query_limit_reached(resp):
            limit_reached = True
            break
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
        if pause_seconds:
            time.sleep(pause_seconds)

    return pages, limit_reached


def _range_label(start: str, end: str) -> str:
    if len(start) >= 7 and start[:7] == end[:7] and end.endswith("-01"):
        return start[:7]
    if start[:10] == end[:10]:
        return start[:10]
    return f"{start[:10]}～{end[:10]}"


def _load_created_range(
    client: Client,
    database_id: str,
    cache: dict[str, dict[str, str]],
    start: str,
    end: str,
    *,
    page_size: int,
    pause_seconds: float,
    depth: int = 0,
    subdivision_flag: list[bool] | None = None,
) -> None:
    """拉取 created_time ∈ [start, end)；超 1 万条时自动拆周/拆日。"""
    filt = _created_time_range_filter(start, end)
    pages, limit_reached = _paginate_shard(
        client,
        database_id,
        time_filter=filt,
        page_size=page_size,
        pause_seconds=pause_seconds,
        sorts=_SORT_CREATED,
    )
    before = len(cache)
    _merge_pages_into_cache(cache, pages)
    added = len(cache) - before
    label = _range_label(start, end)
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days

    if not limit_reached:
        if added:
            print(f"  {label}: +{added}，累计 {len(cache)} 人", flush=True)
        return

    if days <= 1:
        print(
            f"  警告: {label} 单日仍超 {NOTION_QUERY_RESULT_LIMIT} 条，"
            f"已写入 {added} 条，可能仍有遗漏",
            flush=True,
        )
        return

    if depth > 12:
        print(f"  警告: {label} 拆分过深，停止", flush=True)
        return

    if subdivision_flag is not None:
        subdivision_flag[0] = True
    step = 7 if days > 7 else 1
    subs = list(_day_windows(start, end, step_days=step))
    unit = "周" if step == 7 else "日"
    print(
        f"  {label} 触达 {NOTION_QUERY_RESULT_LIMIT} 条上限（本段 +{added}），"
        f"拆为 {len(subs)} 个{unit}窗口…",
        flush=True,
    )
    for s, e in subs:
        _load_created_range(
            client,
            database_id,
            cache,
            s,
            e,
            page_size=page_size,
            pause_seconds=pause_seconds,
            depth=depth + 1,
            subdivision_flag=subdivision_flag,
        )
        if pause_seconds:
            time.sleep(pause_seconds * 0.5)


def bulk_load_person_cache_by_created_months(
    client: Client,
    database_id: str,
    *,
    page_size: int = 100,
    pause_seconds: float = 0.35,
    initial_cache: dict[str, dict[str, str]] | None = None,
    month_start: tuple[int, int] = (2026, 4),
    month_end: tuple[int, int] = (2027, 6),
) -> tuple[dict[str, dict[str, str]], bool, bool]:
    """按 created_time 分月查询，规避单次 1 万条上限与 last_edited 续拉死循环。"""
    cache: dict[str, dict[str, str]] = dict(initial_cache or {})
    subdivision_used: list[bool] = [False]
    windows = list(_month_windows(month_start, month_end))
    print(
        f"  按创建月份拉取 Key Person（{month_start[0]}-{month_start[1]:02d} ～ "
        f"{month_end[0]}-{month_end[1]:02d}，{len(windows)} 个月窗口）…",
        flush=True,
    )

    for idx, (start, end) in enumerate(windows, 1):
        _load_created_range(
            client,
            database_id,
            cache,
            start,
            end,
            page_size=page_size,
            pause_seconds=pause_seconds,
            subdivision_flag=subdivision_used,
        )
        if pause_seconds:
            time.sleep(pause_seconds)

    print(f"  Key Person 拉取完成，共 {len(cache)} 人", flush=True)
    return cache, True, subdivision_used[0]


def bulk_load_person_cache(
    client: Client,
    database_id: str,
    *,
    page_size: int = 100,
    pause_seconds: float = 0.35,
    initial_cache: dict[str, dict[str, str]] | None = None,
    start_checkpoint: str | None = None,
    use_monthly_shards: bool = True,
    month_start: tuple[int, int] = (2026, 4),
    month_end: tuple[int, int] = (2027, 6),
) -> tuple[dict[str, dict[str, str]], bool, bool]:
    """
    拉取 Key Person 库。默认按 created_time 分月，避免 1 万条上限后的死循环。

    返回 (cache, complete, had_subdivision)。
    """
    if use_monthly_shards:
        return bulk_load_person_cache_by_created_months(
            client,
            database_id,
            page_size=page_size,
            pause_seconds=pause_seconds,
            initial_cache=initial_cache,
            month_start=month_start,
            month_end=month_end,
        )

    cache: dict[str, dict[str, str]] = dict(initial_cache or {})
    time_filter = (
        _timestamp_after_filter(start_checkpoint)
        if start_checkpoint
        else None
    )
    shard = 0
    complete = False
    stall_shards = 0

    while True:
        shard += 1
        if shard == 1 and not start_checkpoint:
            label = "第 1 段"
        elif shard == 1 and start_checkpoint:
            label = f"续拉（> {start_checkpoint[:19]}）"
        else:
            label = f"第 {shard} 段（> {start_checkpoint[:19] if start_checkpoint else '?'})"

        pages, limit_reached = _paginate_shard(
            client,
            database_id,
            time_filter=time_filter,
            page_size=page_size,
            pause_seconds=pause_seconds,
        )
        before = len(cache)
        _merge_pages_into_cache(cache, pages)
        added = len(cache) - before

        print(
            f"  Key Person {label}: 本段 {len(pages)} 条，"
            f"新增 {added}，累计 {len(cache)} 人",
            flush=True,
        )

        if not limit_reached:
            complete = True
            break

        if added == 0:
            stall_shards += 1
            if stall_shards >= _STALL_SHARDS_TO_STOP:
                print(
                    "  连续多段无新增，视为已拉全（避免在同时间戳上死循环）",
                    flush=True,
                )
                complete = True
                break
        else:
            stall_shards = 0

        if not pages:
            print("  警告: 触达 1 万条上限但本段无数据，停止续拉", flush=True)
            break

        checkpoint = max(_page_last_edited(p) for p in pages)
        if not checkpoint:
            print("  警告: 无法读取 last_edited_time，停止续拉", flush=True)
            break
        if checkpoint == start_checkpoint and added == 0:
            print("  警告: 断点未前进，停止续拉", flush=True)
            complete = True
            break

        start_checkpoint = checkpoint
        time_filter = _timestamp_after_filter(checkpoint)
        if pause_seconds:
            time.sleep(pause_seconds)

    return cache, complete, False


def load_person_cache_file(
    path: str | Path,
) -> tuple[dict[str, dict[str, str]] | None, dict[str, Any]]:
    path = Path(path)
    if not path.is_file():
        return None, {}
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    profiles = data.get("profiles", {})
    meta = data.get("meta", {}) or {}
    return {k: dict(v) for k, v in profiles.items()}, meta


def save_person_cache_file(
    path: str | Path,
    cache: dict[str, dict[str, str]],
    *,
    complete: bool = True,
    month_start: tuple[int, int] | None = None,
    month_end: tuple[int, int] | None = None,
    had_subdivision: bool = False,
) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint = _checkpoint_from_cache(cache)
    ms, me = (
        _format_month_range(month_start, month_end)
        if month_start and month_end
        else (None, None)
    )
    with path.open("w", encoding="utf-8") as f:
        json.dump(
            {
                "profiles": cache,
                "meta": {
                    "complete": complete,
                    "person_count": len(cache),
                    "fetch_version": PERSON_CACHE_FETCH_VERSION,
                    "month_start": ms,
                    "month_end": me,
                    "had_subdivision": had_subdivision,
                    "last_checkpoint": checkpoint,
                },
            },
            f,
            ensure_ascii=False,
            indent=2,
        )


def build_person_cache(
    client: Client,
    *,
    database_id: str,
    cache_file: str | Path | None = None,
    use_cache_file: bool = True,
    refresh: bool = False,
    page_size: int = 100,
    pause_seconds: float = 0.35,
    month_start: tuple[int, int] = (2026, 4),
    month_end: tuple[int, int] = (2027, 6),
) -> dict[str, dict[str, str]]:
    initial: dict[str, dict[str, str]] | None = None

    if use_cache_file and cache_file and not refresh:
        cached, meta = load_person_cache_file(cache_file)
        if cached:
            trusted, reason = cache_is_trusted(meta, cached, month_start, month_end)
            if trusted:
                print(
                    f"  使用本地 Key Person 缓存: {cache_file}（{len(cached)} 人，已完整）",
                    flush=True,
                )
                return cached
            initial = cached
            print(
                f"  将重新拉取 Key Person: {reason}（当前缓存 {len(cached)} 人）",
                flush=True,
            )

    if not initial:
        print(
            f"  批量查询 Key Person 库（created_time "
            f"{month_start[0]}-{month_start[1]:02d} 起，规避单次 {NOTION_QUERY_RESULT_LIMIT} 条上限）…",
            flush=True,
        )

    cache, complete, had_subdivision = bulk_load_person_cache(
        client,
        database_id,
        page_size=page_size,
        pause_seconds=pause_seconds,
        initial_cache=initial,
        use_monthly_shards=True,
        month_start=month_start,
        month_end=month_end,
    )

    if use_cache_file and cache_file:
        save_person_cache_file(
            cache_file,
            cache,
            complete=complete,
            month_start=month_start,
            month_end=month_end,
            had_subdivision=had_subdivision,
        )
        status = "已完整" if complete else "未完整（可再次运行 --build-person-cache 续拉）"
        print(f"  已写入缓存: {cache_file}（{len(cache)} 人，{status}）", flush=True)
    return cache


def enrich_companies_with_person_details(
    client: Client,
    companies: list[dict[str, Any]],
    *,
    database_id: str = DEFAULT_KEY_PERSON_DATABASE_ID,
    cache_file: str | Path | None = "data/person_cache.json",
    page_size: int = 100,
    pause_seconds: float = 0.35,
    month_start: tuple[int, int] = (2026, 4),
    month_end: tuple[int, int] = (2027, 6),
) -> list[dict[str, Any]]:
    needed_ids: set[str] = set()
    for c in companies:
        for pid in c.get("contact_a_relation_ids") or []:
            needed_ids.add(pid)
        for pid in c.get("contact_b_relation_ids") or []:
            needed_ids.add(pid)

    cache = build_person_cache(
        client,
        database_id=database_id,
        cache_file=cache_file,
        page_size=page_size,
        pause_seconds=pause_seconds,
        month_start=month_start,
        month_end=month_end,
    )

    missing = [pid for pid in needed_ids if pid not in cache]
    if missing:
        print(f"  警告: {len(missing)} 个联系人不在缓存中，尝试单独补拉…", flush=True)
        for i, pid in enumerate(missing[:50], 1):
            try:
                page = _call_with_retry(lambda p=pid: client.pages.retrieve(page_id=p))
                cache[pid] = profile_from_page(page)
            except Exception:
                cache[pid] = {"name": "", "email": "", "page_id": pid}
            if i % 10 == 0:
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
