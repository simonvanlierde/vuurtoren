"""`flow_amounts_after` against the engine itself, over seeded random plans.

`retire_at` splits a residual by what each flow pays the month after it stops, so that
replay must match what `project` pays, flow by flow, whatever order the milestones are
stored in.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

import vuurtoren.engine.run as run_module
from test_engine import simple_plan
from vuurtoren.domain import (
    Account,
    AccountKind,
    CashFlow,
    CashFlowKind,
    ContributionChange,
    ExpenseChange,
    Household,
    IncomeChange,
    LumpSumOut,
    Milestone,
    Person,
    Rebalance,
    Retire,
)
from vuurtoren.engine import flow_active, flow_amounts_after, monthly_inflation_rate, project
from vuurtoren.solve import retire_at

if TYPE_CHECKING:
    from vuurtoren.domain import MilestoneParams, PlanInput

START = date(2026, 3, 1)
# The month of person 1's stored Retire, and so the latest retire_at month it ends.
STORED_RETIRE = 180


def _on(months: int, day: int = 1) -> date:
    y, m = divmod(START.year * 12 + START.month - 1 + months, 12)
    return date(y, m + 1, day)


def _plan(seed: int) -> PlanInput:
    """Random flows and changes, plus the cases a replay gets wrong first.

    A non-flow milestone listed first, a change at month 0, two changes to one flow
    stored later month first, and a stored Retire for person 1 at `STORED_RETIRE`.
    """
    rng = random.Random(seed)  # noqa: S311  # seeded test data
    household = Household(id=1, name="T", fiscal_partners=False, life_expectancy_age=70)
    people = [
        Person(id=1, household_id=1, name="A", birth_date=date(1980, rng.randint(1, 12), 1)),
        Person(id=2, household_id=1, name="B", birth_date=date(1982, rng.randint(1, 12), 10)),
    ]
    accounts = [
        Account(
            id=2,
            household_id=1,
            owner_person_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment="nl.box3_bank",
            manual_value=Decimal(50000),
            return_assumption=0.0,
        ),
        Account(
            id=1,
            household_id=1,
            owner_person_id=1,
            name="Equity",
            kind=AccountKind.EQUITY,
            tax_treatment="nl.box3_investment",
            manual_value=Decimal(300000),
            return_assumption=0.05,
        ),
        Account(
            id=3,
            household_id=1,
            owner_person_id=1,
            name="Bonds",
            kind=AccountKind.BOND,
            tax_treatment="nl.box3_investment",
            manual_value=Decimal(50000),
            return_assumption=0.02,
        ),
    ]
    kinds = [CashFlowKind.INCOME, CashFlowKind.INCOME, CashFlowKind.EXPENSE]
    kinds += [rng.choice([*kinds, CashFlowKind.CONTRIBUTION]) for _ in range(rng.randint(0, 3))]
    flows = []
    for i, kind in enumerate(kinds, start=1):
        start = _on(rng.randint(-24, 120)) if i > 1 and rng.random() < 0.5 else None
        end = _on(rng.randint(130, 240), rng.choice([1, 15, 28])) if rng.random() < 0.3 else None
        income = kind is CashFlowKind.INCOME
        flows.append(
            CashFlow(
                id=i,
                household_id=1,
                label=f"f{i}",
                # Flow 1 is person 1's salary, for the stored Retire to end.
                owner_person_id=(1 if i == 1 else rng.choice([1, 2, None])) if income else None,
                amount_monthly=Decimal(rng.randint(100, 6000)),
                kind=kind,
                inflation_linked=rng.random() < 0.6,
                start_date=start,
                end_date=end,
                target_account_id=1 if kind is CashFlowKind.CONTRIBUTION else None,
            )
        )
    change = {
        CashFlowKind.INCOME: IncomeChange,
        CashFlowKind.EXPENSE: ExpenseChange,
        CashFlowKind.CONTRIBUTION: ContributionChange,
    }

    def to(flow: CashFlow) -> MilestoneParams:
        return change[flow.kind](
            cash_flow_id=flow.id, new_amount_monthly=Decimal(rng.randint(0, 8000))
        )

    dated: list[tuple[date, MilestoneParams]] = [
        (_on(rng.randint(1, 240), rng.choice([1, 15, 28])), to(rng.choice(flows)))
        for _ in range(rng.randint(2, 6))
    ]
    twice = rng.choice(flows)
    later = rng.randint(60, 170)
    dated += [
        (_on(0), to(rng.choice(flows))),
        (_on(later), to(twice)),
        (_on(rng.randint(1, later - 1)), to(twice)),
        (_on(rng.randint(1, 240)), Retire(person_id=2)),
        (_on(STORED_RETIRE), Retire(person_id=1)),
        (_on(rng.randint(1, 240)), Rebalance(equity_share=Decimal("0.6"))),
    ]
    rng.shuffle(dated)
    dated.insert(0, (_on(rng.randint(0, 240)), LumpSumOut(amount=Decimal(1000))))
    milestones = [
        Milestone(id=i, household_id=1, label=f"m{i}", on_date=on, params=params)
        for i, (on, params) in enumerate(dated, start=1)
    ]
    plan = simple_plan(household=household, people=people, accounts=accounts, cash_flows=flows)
    inflation = rng.choice([0.0, 0.02, 0.035])
    return replace(
        plan,
        milestones=milestones,
        start=START,
        assumptions=replace(plan.assumptions, inflation=inflation),
    )


def _paid(plan: PlanInput, monkeypatch: pytest.MonkeyPatch) -> list[dict[int, float]]:
    """What `project` pays each active flow, by calc month, read from inside the engine."""
    paid: list[dict[int, float]] = []
    apply = run_module._apply_flows  # noqa: SLF001  # the only per-flow view of a month

    def spy(run: run_module._Run, when: date, i: int, inflation_factor: float) -> None:
        paid.append(
            {
                f.id: run.flows.amount(f, inflation_factor)
                for f in run.plan.cash_flows
                if f.id is not None and flow_active(f, when)
            }
        )
        apply(run, when, i, inflation_factor)

    with monkeypatch.context() as m:
        m.setattr(run_module, "_apply_flows", spy)
        project(plan)
    return paid


SEEDS = range(6)


@pytest.mark.parametrize("seed", SEEDS)
def test_flow_amounts_after_is_what_the_engine_pays_next(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each flow pays its replayed amount the month after, grown a month if linked.

    Checked at every change's month (a change in the asked month counts) and the one
    before it (a change there does not yet).
    """
    plan = _plan(seed)
    paid = _paid(plan, monkeypatch)
    step = 1.0 + monthly_inflation_rate(plan.assumptions)
    fires = {
        (m.on_date.year - START.year) * 12 + m.on_date.month - START.month
        for m in plan.milestones
        if m.on_date is not None
    }
    months = sorted({k + d for k in fires for d in (-1, 0)} & set(range(len(paid) - 1)))
    assert 0 in months
    for month in months:
        replayed = flow_amounts_after(plan, month)
        for flow_id, amount in paid[month + 1].items():
            flow = next(f for f in plan.cash_flows if f.id == flow_id)
            want = replayed[flow_id] * (step if flow.inflation_linked else 1.0)
            assert amount == pytest.approx(want, rel=1e-9), (month, flow_id)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("gap", [1, 5])
def test_a_later_stored_retire_ends_the_residual_at_zero(
    seed: int, gap: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The residual pays until person 1's stored Retire and exactly nothing after it."""
    plan = _plan(seed)
    month = STORED_RETIRE - gap
    retired = retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(1000))
    residual = {f.id for f in retired.cash_flows if f.id is not None and f.id < 0}
    paid = _paid(retired, monkeypatch)
    assert sum(paid[month + 1].get(i, 0.0) for i in residual) > 0
    after = [paid[k].get(i, 0.0) for k in range(STORED_RETIRE + 1, len(paid)) for i in residual]
    assert after
    assert not any(after)
