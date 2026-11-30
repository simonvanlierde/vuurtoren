"""The spending guardrail: the first withdrawal rule behind `Assumptions.spending_rule`."""

from dataclasses import replace
from decimal import Decimal

import numpy as np
import pytest

from test_engine import simple_plan
from vuurtoren.domain import Account, AccountKind, CashFlow, CashFlowKind
from vuurtoren.engine import Assumptions, PlanInput, project
from vuurtoren.scenarios import check_assumption_overrides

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


def _plan(assumptions: Assumptions = GUARDRAIL, salary: int = 0) -> PlanInput:
    """10k cash and 100k equity, untaxed, spending 1000 a month, no sweep.

    With no salary the portfolio funds spending from the first month: an initial
    withdrawal rate of 12000 / 100000 = 12%, and a cut above 14.4%.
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
