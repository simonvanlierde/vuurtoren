"""Month arithmetic: the projection's month labels, ages, and when a flow pays."""

import re
from collections.abc import Sequence  # noqa: TC003  # evaluated at def time: no __future__ import
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vuurtoren.domain import Assumptions, CashFlow, PlanInput


def _age_on(birth_date: date, when: date) -> int:
    """Age in whole years on `when`."""
    return (
        when.year - birth_date.year - ((when.month, when.day) < (birth_date.month, birth_date.day))
    )


def _month_starts(start: date, count: int) -> list[date]:
    out = []
    y, m = start.year, start.month
    for _ in range(count):
        out.append(date(y, m, 1))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def _horizon_months(plan: PlanInput) -> int:
    """Months from `plan.start` to the youngest person's life-expectancy birthday month."""
    if not plan.people:
        msg = "add a person to the household before projecting"
        raise ValueError(msg)
    youngest_birth_date = max(p.birth_date for p in plan.people)
    end_year = youngest_birth_date.year + plan.household.life_expectancy_age
    months = (end_year - plan.start.year) * 12 + (youngest_birth_date.month - plan.start.month)
    if months <= 0:
        msg = (
            f"the horizon ends before it starts: the youngest person was born "
            f"{youngest_birth_date} and life_expectancy_age is "
            f"{plan.household.life_expectancy_age}, putting the end of the projection in "
            f"{end_year}-{youngest_birth_date.month:02d}, but it starts {plan.start}"
        )
        raise ValueError(msg)
    return months


def projection_months(plan: PlanInput) -> list[date]:
    """The month labels `project(plan)` reports, without running the projection.

    One longer than the months simulated: index 0 is the opening position.
    """
    return _month_starts(plan.start, _horizon_months(plan) + 1)


def closing_year(label: date) -> int:
    """The year whose close a month label records.

    A label is the start of a month and holds the balance closing the month before, so
    1 January Y+1 is 31 December Y.
    """
    return (label - timedelta(days=1)).year


def year_close_indices(months: Sequence[date], year: int) -> list[int]:
    """Indices of `months` holding the month-end closes of `year`: Jan 31 to Dec 31."""
    return [i for i, m in enumerate(months) if closing_year(m) == year]


def flow_active(flow: CashFlow, when: date) -> bool:
    """Whether `flow` runs in the month starting `when`; both date bounds are inclusive."""
    if flow.start_date is not None and when < flow.start_date:
        return False
    return not (flow.end_date is not None and when > flow.end_date)


def pays_before(flow: CashFlow, month: date) -> bool:
    """Whether `flow`'s first payment falls before `month` (a 1st).

    `flow_active` first pays on the 1st on or after `start_date`, so a flow starting
    mid-month first pays the month after: it pays before `month` only if it started by
    the previous month's 1st.
    """
    return flow.start_date is None or flow.start_date <= _month_after(month, -1)


def _parse_age_override(text: str) -> int:
    """'67y' / '67y3m' (Person.pension_age_override) -> months."""
    m = re.fullmatch(r"(\d+)y(?:(\d+)m)?", text)
    if m is None:
        msg = f"pension_age_override {text!r} is not of the form '67y' or '67y3m'"
        raise ValueError(msg)
    return int(m.group(1)) * 12 + int(m.group(2) or 0)


def _month_after(birth: date, months: int) -> date:
    """The month-start `months` after `birth` — the engine works in whole months."""
    total = birth.month - 1 + months
    return date(birth.year + total // 12, total % 12 + 1, 1)


def monthly_inflation_rate(assumptions: Assumptions) -> float:
    """The monthly price-level change behind `inflation_factor`.

    Geometric, unlike `fixed_returns`, and deliberately so: inflation is a year-on-year
    price-level change (what CBS and the ECB publish), so a 2% assumption has to deliver
    exactly 2% over twelve months. A nominal rate like `return_assumption` is a
    different kind of number and compounds past its own headline figure.
    """
    return (1.0 + assumptions.inflation) ** (1 / 12) - 1.0
