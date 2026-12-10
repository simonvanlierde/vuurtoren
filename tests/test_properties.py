"""Property tests of the engine's accounting identities over generated small plans.

Each generated plan holds one person, 1-3 accounts, 0-3 cash flows and 0-3 milestones from
the shipped set, over a five-year horizon so a hundred projections stay fast.
"""

from __future__ import annotations

import pickle
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from test_golden import ZeroRegime
from vuurtoren.domain import (
    Account,
    AccountKind,
    BuyProperty,
    CashFlow,
    CashFlowKind,
    ContributionChange,
    ExpenseChange,
    ExtraRepayment,
    Household,
    IncomeChange,
    LumpSumIn,
    LumpSumOut,
    Milestone,
    Person,
    Retire,
    SellProperty,
)
from vuurtoren.engine import Assumptions, PlanInput, project

if TYPE_CHECKING:
    from collections.abc import Callable

START = date(2026, 1, 1)
# Born 1961 with a life expectancy of 70: the horizon runs to December 2030, 60 months.
BIRTH = date(1961, 1, 1)
LIFE_EXPECTANCY = 70
HORIZON_MONTHS = 60

FAST = settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])

_TREATMENT = {
    AccountKind.EQUITY: "nl.box3_investment",
    AccountKind.BOND: "nl.box3_investment",
    AccountKind.PENSION: "nl.box1_pension",
    AccountKind.DEBT: "nl.box3_debt",
}

euros = st.integers(0, 200_000).map(Decimal)
monthly = st.integers(0, 5_000).map(Decimal)
rate = st.floats(0.0, 0.1, allow_nan=False)
month_index = st.integers(0, HORIZON_MONTHS - 1)


