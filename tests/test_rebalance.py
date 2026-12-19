"""The rebalance milestone: one move between the liquid equity and bond accounts."""

from __future__ import annotations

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
    ChangeTaxResidence,
    Household,
    LumpSumIn,
    Milestone,
    Rebalance,
)
from vuurtoren.engine import project

if TYPE_CHECKING:
    from vuurtoren.domain import PlanInput

FIRE = date(2026, 3, 1)
"""Record index 3 is the closing position of the rebalance month."""


def _account(
    account_id: int, kind: AccountKind, value: int, treatment: str, *, basis: int | None = None
) -> Account:
    return Account(
        id=account_id,
        household_id=1,
        owner_person_id=1,
        name=f"{kind.value} {account_id}",
        kind=kind,
        tax_treatment=treatment,
        manual_value=Decimal(value),
        cost_basis=Decimal(value if basis is None else basis),
        return_assumption=0.0,
    )


# A salary spent in full: the drawdown is unchanged, and the Regelbesteuerungsoption
# never refunds the KESt these tests measure at the sale.
_SALARY_SPENT = [
    CashFlow(
        id=i,
        household_id=1,
        owner_person_id=1 if kind is CashFlowKind.INCOME else None,
        label=kind.value,
        amount_monthly=Decimal(8_000),
        kind=kind,
        inflation_linked=False,
    )
    for i, kind in enumerate((CashFlowKind.INCOME, CashFlowKind.EXPENSE), start=1)
]


def _rebalance(share: str, on: date = FIRE, milestone_id: int = 1) -> Milestone:
    return Milestone(
        id=milestone_id,
        household_id=1,
        label="glide",
        on_date=on,
        params=Rebalance(equity_share=Decimal(share)),
    )


def _plan(accounts: list[Account], milestones: list[Milestone], **kw: object) -> PlanInput:
    cash = _account(1, AccountKind.CASH, 10_000, "nl.box3_bank")
    return simple_plan(
        accounts=[cash, *accounts],
        milestones=milestones,
        assumptions=Assumptions(cash_buffer_mode="off", inflation=0.0),
        **kw,
    )


def test_a_60_40_rebalance_conserves_net_worth_to_the_cent() -> None:
    """Two equity funds 75k/25k and an empty bond fund end 45k/15k/40k, nothing lost."""
    p = project(
        _plan(
            [
                _account(2, AccountKind.EQUITY, 75_000, "nl.box3_investment"),
                _account(3, AccountKind.EQUITY, 25_000, "nl.box3_investment"),
                _account(4, AccountKind.BOND, 0, "nl.box3_investment"),
            ],
            [_rebalance("0.6")],
        )
    )
    after = {i: p.account_balances[i][0, 3] for i in (2, 3, 4)}
    assert after == pytest.approx({2: 45_000.0, 3: 15_000.0, 4: 40_000.0}, abs=0.005)
    np.testing.assert_allclose(p.net_worth[0, :13], p.net_worth[0, 0], atol=0.005)


def test_a_rebalance_into_box_3_investments_is_no_phantom_gain() -> None:
    """Savings moved into a Box 3 investment are a deposit, not a return.

    From 2028 the WWR regime taxes the actual return, and with zero returns that is
    zero. Left out of the year's net inflow, the 60k moved in reads as a 60k gain.
    """
    plan = _plan(
        [
            _account(2, AccountKind.EQUITY, 0, "nl.box3_investment"),
            # A term deposit: a bond-kind holding taxed as Box 3 bank savings.
            _account(3, AccountKind.BOND, 100_000, "nl.box3_bank"),
        ],
        [_rebalance("0.6", date(2028, 3, 1))],
        start=date(2028, 1, 1),
    )
    p = project(plan)
    assert p.account_balances[2][0, 3] == pytest.approx(60_000.0, abs=0.005)
    np.testing.assert_allclose(p.tax_paid["investment_tax"][0, 0], 0.0, atol=1e-6)


