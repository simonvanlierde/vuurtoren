"""The spending guardrail: the first withdrawal rule behind `Assumptions.spending_rule`."""

from dataclasses import replace
from decimal import Decimal

import numpy as np
import pytest

from test_engine import simple_plan
from vuurtoren.domain import Account, AccountKind, CashFlow, CashFlowKind
from vuurtoren.engine import Assumptions, PlanInput, project
from vuurtoren.returns import fixed_returns
from vuurtoren.scenarios import check_assumption_overrides

GUARDRAIL = Assumptions(
    cash_buffer_mode="off",
    inflation=0.0,
    spending_rule="guardrail",
    guardrail_threshold=0.8,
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


def _plan(assumptions: Assumptions = GUARDRAIL) -> PlanInput:
    """10k cash and 100k equity, untaxed, spending 1000 a month, no sweep."""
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
    return simple_plan(accounts=accounts, cash_flows=[living], assumptions=assumptions)


def test_cuts_the_month_after_a_close_below_the_line_and_restores_after_recovery() -> None:
    """Run 0 falls 30%, cuts 10% from the next month on, and spends in full again once back."""
    p = project(_plan(), n_runs=2, returns=_crash_in_run_0)
    cut = p.spending_cut[0]
    # Month 2 closes at 70k (record index 3); month 3 (index 4) is the first cut month.
    assert np.all(cut[: CRASH_MONTH + 2] == 0.0)
    assert cut[CRASH_MONTH + 2 : RECOVERY_MONTH + 2] == pytest.approx(100.0)
    # Month 10 closes at 105k, above 80% of the planned 100k: spending is back in full.
    assert np.all(cut[RECOVERY_MONTH + 2 :] == 0.0)
    # The cut is real money: run 0's cash ends the cut stretch 800 ahead of run 1's.
    cash = p.account_balances[1]
    assert cash[0, RECOVERY_MONTH + 1] - cash[1, RECOVERY_MONTH + 1] == pytest.approx(800.0)


def test_each_run_keeps_its_own_guardrail() -> None:
    """Run 0's crash cuts run 0 only: the state is per run, not shared."""
    p = project(_plan(), n_runs=2, returns=_crash_in_run_0)
    assert p.spending_cut[0].any()
    assert not p.spending_cut[1].any()


def test_a_planned_spend_down_is_not_a_crash() -> None:
    """A run that follows the plan never cuts, however far the plan draws the portfolio down.

    The buffer sells equity every month to pay 1000 of spending, so the portfolio falls
    by a fifth within two years. Returned through a wrapper, not `fixed_returns` itself,
    so the engine does build the planned line and compare against it.
    """
    spend_down = replace(GUARDRAIL, cash_buffer_mode="months")
    p = project(_plan(spend_down), returns=lambda a, m, n: fixed_returns(a, m, n))  # noqa: PLW0108  # a new object, so the planned line is built
    equity = p.account_balances[2][0]
    assert equity[-1] < 0.8 * equity[0]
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
