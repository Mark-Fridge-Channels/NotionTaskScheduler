from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import time
from typing import Any, Iterator

from ortools.sat.python import cp_model

from scheduler.touch_plan import is_flexible_schedule, iter_touch_combos


@dataclass(frozen=True)
class AccountCapacity:
    account_id: str
    daily_capacity: int


@dataclass
class ScheduleConfig:
    total_companies: int = 4030
    touch_windows: list[list[int]] = field(default_factory=lambda: [[0], [2], [6]])
    cc_enabled: bool = False
    cc_rules: dict[int, list[str]] = field(
        default_factory=lambda: {1: [], 2: ["contact_b"], 3: ["contact_a"]}
    )
    accounts: list[AccountCapacity] = field(default_factory=list)
    per_day_overrides: dict[tuple[str, int], int] = field(default_factory=dict)
    send_on_weekends: bool = True
    start_date: object = None  # date
    send_time_of_day: time = field(default_factory=lambda: time(9, 0, 0))
    email_templates: dict[str, Any] = field(default_factory=dict)
    companies_file: str | None = None
    horizon_search_extra_days: int = 30
    solver_timeout_seconds: float = 120.0
    solver_workers: int = 8

    @property
    def touch_offsets(self) -> list[int]:
        """每封默认（窗口内最小）offset，兼容旧逻辑。"""
        return [w[0] for w in self.touch_windows]

    @property
    def num_accounts(self) -> int:
        return len(self.accounts)

    @property
    def num_touches(self) -> int:
        return len(self.touch_windows)

    @property
    def total_emails(self) -> int:
        return self.total_companies * self.num_touches

    @property
    def max_touch_offset(self) -> int:
        return max(max(w) for w in self.touch_windows)

    def capacity(self, account_id: str, day: int, horizon: int) -> int:
        key = (account_id, day)
        if key in self.per_day_overrides:
            return self.per_day_overrides[key]
        for acc in self.accounts:
            if acc.account_id == account_id:
                return acc.daily_capacity
        raise KeyError(account_id)


@dataclass
class CohortRow:
    sender_email: str
    start_day: int
    company_count: int
    touch_offsets: tuple[int, ...] = (0, 2, 6)

    @property
    def touch_1_day(self) -> int:
        return self.start_day

    @property
    def touch_2_day(self) -> int:
        return self.start_day + self.touch_offsets[1]

    @property
    def touch_3_day(self) -> int:
        return self.start_day + self.touch_offsets[2]


@dataclass
class SolveResult:
    horizon_days: int
    feasible: bool
    cohorts: list[CohortRow]
    # (account, start_day) or (account, start_day, combo) -> count
    start_matrix: dict[tuple, int]
    send_matrix: dict[tuple[str, int], int]
    lower_bound_days: int
    flexible_touches: bool = False


def theoretical_lower_bound_days(config: ScheduleConfig) -> int:
    daily_total = sum(a.daily_capacity for a in config.accounts)
    if daily_total <= 0:
        raise ValueError("Sum of daily capacities must be positive")
    return math.ceil(config.total_emails / daily_total)


def _max_start_day(horizon: int, config: ScheduleConfig) -> int:
    return horizon - config.max_touch_offset


def _var_ub(config: ScheduleConfig, aid: str, horizon: int) -> int:
    return max(config.capacity(aid, d, horizon) for d in range(1, horizon + 1))


def _build_send_terms_for_day(
    aid: str,
    day: int,
    max_start: int,
    x_vars: dict,
    combos: list[tuple[int, ...]],
) -> list:
    terms = []
    for combo in combos:
        for offset in combo:
            s = day - offset
            if 1 <= s <= max_start:
                terms.append(x_vars[(aid, s, combo)])
    return terms


def solve_for_horizon(
    config: ScheduleConfig,
    horizon: int,
    prefer_early_starts: bool = True,
) -> SolveResult | None:
    if is_flexible_schedule(config):
        return _solve_flexible(config, horizon, prefer_early_starts)
    return _solve_fixed(config, horizon, prefer_early_starts)


def _solve_fixed(
    config: ScheduleConfig,
    horizon: int,
    prefer_early_starts: bool,
) -> SolveResult | None:
    model = cp_model.CpModel()
    max_start = _max_start_day(horizon, config)
    if max_start < 1:
        return None

    combo = tuple(config.touch_offsets)
    combos = [combo]
    x_vars: dict[tuple, cp_model.IntVar] = {}
    for acc in config.accounts:
        ub = _var_ub(config, acc.account_id, horizon)
        for s in range(1, max_start + 1):
            x_vars[(acc.account_id, s, combo)] = model.NewIntVar(0, ub, f"x_{acc.account_id}_{s}")

    model.Add(sum(x_vars.values()) == config.total_companies)

    for acc in config.accounts:
        aid = acc.account_id
        for d in range(1, horizon + 1):
            terms = _build_send_terms_for_day(aid, d, max_start, x_vars, combos)
            cap = config.capacity(aid, d, horizon)
            if terms:
                model.Add(sum(terms) <= cap)

    if prefer_early_starts:
        model.Minimize(sum(s * x_vars[(aid, s, combo)] for (aid, s, _) in x_vars))

    return _run_solver(model, x_vars, config, horizon, combos, prefer_early_starts)


