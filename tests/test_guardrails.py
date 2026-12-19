"""The spending guardrail: the first withdrawal rule behind `Assumptions.spending_rule`."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np
import pytest

from test_engine import simple_plan
from vuurtoren.domain import (
    Account,
    AccountKind,
    Assumptions,
    CashFlow,
    CashFlowKind,
    Household,
    LumpSumIn,
    Milestone,
    Person,
    PlanInput,
    Rebalance,
)
from vuurtoren.engine import month, project
from vuurtoren.scenarios import check_assumption_overrides
from vuurtoren.tax.nl.regime import NLTaxRegime

if TYPE_CHECKING:
    from vuurtoren.returns import ReturnsProvider
    from vuurtoren.tax.nl.config import NLTaxConfig
    from vuurtoren.tax.regime import YearState

GUARDRAIL = Assumptions(
    cash_buffer_mode="off",
    inflation=0.0,
    spending_rule="guardrail",
    guardrail_band=0.2,
    guardrail_cut=0.1,
)

CRASH_MONTH = 2
"""Run 0's equity falls 30% in this month and gains 50% in `RECOVERY_MONTH`."""
RECOVERY_MONTH = 10


def _crash_in_run_0(account: Account, month: int, n_runs: int) -> np.ndarray | float:
    """Run 0 crashes and recovers; every other run is flat. Cash never moves."""
    if account.kind is not AccountKind.EQUITY:
        return 0.0
    r = np.zeros(n_runs)
    if month == CRASH_MONTH:
        r[0] = -0.3
    elif month == RECOVERY_MONTH:
        r[0] = 0.5
    return r


