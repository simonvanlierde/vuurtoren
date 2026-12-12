"""Property tests of the engine's accounting identities over generated small plans.

Each generated plan holds one person, 1-3 accounts, 0-3 cash flows and 0-3 milestones from
the shipped set, over a five-year horizon so a hundred projections stay fast.
"""

from __future__ import annotations

import pickle
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np
import pytest
from hypothesis import HealthCheck, example, given, settings, strategies as st

from test_golden import ZeroRegime
from vuurtoren.domain import (
    Account,
    AccountKind,
    Assumptions,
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
    PlanInput,
    Rebalance,
    Retire,
    SellProperty,
)
from vuurtoren.engine import project
from vuurtoren.mortgage import annuity_payment

if TYPE_CHECKING:
    from collections.abc import Callable

START = date(2026, 1, 1)
# Born 1961 with a life expectancy of 70: the horizon runs to December 2030, 60 months.
BIRTH = date(1961, 1, 1)
LIFE_EXPECTANCY = 70
HORIZON_MONTHS = 60

FAST = settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])

_TREATMENT = {
    AccountKind.EQUITY: "box3_investment",
    AccountKind.BOND: "box3_investment",
    AccountKind.PENSION: "box1_pension",
    AccountKind.DEBT: "box3_debt",
}
_AT_TREATMENT = {
    AccountKind.CASH: "bank",
    AccountKind.EQUITY: "investment",
    AccountKind.BOND: "investment",
    AccountKind.PENSION: "pension",
    AccountKind.DEBT: "debt",
}
"""Austria's key per kind: a realization tax, so a sale above cost is taxed when it is made."""


def _treatment(country: str, kind: AccountKind) -> str:
    if country == "AT":
        return f"at.{_AT_TREATMENT[kind]}"
    return "nl.box3_bank" if kind is AccountKind.CASH else f"nl.{_TREATMENT[kind]}"


euros = st.integers(0, 200_000).map(Decimal)
monthly = st.integers(0, 5_000).map(Decimal)
rate = st.floats(0.0, 0.1, allow_nan=False)
month_index = st.integers(0, HORIZON_MONTHS - 1)


