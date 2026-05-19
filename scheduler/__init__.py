"""47-mailbox cohort scheduling via integer programming (CP-SAT)."""

from scheduler.model import ScheduleConfig, solve_cohort_schedule
from scheduler.validate import validate_schedule

__all__ = ["ScheduleConfig", "solve_cohort_schedule", "validate_schedule"]