def _month(m: int) -> date:
    """The first day of projection month `m` (`simple_plan` starts in January 2026)."""
    return date(2026 + m // 12, 1 + m % 12, 1)


def _plan(
    assumptions: Assumptions = GUARDRAIL,
    salary: int = 0,
    salary_months: tuple[int, int] | None = None,
) -> PlanInput:
    """10k cash and 100k equity, untaxed, spending 1000 a month, no sweep.

    The first month closes with 9k cash and 100k equity. The starting withdrawal rate
    is 12000 / 109000, and a cut starts above 1.2 times that rate. `salary_months`
    limits the salary to that inclusive range of month indices.
    """
    accounts = [
        Account(
            id=1,
            household_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment="nl.none",
            manual_value=Decimal(10000),
        ),
        Account(
            id=2,
            household_id=1,
            name="Equity",
            kind=AccountKind.EQUITY,
            tax_treatment="nl.none",
            manual_value=Decimal(100000),
        ),
    ]
    living = CashFlow(
        id=1,
        household_id=1,
        label="living",
        amount_monthly=Decimal(1000),
        kind=CashFlowKind.EXPENSE,
    )
    flows = [living]
    if salary:
        flows.append(
            CashFlow(
                id=2,
                household_id=1,
                label="salary",
                amount_monthly=Decimal(salary),
                kind=CashFlowKind.INCOME,
                start_date=_month(salary_months[0]) if salary_months else None,
                end_date=_month(salary_months[1]) if salary_months else None,
            )
        )
    return simple_plan(accounts=accounts, cash_flows=flows, assumptions=assumptions)


def _cash_only_plan(amount: int) -> PlanInput:
    plan = _plan()
    cash = plan.accounts[0].model_copy(update={"manual_value": Decimal(amount)})
    return replace(plan, accounts=[cash])


def test_cash_only_drawdown_cuts_before_the_balance_runs_out() -> None:
    """The fifth month closes below 23k / 1.2, so the cut starts in the sixth month."""
    p = project(_cash_only_plan(24000))
    assert np.flatnonzero(p.spending_cut[0])[:1].tolist() == [6]
    assert p.spending_cut[0, 6] == pytest.approx(100.0, abs=0.01)


def test_replenishing_an_empty_portfolio_gives_the_guardrail_a_starting_rate() -> None:
    """A windfall lets spending recover and the band apply to the replenished balance."""
    windfall = Milestone(
        id=1,
        household_id=1,
        label="Windfall",
        on_date=date(2026, 3, 1),
        params=LumpSumIn(amount=Decimal(24000)),
    )
    p = project(replace(_cash_only_plan(0), milestones=[windfall]))
    cut = p.spending_cut[0]
    # Cut from February, then restore in April, after March's windfall.
    assert cut[1:5] == pytest.approx([0.0, 100.0, 100.0, 0.0], abs=0.01)
    # A finite starting rate lets the band trigger again before the cash runs out.
    assert np.any((cut[5:] > 0) & (p.account_balances[1][0, 5:] > 0))


def test_an_empty_portfolio_keeps_cutting_while_planned_spending_exceeds_income() -> None:
    """A full cut stays active after the last actual withdrawal leaves the rate window."""
    plan = _cash_only_plan(0)
    plan = replace(plan, assumptions=replace(GUARDRAIL, guardrail_cut=1.0))
    p = project(plan)
    assert p.spending_cut[0, 2:16] == pytest.approx(1000.0, abs=0.01)


def test_cuts_the_month_after_the_rate_breaks_its_band_and_restores_after_recovery() -> None:
    """Run 0 falls 30%, cuts 10% from the next month on, and spends in full again once back."""
    p = project(_plan(), n_runs=2, returns=_crash_in_run_0)
    cut = p.spending_cut[0]
    # The crash leaves 77k spendable at record 3. The next month's expenses are cut.
    assert np.all(cut[: CRASH_MONTH + 2] == 0.0)
    assert cut[CRASH_MONTH + 2 : RECOVERY_MONTH + 2] == pytest.approx(100.0)
    # At recovery, 10200 spent over 11 months is back below the starting rate.
    assert cut[RECOVERY_MONTH + 2] == pytest.approx(0.0, abs=0.01)
    # The cut is real money: run 0's cash ends the cut stretch 800 ahead of run 1's.
    cash = p.account_balances[1]
    assert cash[0, RECOVERY_MONTH + 1] - cash[1, RECOVERY_MONTH + 1] == pytest.approx(800.0)


def test_each_run_keeps_its_own_guardrail() -> None:
    """Run 0's crash cuts run 0 only: the state is per run, not shared."""
    p = project(_plan(), n_runs=2, returns=_crash_in_run_0)
    during_crash = p.spending_cut[:, CRASH_MONTH + 2 : RECOVERY_MONTH + 2]
    assert during_crash[0].any()
    assert not during_crash[1].any()


def test_the_rule_sleeps_while_income_covers_spending() -> None:
    """A working household never cuts, whatever its portfolio does.

    Run 0 crashes and recovers; the salary pays for everything, so nothing is withdrawn
    and there is no withdrawal rate to guard.
    """
    p = project(_plan(salary=1500), n_runs=2, returns=_rally_or_crash)
    assert not p.spending_cut.any()


def _rally_or_crash(account: Account, month: int, n_runs: int) -> np.ndarray | float:
    """Run 0's equity gains 50% in `CRASH_MONTH`, run 1's loses 30%. Cash never moves."""
    if account.kind is not AccountKind.EQUITY or month != CRASH_MONTH:
        return 0.0
    return np.array([0.5, -0.3])[:n_runs]


def _equity_moves(moves: dict[int, float]) -> ReturnsProvider:
    """Run 0's equity returns `moves[month]` in those months; all else is flat."""

    def returns(account: Account, month: int, n_runs: int) -> np.ndarray | float:
        if account.kind is not AccountKind.EQUITY or month not in moves:
            return 0.0
        r = np.zeros(n_runs)
        r[0] = moves[month]
        return r

    return returns


def _with_equity(plan: PlanInput, amount: int) -> PlanInput:
    cash, equity = plan.accounts
    return replace(
        plan, accounts=[cash, equity.model_copy(update={"manual_value": Decimal(amount)})]
    )


RETIRE = 48
"""In the career-break plan: months 0-23 off, 24-47 working, retired from here."""


def test_a_year_of_work_ends_the_spell_and_retirement_sets_its_own_initial_rate() -> None:
    """A career break, two years of work, then retirement: two spells, two anchors.

    The break draws 12000 a year from about 410k: about 3%. Run 0 halves in month 40,
    while working, so retirement starts near 200k and about 6%, drifting up only as
    the balance drains. Anchored at the break's 3%, the band ends near 3.5% and
    retirement is cut within a year; anchored at retirement, two years pass uncut.
    """
    plan = _with_equity(_plan(salary=1500, salary_months=(24, RETIRE - 1)), 400000)
    p = project(plan, n_runs=2, returns=_equity_moves({40: -0.5}))
    assert not p.spending_cut[:, : RETIRE + 24].any()


def test_a_short_stretch_of_income_inside_drawdown_keeps_the_initial_rate() -> None:
    """One month of income in retirement neither ends the spell nor re-anchors it.

    Drawdown starts at 12000 / 109000, about 11%. Run 0 doubles in month 3 (under 6%),
    earns enough in month 6 to cover spending, then falls 30% in month 9: about 8%,
    still well under the 11% anchor. Re-anchored after the income month, at under 6%,
    the band would end near 7% and cut.
    """
    plan = _plan(salary=1500, salary_months=(6, 6))
    p = project(plan, n_runs=2, returns=_equity_moves({3: 1.0, 9: -0.3}))
    # Spending draining the balance alone takes the flat run 1 past its band in month 22.
    assert not p.spending_cut[:, :18].any()


def test_the_fixed_rule_changes_nothing() -> None:
    """The default rule, with guardrail figures set, projects exactly as before them."""
    fixed = replace(GUARDRAIL, spending_rule="fixed")
    plain = Assumptions(cash_buffer_mode="off", inflation=0.0)
    a = project(_plan(fixed), n_runs=2, returns=_crash_in_run_0)
    b = project(_plan(plain), n_runs=2, returns=_crash_in_run_0)
    np.testing.assert_array_equal(a.net_worth, b.net_worth)
    assert not a.spending_cut.any()


def test_an_unknown_rule_and_an_out_of_range_cut_are_refused() -> None:
    """A typo'd rule or a cut above 100% is an error, not a silent default."""
    with pytest.raises(ValueError, match="spending_rule"):
        Assumptions(spending_rule="vpw")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="guardrail_cut"):
        check_assumption_overrides({"guardrail_cut": 1.5})
    with pytest.raises(ValueError, match="guardrail_band"):
        check_assumption_overrides({"guardrail_band": -0.1})