def _month(i: int) -> date:
    return date(START.year + i // 12, i % 12 + 1, 1)


@st.composite
def plans(draw: st.DrawFn, *, zero_rates: bool = False, country: str = "NL") -> PlanInput:
    """A small valid plan; with `zero_rates`, no account, price or house grows.

    Each holding's cost basis is drawn apart from its value, so under Austria's tax a sale
    can realize a gain.
    """
    r = st.just(0.0) if zero_rates else rate
    accounts = [
        Account(
            id=1,
            household_id=1,
            owner_person_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment=_treatment(country, AccountKind.CASH),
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
                tax_treatment=_treatment(country, kind),
                manual_value=-value if kind is AccountKind.DEBT else value,
                cost_basis=None if kind is AccountKind.DEBT else draw(euros),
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
        household=Household(
            id=1, name="T", tax_country=country, life_expectancy_age=LIFE_EXPECTANCY
        ),
        people=[Person(id=1, household_id=1, name="A", birth_date=BIRTH)],
        accounts=accounts,
        cash_flows=flows,
        milestones=draw(_milestones(flows, accounts)),
        start=START,
        assumptions=Assumptions(
            inflation=0.0 if zero_rates else draw(rate),
            house_appreciation=0.0 if zero_rates else draw(rate),
        ),
    )


@st.composite
def _milestones(draw: st.DrawFn, flows: list[CashFlow], accounts: list[Account]) -> list[Milestone]:
    """0-3 milestones, in distinct months, that the engine accepts in the order they fire.

    A property is bought at most once, and only an owned property is sold or repaid. A
    rebalance needs an equity and a bond account to move between. Distinct
    months keep the engine's sale-first ordering within a month out of play: a sale drawn in
    its buy month would fire before the purchase and find nothing to sell.
    """
    changes = {
        CashFlowKind.INCOME: IncomeChange,
        CashFlowKind.EXPENSE: ExpenseChange,
        CashFlowKind.CONTRIBUTION: ContributionChange,
    }
    on = sorted(draw(st.lists(month_index, max_size=3, unique=True)))
    out, owned, bought = [], False, False
    for i in on:
        options = ["lump_sum_in", "lump_sum_out", "retire"]
        options += ["change"] if flows else []
        kinds = {a.kind for a in accounts}
        options += ["rebalance"] * 2 if {AccountKind.EQUITY, AccountKind.BOND} <= kinds else []
        # Doubled so the property paths, rare in a three-milestone plan, come up often.
        options += ["sell", "extra_repayment"] * 2 if owned else ([] if bought else ["buy"] * 2)
        pick = draw(st.sampled_from(options))
        if pick == "buy":
            price = draw(st.integers(50_000, 500_000))
            params = BuyProperty(
                price=Decimal(price),
                mortgage=Decimal(draw(st.integers(0, price))),
                annual_rate=draw(st.sampled_from([Decimal(0), Decimal("0.04")])),
                vve_monthly=draw(monthly),
            )
            owned = bought = True
        elif pick == "sell":
            params = SellProperty(costs=draw(euros))
            owned = False
        elif pick == "extra_repayment":
            params = ExtraRepayment(monthly_amount=draw(monthly))
        elif pick == "lump_sum_in":
            params = LumpSumIn(amount=draw(euros))
        elif pick == "lump_sum_out":
            params = LumpSumOut(amount=draw(euros))
        elif pick == "retire":
            params = Retire(person_id=1)
        elif pick == "rebalance":
            params = Rebalance(equity_share=Decimal(draw(st.integers(0, 100))) / 100)
        else:
            flow = draw(st.sampled_from(flows))
            params = changes[flow.kind](cash_flow_id=flow.id, new_amount_monthly=draw(monthly))
        out.append(
            Milestone(id=len(out) + 1, household_id=1, label=pick, params=params, on_date=_month(i))
        )
    return out


@dataclass
class _Reference:
    """Per record index, what a plan's inputs alone say the engine should book.

    `inflow` (flows and lump sums) and `costs` (mortgage interest, VvE, selling costs) take
    every amount flat, so they hold only at zero inflation.
    """

    home: np.ndarray
    mortgage: np.ndarray
    inflow: np.ndarray
    costs: np.ndarray


def _reference(plan: PlanInput) -> _Reference:
    """Replay the plan's home, mortgage and flows month by month, in the engine's step order.

    Flows (steps 1-3) run before milestones (step 4), so a change or a retirement takes
    effect the month after it fires; the mortgage, VvE and appreciation (step 6) follow.
    """
    n = HORIZON_MONTHS + 1
    ref = _Reference(np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n))
    value = owed = payment = rate = extra = vve = 0.0
    amounts = {f.id: float(f.amount_monthly) for f in plan.cash_flows}
    stopped: set[int] = set()
    sign = {CashFlowKind.INCOME: 1.0, CashFlowKind.EXPENSE: -1.0, CashFlowKind.CONTRIBUTION: 0.0}
    fires = {m.on_date: m.params for m in plan.milestones}
    growth = (1.0 + plan.assumptions.house_appreciation) ** (1 / 12)
    for i in range(HORIZON_MONTHS):
        when, k = _month(i), i + 1
        ref.inflow[k] += sum(
            sign[f.kind] * amounts[f.id]
            for f in plan.cash_flows
            if (f.start_date or when) <= when <= (f.end_date or when) and f.id not in stopped
        )
        m = fires.get(when)
        if isinstance(m, BuyProperty):
            value, owed, rate = float(m.price), float(m.mortgage), float(m.annual_rate)
            payment = float(annuity_payment(m.mortgage, m.annual_rate, m.term_months))
            vve = float(m.vve_monthly)
        elif isinstance(m, SellProperty):
            ref.costs[k] += float(m.costs)
            value = owed = payment = extra = vve = 0.0
        elif isinstance(m, ExtraRepayment):
            extra += float(m.monthly_amount)
        elif isinstance(m, LumpSumIn | LumpSumOut):
            ref.inflow[k] += float(m.amount) * (1 if isinstance(m, LumpSumIn) else -1)
        elif isinstance(m, IncomeChange | ExpenseChange | ContributionChange):
            amounts[m.cash_flow_id] = float(m.new_amount_monthly)
        elif isinstance(m, Retire):
            stopped |= {
                f.id
                for f in plan.cash_flows
                if f.kind is CashFlowKind.INCOME
                and f.owner_person_id == m.person_id
                # Paid in an earlier month: started by that month's 1st, as `flow_active` reads it.
                and (f.start_date is None or f.start_date <= _month(i - 1))
            }
        if payment > 0.0 and owed > 0.0:
            interest = owed * rate / 12
            owed = max(owed - min(payment - interest, owed), 0.0)
            owed -= min(extra, owed)
            ref.costs[k] += interest
        ref.costs[k] += vve
        value *= growth
        ref.home[k], ref.mortgage[k] = value, owed
    return ref


def _house_plan() -> PlanInput:
    """Every housing path in one zero-growth plan: buy, repay extra, sell with costs.

    Random draws reach a sale or an extra repayment in only some runs, so this pins them.
    """
    milestones = [
        BuyProperty(
            price=Decimal(300_000),
            mortgage=Decimal(250_000),
            annual_rate=Decimal("0.04"),
            vve_monthly=Decimal(150),
        ),
        ExtraRepayment(monthly_amount=Decimal(500)),
        SellProperty(costs=Decimal(12_000)),
    ]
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
                manual_value=Decimal(100_000),
            ),
            Account(
                id=2,
                household_id=1,
                owner_person_id=1,
                name="Equity",
                kind=AccountKind.EQUITY,
                tax_treatment="nl.box3_investment",
                manual_value=Decimal(50_000),
                cost_basis=Decimal(50_000),
            ),
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                label="contribution",
                amount_monthly=Decimal(400),
                kind=CashFlowKind.CONTRIBUTION,
                target_account_id=2,
                start_date=START,
                end_date=_month(HORIZON_MONTHS),
            )
        ],
        milestones=[
            Milestone(id=n + 1, household_id=1, label=m.type, params=m, on_date=_month(i))
            for n, (i, m) in enumerate(zip((3, 10, 40), milestones, strict=True))
        ],
        start=START,
        assumptions=Assumptions(inflation=0.0, house_appreciation=0.0),
    )