def _solve_flexible(
    config: ScheduleConfig,
    horizon: int,
    prefer_early_starts: bool,
) -> SolveResult | None:
    model = cp_model.CpModel()
    max_start = _max_start_day(horizon, config)
    if max_start < 1:
        return None

    combos = list(iter_touch_combos(config))
    x_vars: dict[tuple, cp_model.IntVar] = {}
    for acc in config.accounts:
        ub = _var_ub(config, acc.account_id, horizon)
        for s in range(1, max_start + 1):
            for combo in combos:
                x_vars[(acc.account_id, s, combo)] = model.NewIntVar(
                    0, ub, f"x_{acc.account_id}_{s}_{combo}"
                )

    model.Add(sum(x_vars.values()) == config.total_companies)

    for acc in config.accounts:
        aid = acc.account_id
        for d in range(1, horizon + 1):
            terms = _build_send_terms_for_day(aid, d, max_start, x_vars, combos)
            cap = config.capacity(aid, d, horizon)
            if terms:
                model.Add(sum(terms) <= cap)

    if prefer_early_starts:
        # 优先早启动；同条件下略倾向更早的第2/3封（缩短尾部长尾）
        tail = sum(combo[-1] for combo in combos) / len(combos)
        model.Minimize(
            sum(
                s * x_vars[(aid, s, combo)] + 0.05 * (combo[-1] - tail) * x_vars[(aid, s, combo)]
                for (aid, s, combo) in x_vars
            )
        )

    return _run_solver(
        model, x_vars, config, horizon, combos, prefer_early_starts, flexible=True
    )


def _run_solver(
    model: cp_model.CpModel,
    x_vars: dict,
    config: ScheduleConfig,
    horizon: int,
    combos: list[tuple[int, ...]],
    prefer_early_starts: bool,
    flexible: bool = False,
) -> SolveResult | None:
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = config.solver_timeout_seconds
    solver.parameters.num_search_workers = config.solver_workers

    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None

    start_matrix: dict[tuple, int] = {}
    cohorts: list[CohortRow] = []
    for key, var in x_vars.items():
        val = int(solver.Value(var))
        start_matrix[key] = val
        if val > 0:
            aid, s, combo = key
            cohorts.append(
                CohortRow(
                    sender_email=aid,
                    start_day=s,
                    company_count=val,
                    touch_offsets=combo,
                )
            )

    send_matrix = compute_send_matrix(config, horizon, start_matrix)
    return SolveResult(
        horizon_days=horizon,
        feasible=True,
        cohorts=cohorts,
        start_matrix=start_matrix,
        send_matrix=send_matrix,
        lower_bound_days=theoretical_lower_bound_days(config),
        flexible_touches=flexible,
    )


def compute_send_matrix(
    config: ScheduleConfig,
    horizon: int,
    start_matrix: dict[tuple, int],
) -> dict[tuple[str, int], int]:
    send: dict[tuple[str, int], int] = {}
    for acc in config.accounts:
        for d in range(1, horizon + 1):
            send[(acc.account_id, d)] = 0

    for key, count in start_matrix.items():
        if count <= 0:
            continue
        if len(key) == 3:
            aid, s, combo = key
        else:
            aid, s = key
            combo = tuple(config.touch_offsets)
        for offset in combo:
            d = s + offset
            if 1 <= d <= horizon:
                send[(aid, d)] = send.get((aid, d), 0) + count
    return send


def solve_cohort_schedule(
    config: ScheduleConfig,
    min_horizon: int | None = None,
    max_horizon: int | None = None,
) -> SolveResult:
    lb = theoretical_lower_bound_days(config)
    h0 = min_horizon if min_horizon is not None else lb
    h1 = max_horizon if max_horizon is not None else lb + config.horizon_search_extra_days

    last_infeasible: int | None = None
    for h in range(h0, h1 + 1):
        result = solve_for_horizon(config, h)
        if result is not None:
            return result
        last_infeasible = h

    raise RuntimeError(
        f"No feasible schedule in [{h0}, {h1}]. "
        f"Last tried H={last_infeasible}, lower_bound={lb}, "
        f"accounts={config.num_accounts}, companies={config.total_companies}."
    )


def utilization_report(result: SolveResult, config: ScheduleConfig) -> Iterator[dict]:
    h = result.horizon_days
    for acc in config.accounts:
        aid = acc.account_id
        for d in range(1, h + 1):
            sent = result.send_matrix.get((aid, d), 0)
            cap = config.capacity(aid, d, h)
            yield {
                "sender_email": aid,
                "day": d,
                "sent": sent,
                "capacity": cap,
                "unused": cap - sent,
                "utilization": sent / cap if cap else 0.0,
            }