def _twin(kind: AccountKind, cash: int) -> PlanInput:
    """Cash plus 600k in one unlocked `kind` account, untaxed and flat, spending 2000."""
    accounts = [
        Account(
            id=1,
            household_id=1,
            owner_person_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment="nl.none",
            manual_value=Decimal(cash),
        ),
        Account(
            id=2,
            household_id=1,
            owner_person_id=1,
            name="Pot",
            kind=kind,
            tax_treatment="nl.none",
            manual_value=Decimal(600000),
            liquid_from=date(2026, 1, 1),
        ),
    ]
    living = CashFlow(
        id=1,
        household_id=1,
        label="living",
        amount_monthly=Decimal(2000),
        kind=CashFlowKind.EXPENSE,
    )
    assumptions = replace(GUARDRAIL, cash_buffer_mode="months")
    return simple_plan(accounts=accounts, cash_flows=[living], assumptions=assumptions)


@pytest.mark.parametrize(
    "cash",
    [
        pytest.param(5000, id="cash-at-buffer"),  # pension left out: the rate never rises
        pytest.param(30000, id="cash-above-buffer"),  # pension left out: cuts almost at once
    ],
)
def test_an_unlocked_pension_counts_like_the_equity_it_could_have_been(cash: int) -> None:
    """The rate's base is what the sweep may sell, so the account's kind changes nothing."""
    pension = project(_twin(AccountKind.PENSION, cash))
    equity = project(_twin(AccountKind.EQUITY, cash))
    assert equity.spending_cut.any()
    np.testing.assert_array_equal(pension.spending_cut, equity.spending_cut)


