"""The spending guardrail: the first withdrawal rule behind `Assumptions.spending_rule`."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np
import pytest

from test_engine import simple_plan
from vuurtoren.domain import Account, AccountKind, CashFlow, CashFlowKind
from vuurtoren.engine import Assumptions, PlanInput, project
from vuurtoren.scenarios import check_assumption_overrides

if TYPE_CHECKING:
    from vuurtoren.returns import ReturnsProvider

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

    With no salary the portfolio funds spending from the first month: an initial
    withdrawal rate of 12000 / 100000 = 12%, and a cut above 14.4%. `salary_months`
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


def test_cuts_the_month_after_the_rate_breaks_its_band_and_restores_after_recovery() -> None:
    """Run 0 falls 30%, cuts 10% from the next month on, and spends in full again once back."""
    p = project(_plan(), n_runs=2, returns=_crash_in_run_0)
    cut = p.spending_cut[0]
    # Month 2 closes at 70k (record index 3): a 17% rate. Month 3 (index 4) is cut.
    assert np.all(cut[: CRASH_MONTH + 2] == 0.0)
    assert cut[CRASH_MONTH + 2 : RECOVERY_MONTH + 2] == pytest.approx(100.0)
    # Month 10 closes at 105k: 11 months, 10200 spent, an 11% rate, back under 12%.
    assert np.all(cut[RECOVERY_MONTH + 2 :] == 0.0)
    # The cut is real money: run 0's cash ends the cut stretch 800 ahead of run 1's.
    cash = p.account_balances[1]
    assert cash[0, RECOVERY_MONTH + 1] - cash[1, RECOVERY_MONTH + 1] == pytest.approx(800.0)


def test_each_run_keeps_its_own_guardrail() -> None:
    """Run 0's crash cuts run 0 only: the state is per run, not shared."""
    p = project(_plan(), n_runs=2, returns=_crash_in_run_0)
    assert p.spending_cut[0].any()
    assert not p.spending_cut[1].any()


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


def test_a_year_of_work_ends_the_spell_and_retirement_sets_its_own_initial_rate() -> None:
    """A career break, two years of work, then retirement: two spells, two anchors.

    The break (months 0-23) draws at 12000 / 100000 = 12%. Run 0 halves in month 40,
    while working, so retirement (month 48 on) draws at 12000 / 50000 = 24% from the
    start and holds there. Anchored at the break's 12%, that is far past the band and
    spending would be cut; anchored at retirement, nothing moved, so nothing is cut.
    """
    plan = _plan(salary=1500, salary_months=(24, 47))
    p = project(plan, n_runs=2, returns=_equity_moves({40: -0.5}))
    assert not p.spending_cut.any()


def test_a_short_stretch_of_income_inside_drawdown_keeps_the_initial_rate() -> None:
    """One month of income in retirement neither ends the spell nor re-anchors it.

    Run 0 doubles in month 3 (a 6% rate against the 12% anchor), earns enough in month 6
    to cover spending, then falls 20% in month 9: about 7.5%, still under the 12% anchor.
    Re-anchored at the 6% after the income month, the band would end at 7.2% and cut.
    """
    plan = _plan(salary=1500, salary_months=(6, 6))
    p = project(plan, n_runs=2, returns=_equity_moves({3: 1.0, 9: -0.2}))
    assert not p.spending_cut.any()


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
