"""Properties of the Regelbesteuerungsoption's refund over random Austrian households.

Each December settle on an Austrian residence must book one comparison on the year's
final sale pools, and no part of it may push a charge below zero. The household
generator covers what has broken the refund before: joint and child-owned accounts,
non-reporting funds, rebalances at a gain or a loss, part first years, and moves out of
Austria and back.
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np
import pytest
from hypothesis import example, given, settings, strategies as st

import vuurtoren.engine.run
from vuurtoren.domain import (
    Account,
    AccountKind,
    Assumptions,
    CashFlow,
    CashFlowKind,
    ChangeTaxResidence,
    Household,
    Milestone,
    Person,
    PlanInput,
    Rebalance,
)
from vuurtoren.engine import project
from vuurtoren.tax.at.regime import _SECURITIES, ATTaxRegime

if TYPE_CHECKING:
    from vuurtoren.engine.state import _Run

_N_RUNS = 20
_TOL = 0.01


def _household(rng: np.random.Generator) -> PlanInput:
    n_adults = int(rng.integers(1, 3))
    people = [
        Person(
            id=p + 1,
            household_id=1,
            name=f"P{p}",
            birth_date=date(int(rng.integers(1955, 1995)), 1 + int(rng.integers(0, 12)), 1),
        )
        for p in range(n_adults)
    ]
    if rng.random() < 0.3:
        people.append(Person(id=9, household_id=1, name="Kid", birth_date=date(2018, 3, 1)))
    owners = [p.id for p in people] + [None]
    adult_owners = [p.id for p in people if p.id != 9] + [None]
    accounts = [
        Account(
            id=1,
            household_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment="at.none",
            owner_person_id=adult_owners[0],
            manual_value=Decimal(int(rng.integers(0, 30_000))),
        )
    ]
    to_nl, to_at = {1: "nl.box3_bank"}, {1: "at.none"}
    nid = 2
    for kind in (AccountKind.EQUITY, AccountKind.BOND):
        for _ in range(int(rng.integers(1, 3))):
            value = int(rng.integers(0, 400_000))
            basis = int(value * rng.uniform(0.3, 1.6))
            treatment = "at.investment_nonreporting" if rng.random() < 0.15 else "at.investment"
            accounts.append(
                Account(
                    id=nid,
                    household_id=1,
                    name=f"a{nid}",
                    kind=kind,
                    tax_treatment=treatment,
                    owner_person_id=owners[int(rng.integers(0, len(owners)))],
                    manual_value=Decimal(value),
                    cost_basis=Decimal(basis),
                )
            )
            to_nl[nid], to_at[nid] = "nl.box3_investment", treatment
            nid += 1
    if rng.random() < 0.5:
        accounts.append(
            Account(
                id=nid,
                household_id=1,
                name="bank",
                kind=AccountKind.CASH,
                tax_treatment="at.bank",
                owner_person_id=None,
                manual_value=Decimal(int(rng.integers(0, 50_000))),
            )
        )
        to_nl[nid], to_at[nid] = "nl.box3_bank", "at.bank"
    start = date(2026, 1 + int(rng.integers(0, 12)), 1)
    flows = [
        CashFlow(
            id=1,
            household_id=1,
            label="living",
            amount_monthly=Decimal(int(rng.integers(500, 7000))),
            kind=CashFlowKind.EXPENSE,
            inflation_linked=True,
        )
    ]
    for p in people:
        if p.id != 9 and rng.random() < 0.7:
            end = date(2026 + int(rng.integers(0, 6)), 1 + int(rng.integers(0, 12)), 1)
            flows.append(
                CashFlow(
                    id=10 + p.id,
                    household_id=1,
                    owner_person_id=p.id,
                    label="salary",
                    amount_monthly=Decimal(int(rng.integers(0, 7000))),
                    kind=CashFlowKind.INCOME,
                    inflation_linked=True,
                    end_date=end,
                )
            )
    milestones = [
        Milestone(
            id=100 + k,
            household_id=1,
            label=f"rebalance {k}",
            params=Rebalance(equity_share=Decimal(str(round(rng.uniform(0, 1), 2)))),
            on_date=date(2026 + int(rng.integers(0, 5)), 1 + int(rng.integers(0, 12)), 1),
        )
        for k in range(int(rng.integers(0, 4)))
    ]
    if rng.random() < 0.3:
        year = 2026 + int(rng.integers(0, 4))
        out = date(year, 1 + int(rng.integers(0, 12)), 1)
        milestones.append(
            Milestone(
                id=200,
                household_id=1,
                label="out",
                on_date=out,
                params=ChangeTaxResidence(country="NL", retag=to_nl),
            )
        )
        if rng.random() < 0.6:
            back = date(year + int(rng.integers(0, 2)), 1 + int(rng.integers(0, 12)), 1)
            if back > out:
                milestones.append(
                    Milestone(
                        id=201,
                        household_id=1,
                        label="back",
                        on_date=back,
                        params=ChangeTaxResidence(country="AT", retag=to_at),
                    )
                )
    return PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=people,
        accounts=accounts,
        cash_flows=flows,
        milestones=[m for m in milestones if m.on_date is not None and m.on_date >= start],
        start=start,
        assumptions=Assumptions(
            cash_buffer_mode="fixed",
            cash_buffer_fixed=Decimal(int(rng.integers(0, 20_000))),
            cash_sweep_order="safest_first" if rng.integers(0, 2) else "pro_rata",
        ),
    )


def _with_markets(plan: PlanInput, rng: np.random.Generator) -> PlanInput:
    """Give each fund its own return, volatility and distributions, so runs differ.

    A separate stream, so the households above stay the ones the review found.
    """
    accounts = [
        a
        if a.kind is AccountKind.CASH
        else a.model_copy(
            update={
                "return_assumption": float(rng.uniform(-0.02, 0.10)),
                "volatility_assumption": float(rng.uniform(0.0, 0.25)),
                "distribution_yield": float(rng.uniform(0.0, 0.04)),
            }
        )
        for a in plan.accounts
    ]
    return replace(plan, accounts=accounts)


def _settles(plan: PlanInput, seed: int, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Project `plan`, recording each Austrian settle's booked parts and their bounds."""
    settle = vuurtoren.engine.run._settle_refund  # noqa: SLF001
    seen: list[dict] = []

    def spy(r: _Run, year: int) -> None:
        regime = r.regime.residence
        if r.closing_states is None or not isinstance(regime, ATTaxRegime):
            settle(r, year)
            return
        yi = r.year_index[year]
        s, without = r.closing_states
        ty = r.tax_year
        final = replace(s, by_owner=ty.pool_gains(s.by_owner))
        cfg = r.regime.cfg(year)
        if without is None:
            # The guardrail's annual tax is then the year's own, after the refund.
            annual_without = None
        else:
            pools = ty.pool_gains(without.by_owner, without_rebalance=True)
            annual_without = (
                regime.annual_investment_tax(without, cfg)
                - (regime.annual_refund(replace(without, by_owner=pools), cfg)[0])
            )
        record = {
            "annual_without": annual_without,
            "cash_before": r.balances[r.cash_id].copy(),
            "single": np.add(*regime.annual_refund(final, cfg)),
            "annual_kest": r.tax_paid["investment_tax"][:, yi].copy(),
            "sale_kest": sum(
                (v for k, v in ty.withdrawal_tax_charged.items() if k[0] in _SECURITIES),
                start=np.zeros(r.n_runs),
            ),
            "withdrawal_before": r.tax_paid["withdrawal_tax"][:, yi].copy(),
        }
        settle(r, year)
        record["cash"] = r.balances[r.cash_id] - record["cash_before"]
        record["holdings"] = record["annual_kest"] - r.tax_paid["investment_tax"][:, yi]
        record["sales"] = record["withdrawal_before"] - r.tax_paid["withdrawal_tax"][:, yi]
        record["withdrawal"] = r.tax_paid["withdrawal_tax"][:, yi].copy()
        record["sweep"] = record["withdrawal"] - r.rebalance_tax[:, yi]
        record["annual_net"] = r.tax_paid["investment_tax"][:, yi] - r.rebalance_annual_tax[:, yi]
        seen.append(record)

    monkeypatch.setattr(vuurtoren.engine.run, "_settle_refund", spy)
    project(plan, n_runs=_N_RUNS, seed=seed)
    return seen