TAX_FROM = 2028
"""`_LateTax` charges nothing before this year, like a new wealth tax coming in."""


class _LateTax(NLTaxRegime):
    """Untaxed until `since`, then a flat annual bill or a share of every sale."""

    def __init__(self, *, annual: float = 0.0, on_sale: float = 0.0, since: int = TAX_FROM):
        self.annual, self.on_sale, self.since = annual, on_sale, since

    def annual_investment_tax(self, s: YearState, cfg: NLTaxConfig) -> np.ndarray:
        del cfg
        return np.full_like(s.home_value, self.annual if s.year >= self.since else 0.0)

    def withdrawal_taxed_treatments(self) -> frozenset[str]:
        return frozenset({"nl.none"})

    def withdrawal_tax(self, amount: np.ndarray, *, year: int, **_: object) -> np.ndarray:
        return amount * (self.on_sale if year >= self.since else 0.0)


@pytest.mark.parametrize(
    "regime",
    [
        pytest.param(_LateTax(annual=15000.0), id="annual-tax"),
        pytest.param(_LateTax(on_sale=0.5), id="tax-on-sale"),
    ],
)
def test_tax_paid_from_the_portfolio_counts_as_withdrawn(regime: _LateTax) -> None:
    """A tax that starts later raises the withdrawal rate the way more spending would.

    1M of equity pays 1000 a month: a 1.2% rate that the slow drain leaves inside its
    band for years. From 2028, either 15000 a year or half of each sale goes to tax, so
    the portfolio pays out at least 1.7% and the guardrail cuts within 2029.
    """
    plan = _with_equity(_plan(replace(GUARDRAIL, cash_buffer_mode="months")), 1_000_000)
    p = project(plan, regime=regime)
    in_2029 = slice(37, 49)
    assert not p.spending_cut[0, :25].any()
    assert p.spending_cut[0, in_2029].any()


@pytest.mark.parametrize(
    "regime",
    [
        pytest.param(_LateTax(annual=15000.0, since=2026), id="first-close"),
        pytest.param(_LateTax(on_sale=0.3, since=2026), id="first-sale"),
    ],
)
def test_a_steady_tax_first_seen_after_the_anchor_month_does_not_cut(regime: _LateTax) -> None:
    """The spell anchors in its first month, before any close or sale has charged a tax.

    The first bill lands in December; the first sale waits until the 10k of cash falls
    to its 6k buffer. Counted only from then, either one looks like spending that jumped.
    """
    plan = _with_equity(_plan(replace(GUARDRAIL, cash_buffer_mode="months")), 1_000_000)
    p = project(plan, regime=regime)
    assert not p.spending_cut[0, :61].any()