def _austrian_plan(milestones: list[Milestone]) -> PlanInput:
    cash = _account(1, AccountKind.CASH, 10_000, "at.bank")
    equity = _account(2, AccountKind.EQUITY, 100_000, "at.investment", basis=50_000)
    bond = _account(3, AccountKind.BOND, 0, "at.investment")
    return simple_plan(
        household=Household(id=1, name="T", tax_country="AT"),
        accounts=[cash, equity, bond],
        cash_flows=_SALARY_SPENT,
        milestones=milestones,
        assumptions=Assumptions(cash_buffer_mode="off", inflation=0.0),
    )


def test_austria_charges_kest_on_the_gain_over_cost_basis_and_moves_the_basis() -> None:
    """Selling 40% of a 100k fund bought for 50k realizes 20k: 27.5% KESt is 5,500.

    The bond fund bought with the proceeds opens at cost, so selling it all again a
    year later realizes nothing and adds no tax.
    """
    there = project(_austrian_plan([_rebalance("0.6")]))
    assert there.tax_paid["withdrawal_tax"][0, 0] == pytest.approx(5_500.0, abs=0.005)
    assert there.account_balances[1][0, 3] == pytest.approx(10_000.0 - 5_500.0, abs=0.005)

    back = project(
        _austrian_plan([_rebalance("0.6"), _rebalance("1", date(2027, 3, 1), milestone_id=2)])
    )
    np.testing.assert_allclose(back.tax_paid["withdrawal_tax"][0, :2], [5_500.0, 0.0], atol=0.005)
    assert back.account_balances[3][0, 15] == pytest.approx(0.0, abs=0.005)


def test_locked_and_excluded_accounts_are_not_moved() -> None:
    """A locked fund, a pension and a sweep-excluded wrapper keep their balances."""
    locked = _account(4, AccountKind.EQUITY, 30_000, "nl.box3_investment").model_copy(
        update={"liquid_from": date(2040, 1, 1)}
    )
    p = project(
        _plan(
            [
                _account(2, AccountKind.EQUITY, 100_000, "nl.box3_investment"),
                _account(3, AccountKind.BOND, 0, "nl.box3_investment"),
                locked,
                _account(5, AccountKind.PENSION, 50_000, "nl.box1_pension"),
                _account(6, AccountKind.BOND, 20_000, "nl.box1_pension"),
            ],
            [_rebalance("0.5")],
        )
    )
    for account_id, value in {2: 50_000, 3: 50_000, 4: 30_000, 5: 50_000, 6: 20_000}.items():
        assert p.account_balances[account_id][0, 3] == pytest.approx(value, abs=0.005)


def test_each_monte_carlo_run_rebalances_its_own_total() -> None:
    """Runs that drifted apart in month 0 each land on 60/40 of their own total."""
    n = 5
    drift = np.linspace(-0.2, 0.2, n)

    def returns(account: Account, month: int, _n: int) -> np.ndarray | float:
        return drift if month == 0 and account.kind is AccountKind.EQUITY else 0.0

    p = project(
        _plan(
            [
                _account(2, AccountKind.EQUITY, 70_000, "nl.box3_investment"),
                _account(3, AccountKind.BOND, 30_000, "nl.box3_investment"),
            ],
            [_rebalance("0.6", date(2026, 2, 1))],
        ),
        n_runs=n,
        returns=returns,
    )
    equity, bond = p.account_balances[2][:, 2], p.account_balances[3][:, 2]
    total = 30_000 + 70_000 * (1 + drift)
    np.testing.assert_allclose(equity, 0.6 * total, atol=0.005)
    np.testing.assert_allclose(bond, 0.4 * total, atol=0.005)