@settings(max_examples=12, deadline=None)
@given(stream=st.integers(0, 2**16), case=st.integers(0, 40))
# Found by review: the annual part priced at the close and the sale part at the settle
# saved 719 more than one comparison (0, 26) and 5,422 less (1, 60).
@example(stream=0, case=26)
@example(stream=1, case=60)
def test_the_option_books_one_comparison_and_never_a_negative_charge(
    stream: int, case: int
) -> None:
    """Both parts are one comparison on the final pools, and no charge goes below zero."""
    rng = np.random.default_rng(stream)
    for _ in range(case + 1):
        plan = _household(rng)
    plan = _with_markets(plan, np.random.default_rng([stream, case]))
    with pytest.MonkeyPatch.context() as m:
        settles = _settles(plan, case, m)
    for r in settles:
        assert np.all(r["holdings"] >= -_TOL)
        assert np.all(r["sales"] >= -_TOL)
        np.testing.assert_allclose(r["holdings"] + r["sales"], r["single"], atol=_TOL)
        # What comes back is paid into cash, once.
        np.testing.assert_allclose(r["cash"], r["single"], atol=_TOL)
        # The guardrail prices the year's annual tax without the rebalance, refund included.
        if r["annual_without"] is not None:
            np.testing.assert_allclose(r["annual_net"], r["annual_without"], atol=_TOL)
        # The year's tax never drops below what the option leaves: neither part gives
        # back more than its own charge took.
        assert np.all(r["holdings"] <= r["annual_kest"] + _TOL)
        assert np.all(r["sales"] <= r["sale_kest"] + _TOL)
        assert np.all(r["withdrawal"] >= -_TOL)
        assert np.all(r["sweep"] >= -_TOL)
        assert np.all(r["annual_net"] >= -_TOL)