@pytest.mark.parametrize(
    ("country", "us_person"),
    [
        pytest.param("AT", False, id="AT"),
        pytest.param("NL", True, id="NL-US-person"),
        pytest.param("AT", True, id="AT-US-person"),
    ],
)
def test_a_rebalance_s_tax_is_not_read_as_tax_on_spending(*, country: str, us_person: bool) -> None:
    """A rebalance's tax is a one-off cost of the switch, not tax on what is spent.

    The guardrail prices each euro of spending at the year's withdrawal tax over what
    the sweep sold, plus the year's annual tax. A rebalance is not spending, so neither
    the KESt on its sale nor the US tax on the gain it realized enters that price. Here
    it sells 500k of equity with a 125k gain: counted as spending tax, either one cuts
    from 2028, though the portfolio is far too large to cut on wealth alone.
    """
    bank, investment = (
        ("at.bank", "at.investment") if country == "AT" else ("nl.box3_bank", "nl.box3_investment")
    )
    overlay = "us.non_pfic" if us_person else None

    def account(id_: int, kind: AccountKind, treatment: str, value: int, basis: int) -> Account:
        return Account(
            id=id_,
            household_id=1,
            owner_person_id=1,
            name=kind.value,
            kind=kind,
            tax_treatment=treatment,
            overlay_treatment=None if kind is AccountKind.CASH else overlay,
            manual_value=Decimal(value),
            cost_basis=Decimal(basis),
        )

    accounts = [
        account(1, AccountKind.CASH, bank, 10_000, 10_000),
        account(2, AccountKind.EQUITY, investment, 1_000_000, 750_000),
        account(3, AccountKind.BOND, investment, 0, 0),
    ]
    person = Person(
        id=1,
        household_id=1,
        name="A",
        birth_date=date(1980, 1, 1),
        us_person=us_person,
        us_filing_status="single" if us_person else None,
    )
    living = CashFlow(
        id=1,
        household_id=1,
        label="living",
        amount_monthly=Decimal(2500),
        kind=CashFlowKind.EXPENSE,
    )
    # A salary spent in full leaves the drawdown as it is, and keeps an Austrian
    # household out of the Regelbesteuerungsoption: its refunds would move the anchor.
    salary = [
        CashFlow(
            id=i,
            household_id=1,
            owner_person_id=1 if kind is CashFlowKind.INCOME else None,
            label=kind.value,
            amount_monthly=Decimal(8000),
            kind=kind,
        )
        for i, kind in enumerate((CashFlowKind.INCOME, CashFlowKind.EXPENSE), start=2)
    ]
    plan = simple_plan(
        household=Household(id=1, name="T", tax_country=country),
        people=[person],
        accounts=accounts,
        cash_flows=[living, *salary],
        assumptions=replace(GUARDRAIL, cash_buffer_mode="months"),
    )
    glide = Milestone(
        id=1,
        household_id=1,
        label="glide",
        on_date=date(2027, 6, 1),
        params=Rebalance(equity_share=Decimal("0.5")),
    )
    held = project(plan).spending_cut[0]
    rebalanced = project(replace(plan, milestones=[glide])).spending_cut[0]
    np.testing.assert_array_equal(rebalanced[:49], held[:49])


def test_the_regelbesteuerungsoption_refund_nets_against_the_tax_on_spending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A no-income Austrian household gets its sale KESt back, so spending costs no tax.

    The refund counted in full while the KESt it gave back counted only on the share of
    sales that paid for spending, so a year whose sweep also refilled the buffer or paid
    a tax bill read as a negative tax on spending.
    """

    def account(id_: int, kind: AccountKind, treatment: str, value: int, basis: int) -> Account:
        return Account(
            id=id_,
            household_id=1,
            owner_person_id=1,
            name=kind.value,
            kind=kind,
            tax_treatment=treatment,
            manual_value=Decimal(value),
            cost_basis=Decimal(basis),
        )

    plan = simple_plan(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1980, 1, 1))],
        accounts=[
            account(1, AccountKind.CASH, "at.bank", 10_000, 10_000),
            account(2, AccountKind.EQUITY, "at.investment", 1_000_000, 750_000),
            account(3, AccountKind.BOND, "at.investment", 0, 0),
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                label="living",
                amount_monthly=Decimal(2500),
                kind=CashFlowKind.EXPENSE,
            )
        ],
        milestones=[
            Milestone(
                id=1,
                household_id=1,
                label="glide",
                on_date=date(2027, 6, 1),
                params=Rebalance(equity_share=Decimal("0.5")),
            )
        ],
        assumptions=replace(GUARDRAIL, cash_buffer_mode="months"),
    )
    priced: list[float] = []
    original = month._portfolio_tax  # noqa: SLF001

    def spy(run: object, i: int, annual: np.ndarray) -> np.ndarray | None:
        tax = original(run, i, annual)  # ty: ignore[invalid-argument-type]
        if tax is not None:
            priced.append(float(tax[0]))
        return tax

    monkeypatch.setattr(month, "_portfolio_tax", spy)
    project(plan)
    assert priced
    # Never negative. Not quite zero: the sweep after the rebalance year's close sells
    # 11 of gain whose KESt no year's option sees (`_TaxYear.sold_after_close`).
    assert min(priced) >= -0.01
    assert max(priced) < 5.0