@pytest.mark.parametrize("missing", [AccountKind.BOND, AccountKind.EQUITY])
def test_a_rebalance_with_nothing_to_move_into_is_refused(missing: AccountKind) -> None:
    """With no liquid account of one kind there is no mix to reach: fail loudly."""
    kept = AccountKind.EQUITY if missing is AccountKind.BOND else AccountKind.BOND
    plan = _plan([_account(2, kept, 100_000, "nl.box3_investment")], [_rebalance("0.6")])
    with pytest.raises(ValueError, match=missing.value):
        project(plan)


@pytest.mark.parametrize(("share", "kind"), [("1", AccountKind.EQUITY), ("0", AccountKind.BOND)])
def test_an_all_in_rebalance_needs_only_the_kind_it_keeps(share: str, kind: AccountKind) -> None:
    """All equity with no bond account (or the reverse) moves nothing and is no error."""
    plan = _plan([_account(2, kind, 100_000, "nl.box3_investment")], [_rebalance(share)])
    assert project(plan).account_balances[2][0, 3] == pytest.approx(100_000.0, abs=0.005)


def test_a_move_in_the_rebalance_month_comes_first_whatever_was_created_first() -> None:
    """A move and a rebalance in one month: the rebalance is taxed under the new regime.

    Created in either order, the plan projects the same, so the answer does not hang on
    which milestone the user added first.
    """
    move = Milestone(
        id=1,
        household_id=1,
        label="move",
        on_date=FIRE,
        params=ChangeTaxResidence(
            country="AT", retag={1: "at.bank", 2: "at.investment", 3: "at.investment"}
        ),
    )
    accounts = [
        _account(2, AccountKind.EQUITY, 100_000, "nl.box3_investment", basis=40_000),
        _account(3, AccountKind.BOND, 0, "nl.box3_investment"),
    ]
    first = project(
        _plan(accounts, [_rebalance("0.5", milestone_id=2), move], cash_flows=_SALARY_SPENT)
    )
    second = project(
        _plan(
            accounts,
            [move.model_copy(update={"id": 2}), _rebalance("0.5")],
            cash_flows=_SALARY_SPENT,
        )
    )
    # 30k of the 50k sold is gain over cost: 27.5% KESt.
    assert first.tax_paid["withdrawal_tax"][0, 0] == pytest.approx(8_250.0, abs=0.005)
    np.testing.assert_array_equal(first.net_worth, second.net_worth)


def test_a_glidepath_step_before_the_start_is_skipped_and_the_rest_still_fire() -> None:
    """A stored glidepath keeps projecting once its first step's month has passed.

    Today's balances already reflect a past rebalance, so it is skipped; the next step,
    inside the window, still moves the money.
    """
    accounts = [
        _account(2, AccountKind.EQUITY, 100_000, "nl.box3_investment"),
        _account(3, AccountKind.BOND, 0, "nl.box3_investment"),
    ]
    past = _rebalance("0.2", on=date(2025, 6, 1), milestone_id=2)
    p = project(_plan(accounts, [past, _rebalance("0.6")]))
    assert p.account_balances[2][0, 2] == pytest.approx(100_000.0, abs=0.005)
    assert p.account_balances[2][0, 3] == pytest.approx(60_000.0, abs=0.005)


def test_any_other_milestone_before_the_start_is_still_refused() -> None:
    """Only a rebalance is safe to skip: a past inflow or move is not in today's balances."""
    gift = Milestone(
        id=2,
        household_id=1,
        label="windfall",
        on_date=date(2025, 6, 1),
        params=LumpSumIn(amount=Decimal(1000)),
    )
    plan = _plan([_account(2, AccountKind.EQUITY, 100_000, "nl.box3_investment")], [gift])
    with pytest.raises(ValueError, match="outside the projection window"):
        project(plan)


def test_equity_share_outside_zero_to_one_is_a_validation_error() -> None:
    """A share above one would sell more bonds than exist."""
    with pytest.raises(ValueError, match="equity_share"):
        Rebalance(equity_share=Decimal("1.2"))