def _rebalance_plan() -> PlanInput:
    """An all-equity portfolio taken to 60/40 and back to all equity, with a contribution.

    Random draws hold both an equity and a bond account in only some plans, so this pins
    the rebalance.
    """
    plan = _house_plan()
    bond = plan.accounts[1].model_copy(
        update={"id": 3, "name": "Bonds", "kind": AccountKind.BOND, "manual_value": Decimal(0)}
    )
    milestones = [
        Milestone(
            id=n + 1,
            household_id=1,
            label="rebalance",
            params=Rebalance(equity_share=Decimal(share)),
            on_date=_month(i),
        )
        for n, (i, share) in enumerate(((5, "0.6"), (30, "1")))
    ]
    return replace(plan, accounts=[*plan.accounts, bond], milestones=milestones)


def _in_austria(plan: PlanInput) -> PlanInput:
    """`plan` under Austrian tax, each holding bought for half its value."""
    accounts = [
        a.model_copy(
            update={
                "tax_treatment": _treatment("AT", a.kind),
                "cost_basis": None if a.cost_basis is None else a.cost_basis / 2,
            }
        )
        for a in plan.accounts
    ]
    household = plan.household.model_copy(update={"tax_country": "AT"})
    return replace(plan, household=household, accounts=accounts)


def _retire_plan(income_start: date, retire_on: date = START) -> PlanInput:
    """A Retire on `retire_on` and an owned income starting on `income_start`.

    Income whose first payment falls in or after the Retire month is not stopped by it
    (`domain.Retire`).
    """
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
                manual_value=Decimal(0),
            )
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                owner_person_id=1,
                label="income",
                amount_monthly=Decimal(1),
                kind=CashFlowKind.INCOME,
                start_date=income_start,
                end_date=_month(HORIZON_MONTHS),
            )
        ],
        milestones=[
            Milestone(
                id=1, household_id=1, label="retire", params=Retire(person_id=1), on_date=retire_on
            )
        ],
        start=START,
        assumptions=Assumptions(inflation=0.0, house_appreciation=0.0),
    )