def _month(i: int) -> date:
    return date(START.year + i // 12, i % 12 + 1, 1)


@st.composite
def plans(draw: st.DrawFn, *, zero_rates: bool = False) -> PlanInput:
    """A small valid plan; with `zero_rates`, every rate and every cost is zero."""
    r = st.just(0.0) if zero_rates else rate
    accounts = [
        Account(
            id=1,
            household_id=1,
            owner_person_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment="nl.box3_bank",
            manual_value=draw(euros),
            return_assumption=draw(r),
        )
    ]
    for kind in draw(st.lists(st.sampled_from(list(_TREATMENT)), max_size=2)):
        value = draw(euros)
        accounts.append(
            Account(
                id=len(accounts) + 1,
                household_id=1,
                owner_person_id=1,
                name=kind.value,
                kind=kind,
                tax_treatment=_TREATMENT[kind],
                manual_value=-value if kind is AccountKind.DEBT else value,
                cost_basis=None if kind is AccountKind.DEBT else value,
                return_assumption=draw(r),
            )
        )
    targets = [a.id for a in accounts if a.kind not in {AccountKind.CASH, AccountKind.DEBT}]
    kinds = [CashFlowKind.INCOME, CashFlowKind.EXPENSE] + (
        [CashFlowKind.CONTRIBUTION] if targets else []
    )
    flows = []
    for kind in draw(st.lists(st.sampled_from(kinds), max_size=3)):
        start = draw(month_index)
        flows.append(
            CashFlow(
                id=len(flows) + 1,
                household_id=1,
                owner_person_id=1,
                label=kind.value,
                amount_monthly=draw(monthly),
                kind=kind,
                target_account_id=draw(st.sampled_from(targets))
                if kind is CashFlowKind.CONTRIBUTION
                else None,
                start_date=_month(start),
                end_date=_month(draw(st.integers(start, HORIZON_MONTHS))),
                inflation_linked=draw(st.booleans()),
            )
        )
    return PlanInput(
        household=Household(id=1, name="T", life_expectancy_age=LIFE_EXPECTANCY),
        people=[Person(id=1, household_id=1, name="A", birth_date=BIRTH)],
        accounts=accounts,
        cash_flows=flows,
        milestones=draw(_milestones(flows, zero_rates=zero_rates)),
        start=START,
        assumptions=Assumptions(
            inflation=0.0 if zero_rates else draw(rate),
            house_appreciation=0.0 if zero_rates else draw(rate),
        ),
    )


@st.composite
def _milestones(draw: st.DrawFn, flows: list[CashFlow], *, zero_rates: bool) -> list[Milestone]:
    """0-3 milestones that the engine accepts in the order they fire.

    A property is bought at most once, and only an owned property is sold or repaid.
    """
    changes = {
        CashFlowKind.INCOME: IncomeChange,
        CashFlowKind.EXPENSE: ExpenseChange,
        CashFlowKind.CONTRIBUTION: ContributionChange,
    }
    on = sorted(draw(st.lists(month_index, max_size=3)))
    out, owned, bought = [], False, False
    for i in on:
        options = ["lump_sum_in", "lump_sum_out", "retire"]
        options += ["change"] if flows else []
        options += ["sell", "extra_repayment"] if owned else ([] if bought else ["buy"])
        pick = draw(st.sampled_from(options))
        if pick == "buy":
            price = draw(st.integers(50_000, 500_000))
            params = BuyProperty(
                price=Decimal(price),
                mortgage=Decimal(draw(st.integers(0, price))),
                annual_rate=Decimal(0) if zero_rates else Decimal("0.04"),
                vve_monthly=Decimal(0) if zero_rates else draw(monthly),
            )
            owned = bought = True
        elif pick == "sell":
            params = SellProperty(costs=Decimal(0) if zero_rates else draw(euros))
            owned = False
        elif pick == "extra_repayment":
            params = ExtraRepayment(monthly_amount=draw(monthly))
        elif pick == "lump_sum_in":
            params = LumpSumIn(amount=draw(euros))
        elif pick == "lump_sum_out":
            params = LumpSumOut(amount=draw(euros))
        elif pick == "retire":
            params = Retire(person_id=1)
        else:
            flow = draw(st.sampled_from(flows))
            params = changes[flow.kind](cash_flow_id=flow.id, new_amount_monthly=draw(monthly))
        out.append(
            Milestone(id=len(out) + 1, household_id=1, label=pick, params=params, on_date=_month(i))
        )
    return out


@FAST
@given(plan=plans())
def test_components_sum_to_net_worth_every_month(plan: PlanInput) -> None:
    """Net worth is the sum of its components in every month of every plan."""
    p = project(plan)
    np.testing.assert_allclose(sum(p.components.values()), p.net_worth, rtol=0, atol=1e-6)


@FAST
@given(plan=plans())
def test_a_projection_is_bit_identical_when_repeated(plan: PlanInput) -> None:
    """Two projections of one plan agree to the last bit, every array and metric."""
    # Pickle bytes compare every float exactly, NaNs included, through the nested dataclasses.
    assert pickle.dumps(project(plan)) == pickle.dumps(project(plan))


@FAST
@given(plan=plans(zero_rates=True))
def test_with_no_tax_and_no_rates_net_worth_moves_by_the_flows_alone(plan: PlanInput) -> None:
    """Under a zero regime and zero rates, nothing but flows and lump sums changes net worth.

    Contributions, the cash sweep, property purchases, mortgage payments and sales only move
    money between components, so each month's change in net worth is that month's income
    less expenses plus lump sums in less lump sums out, to the cent.
    """
    p = project(plan, regime=ZeroRegime())
    expected = p.flow_totals["income"] - p.flow_totals["expenses"]
    for m in plan.milestones:
        if isinstance(m.params, LumpSumIn | LumpSumOut):
            assert m.on_date is not None
            sign = 1 if isinstance(m.params, LumpSumIn) else -1
            expected[p.months.index(m.on_date) + 1] += sign * float(m.params.amount)
    np.testing.assert_allclose(
        p.net_worth[0] - p.net_worth[0, 0], np.cumsum(expected), rtol=0, atol=0.005
    )


def _rate_plan(*, inflation: float = 0.0, house_appreciation: float = 0.0) -> PlanInput:
    """One cash account, no flows, no tax: a stage for exactly one rate to act on."""
    return PlanInput(
        household=Household(id=1, name="T", life_expectancy_age=LIFE_EXPECTANCY),
        people=[Person(id=1, household_id=1, name="A", birth_date=BIRTH)],
        accounts=[
            Account(
                id=1,
                household_id=1,
                owner_person_id=1,
                name="Cash",
                kind=AccountKind.CASH,
                tax_treatment="nl.box3_bank",
                manual_value=Decimal(1_000_000),
            )
        ],
        cash_flows=[],
        milestones=[],
        start=START,
        assumptions=Assumptions(
            cash_buffer_mode="off", inflation=inflation, house_appreciation=house_appreciation
        ),
    )


def _house_appreciation(a: float) -> float:
    plan = _rate_plan(house_appreciation=a)
    buy = BuyProperty(price=Decimal(300_000), mortgage=Decimal(0), annual_rate=Decimal(0))
    plan.milestones.append(Milestone(id=1, household_id=1, label="buy", params=buy, on_date=START))
    home = project(plan, regime=ZeroRegime()).components["home_equity"][0]
    return home[13] / home[1]


def _inflation(a: float) -> float:
    plan = _rate_plan(inflation=a)
    plan.cash_flows.append(
        CashFlow(
            id=1,
            household_id=1,
            label="salary",
            amount_monthly=Decimal(1000),
            kind=CashFlowKind.INCOME,
            inflation_linked=True,
        )
    )
    income = project(plan, regime=ZeroRegime()).flow_totals["income"]
    return income[13] / income[1]


def _nominal_return(a: float) -> float:
    plan = _rate_plan()
    plan.accounts.append(
        Account(
            id=2,
            household_id=1,
            owner_person_id=1,
            name="Equity",
            kind=AccountKind.EQUITY,
            tax_treatment="nl.box3_investment",
            manual_value=Decimal(100_000),
            cost_basis=Decimal(100_000),
            return_assumption=a,
        )
    )
    equity = project(plan, regime=ZeroRegime()).account_balances[2][0]
    return equity[12] / equity[0]


def _price_level(a: float) -> float:
    return 1 + a


def _nominal(a: float) -> float:
    return (1 + a / 12) ** 12


@pytest.mark.parametrize(
    ("grow", "year_factor"),
    [
        (_house_appreciation, _price_level),
        (_inflation, _price_level),
        (_nominal_return, _nominal),
    ],
    ids=["house_appreciation", "inflation", "return_assumption"],
)
@settings(max_examples=10, deadline=None)
@given(a=st.floats(0.005, 0.15))
def test_each_rate_converts_by_its_kind(
    grow: Callable[[float], float], year_factor: Callable[[float], float], a: float
) -> None:
    """A price-level rate grows a year by `1 + a`, a nominal one by `(1 + a/12) ** 12`.

    The two-rates convention in CONTRIBUTING: unifying the conversions moves one of these.
    """
    assert grow(a) == pytest.approx(year_factor(a), rel=1e-12)