@FAST
@given(plan=plans())
@example(plan=_house_plan())
@example(plan=_rebalance_plan())
def test_net_worth_is_the_accounts_plus_the_home_less_its_mortgage(plan: PlanInput) -> None:
    """Net worth equals the per-account balances plus a replayed home value less its mortgage.

    Neither side is the engine's component table: the balances are each account's own series
    and the home and mortgage are replayed from the plan's milestones.
    """
    p = project(plan)
    accounts = sum(series[0] for series in p.account_balances.values())
    ref = _reference(plan)
    np.testing.assert_allclose(
        p.net_worth[0], accounts + ref.home - ref.mortgage, rtol=1e-12, atol=1e-6
    )


@FAST
@given(plan=plans())
def test_a_projection_is_bit_identical_when_repeated(plan: PlanInput) -> None:
    """Two projections of one plan agree to the last bit, every array and metric."""
    # Pickle bytes compare every float exactly, NaNs included, through the nested dataclasses.
    assert pickle.dumps(project(plan)) == pickle.dumps(project(plan))


@FAST
@given(plan=plans(zero_rates=True))
@example(plan=_house_plan())
@example(plan=_rebalance_plan())
@example(plan=_retire_plan(_month(0)))
@example(plan=_retire_plan(_month(1)))
@example(plan=_retire_plan(_month(0).replace(day=15), retire_on=_month(1)))
def test_with_no_tax_and_no_growth_net_worth_moves_by_flows_less_costs(plan: PlanInput) -> None:
    """Under a zero regime and zero growth, net worth moves by flows and housing costs alone.

    Contributions, the cash sweep, purchases, principal repayments and sales only move money
    between components. What leaves the household is mortgage interest, VvE and selling
    costs, all replayed from the plan's inputs rather than read from the engine's totals.
    """
    p = project(plan, regime=ZeroRegime())
    ref = _reference(plan)
    assert p.one_off_costs["transfer_tax"][0] == 0.0
    np.testing.assert_allclose(
        p.net_worth[0] - p.net_worth[0, 0],
        np.cumsum(ref.inflow - ref.costs),
        rtol=0,
        atol=0.005,
    )


@FAST
@given(plan=plans(zero_rates=True, country="AT"))
@example(plan=_in_austria(_rebalance_plan()))
def test_with_no_growth_austrian_net_worth_moves_by_flows_less_costs_and_tax(
    plan: PlanInput,
) -> None:
    """Under Austria at zero growth, what leaves is the housing costs and the tax charged.

    Sales by the sweep and by a rebalance realize gains over the drawn cost bases, so the
    KESt they charge is the withdrawal tax; Austria levies no annual tax on holdings.
    """
    p = project(plan)
    ref = _reference(plan)
    tax = (
        sum(v[0].sum() for v in p.tax_paid.values()) - 2 * p.tax_paid["housing_adjustment"][0].sum()
    )
    expected = (ref.inflow - ref.costs).sum() - tax - p.one_off_costs["transfer_tax"][0]
    assert p.net_worth[0, -1] - p.net_worth[0, 0] == pytest.approx(expected, abs=0.01)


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
