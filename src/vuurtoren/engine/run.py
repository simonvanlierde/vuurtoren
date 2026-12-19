"""The run loop: `project` opens a run, walks it month by month and returns it."""

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np

from vuurtoren.domain import (
    AccountKind,
    Assumptions,
    PlanInput,
    ScenarioOverrides,
    TaxOverrides,
    needs_owner,
    pension_label,
)
from vuurtoren.engine.calendar import (
    _horizon_months,
    _month_after,
    _month_starts,
    _parse_age_override,
    projection_months,
)
from vuurtoren.engine.metrics import FireMetrics, _fire_metrics, _first_hit
from vuurtoren.engine.milestones import _fire_milestone, _schedule_milestones
from vuurtoren.engine.month import _apply_flows, _grow, _pay_housing, _sweep_cash
from vuurtoren.engine.state import _COMPONENTS, _FlowState, _Home, _Run, _TaxYear
from vuurtoren.engine.tax_year import (
    _close_tax_year,
    _settle_contribution_relief,
    _true_up_withdrawal_tax,
)
from vuurtoren.returns import ReturnsProvider, fixed_returns, gaussian_returns
from vuurtoren.tax.household import HouseholdTax
from vuurtoren.tax.registry import check_treatments, overlays_for, regime_for

if TYPE_CHECKING:
    from datetime import date

    from vuurtoren.tax.regime import TaxRegime


@dataclass(frozen=True)
class Projection:
    """Everything `project` computed, as numpy arrays the API layer serialises.

    Index 0 of every monthly series is the opening position, before the first month's
    activity, so `months` is one longer than the number of months actually simulated.
    """

    months: list[date]
    net_worth: np.ndarray
    inflation_factor: np.ndarray
    """Cumulative price level per month index, shape (n_months,); 1.0 at index 0.

    Deterministic even under Monte Carlo — inflation is not sampled — so it is
    one 1-D series, not per-run. Divide any nominal series by this for a real,
    "today's euros" view; a real/nominal mix on one axis is worse than either."""
    components: dict[str, np.ndarray]
    tax_paid: dict[str, np.ndarray]
    """Per tax year, shape (n_runs, n_years).

    Keys: "investment_tax", "housing_adjustment", "withdrawal_tax", "contribution_relief".
    The adjustment and the relief are refunds: positive lowers the tax.

    Country-neutral names: the engine does not know these are Box 3 and HRA.
    """
    one_off_costs: dict[str, np.ndarray]
    """Shape (n_runs,). Keys: "transfer_tax"."""
    flow_totals: dict[str, np.ndarray]
    """Monthly flow totals, shape (n_records,), run-independent (flows and the
    mortgage are the same in every run). Keys: "income", "expenses", "contributions",
    "housing" (mortgage payment actually debited plus VvE). Index 0 is the opening
    position and always 0. View 6's chart data."""
    investment_income: np.ndarray
    """Per-month euro gain on liquid investments, shape (n_runs, n_records), net of TER.
    The crossover chart's passive-income line; per-run because returns are sampled."""
    fire: FireMetrics
    account_balances: dict[int, np.ndarray]
    """Per account id, the monthly balance series, shape (n_runs, n_records).

    Already computed for the cash-shortfall check and the FIRE metrics, and exposed rather
    than recomputed — the reporting layer needs a *peak during the year* per account, which
    `components` cannot give it because that aggregates by economic kind and throws the
    account away. Read-only output: nothing in the engine reads this back.
    """
    cash_shortfall: list[date | None]
    """Per run, the month the cash account first goes negative — None if it never does.

    The buffer (step 8) sells investments to keep cash off the floor, but it is
    best-effort: the engine does not invent money. A date here therefore means the
    eligible investments ran dry too, and every figure after it describes a household
    that is genuinely insolvent rather than one the engine simply never rebalanced.
    """
    spending_cut: np.ndarray
    """Per run, the euros of EXPENSE flows the withdrawal rule held back each month, shape
    (n_runs, n_records). All zero under the fixed rule. `flow_totals["expenses"]` stays
    the planned spending, so actual spending is that minus this."""
    contribution_room: dict[int, np.ndarray]
    """Per person id, how much of their pension premiums each tax year may deduct
    (`TaxRegime.contribution_room`), shape (n_runs, n_years). Filled each December."""

    def success_probability(self, min_end_net_worth: float | None = None) -> float:
        """Fraction of runs that never ran the cash account dry.

        With `min_end_net_worth` set (the bequest floor / die-with-zero knob), a run must
        also finish with at least that much net worth: success becomes leaving something
        behind, not merely staying solvent. None keeps the plain solvency definition.
        """
        n_runs = self.net_worth.shape[0]
        solvent = (d is None for d in self.cash_shortfall)
        if min_end_net_worth is None:
            return sum(solvent) / n_runs
        end = self.net_worth[:, -1]
        return sum(s and end[r] >= min_end_net_worth for r, s in enumerate(solvent)) / n_runs

    def solvent_fraction(self) -> list[float]:
        """Fraction of runs still solvent at each month.

        The other half of "rich, broke or dead". A run counts as solvent for every month
        strictly before its `cash_shortfall`, and broke from then on: once the cash account
        is empty the figures after it describe a household on an overdraft, so the plan
        failed there and stayed failed.
        """
        n_runs = self.net_worth.shape[0]
        broke_from = np.full(n_runs, len(self.months), dtype=int)
        for r, d in enumerate(self.cash_shortfall):
            if d is not None:
                broke_from[r] = self.months.index(d)
        month_idx = np.arange(len(self.months))[None, :]
        counts = (month_idx < broke_from[:, None]).sum(axis=0).astype(float).tolist()
        return [n / n_runs for n in counts]


def _index_inflation(assumptions: Assumptions) -> float | None:
    """The rate tax allowances are indexed by, or None when indexing is off."""
    return assumptions.inflation if assumptions.index_tax_allowances else None


def project(
    plan: PlanInput,
    *,
    n_runs: int = 1,
    seed: int | None = None,
    returns: ReturnsProvider | None = None,
    tax_overrides: TaxOverrides | None = None,
    regime: TaxRegime | None = None,
) -> Projection:
    """Walk the plan month by month and return the whole projection.

    The deterministic projection is this same code with `n_runs=1` and a constant
    returns provider; every balance is a `(n_runs,)` array throughout. Each month runs
    nine numbered steps, and the order is load-bearing: income, expenses (scaled by the
    spending rule, which reads the month before's close) and contributions (1-3),
    milestones (4), growth (5), the mortgage, VvE and house appreciation (6), then the
    cash-buffer sweep (8) and the record (9). In December the sweep runs before the
    annual tax close (7) and again after it, and the year's withdrawal tax is then trued
    up against its full income.

    Args:
        plan: The household, accounts, flows, milestones and assumptions to project.
        n_runs: Number of Monte Carlo runs. 1 is the deterministic projection.
        seed: Seed for the default Monte Carlo provider, so a chart reproduces.
        returns: Monthly returns provider. Defaults to `fixed_returns` for a single run
            and `gaussian_returns(seed)` for more, so `n_runs > 1` never silently
            produces identical runs.
        tax_overrides: The scenario's tax-figure overrides, which the regime reads.
            Every other override group is applied to `plan` by
            `scenarios.apply_scenario` before it gets here.
        regime: Tax regime to start under. Defaults to the household's `tax_country`;
            a ChangeTaxResidence milestone switches it mid-projection.

    Returns:
        The monthly series, per-year tax, one-off costs and FIRE metrics.

    Raises:
        ValueError: A plan the engine cannot run — no CASH account, a horizon that ends
            before it starts, a milestone that fires outside the window or references
            something that does not exist, a gift beyond its exemption, a PENSION
            account with no owner, or a mortgage that would amortise negatively.
        NotImplementedError: A non-own-occupancy purchase, or a second property bought
            while a mortgage is still outstanding.
    """
    if returns is None:
        # n_runs > 1 with no explicit provider is the Monte Carlo path;
        # forgetting a provider must not silently produce 10,000 identical runs.
        returns = gaussian_returns(seed) if n_runs > 1 else fixed_returns

    run = _open_run(plan, n_runs=n_runs, tax_overrides=tax_overrides, regime=regime)
    plan = run.plan
    # calc_months drives milestone/cash-flow matching (`when` = start of that month).
    # months is the returned, chart-facing labels: one longer, since index 0 holds the
    # true opening position.
    calc_months = run.calc_months
    months = projection_months(plan)
    milestone_fires = _schedule_milestones(run)

    # Geometric, unlike `fixed_returns`, and deliberately so: inflation is a year-on-year
    # price-level change (what CBS and the ECB publish), so a 2% assumption has to deliver
    # exactly 2% over twelve months. A nominal rate like `return_assumption` is a
    # different kind of number and compounds past its own headline figure.
    monthly_inflation = (1.0 + plan.assumptions.inflation) ** (1 / 12) - 1.0

    for i, when in enumerate(calc_months):
        inflation_factor = (1.0 + monthly_inflation) ** i
        # 1-3: income, expenses, contributions.
        _apply_flows(run, when, i, inflation_factor)
        # 4: milestones.
        for fire, milestone in milestone_fires:
            if fire == when:
                _fire_milestone(run, milestone, when, inflation_factor)
        # 5: growth.
        _grow(run, returns, i)
        # 6: mortgage and VvE.
        vve_now = _pay_housing(run, when, i, inflation_factor)
        # 7-8: annual tax and the cash buffer. In December the sweep runs first, so a sale
        # it makes is a gain of the year it closes (the US overlay charges realized gains
        # at the close), then again after the close, which covers the wealth-tax debit in
        # the month it lands rather than showing a one-month phantom overdraft. That second
        # sweep's inflow falls into the next year's accumulator, which the close has just
        # reset. A December sale is still the closing year's payout: its income and sale
        # pools close only below, once the year's last sale is in.
        sweeping = plan.assumptions.cash_buffer_mode != "off"
        if when.month == 12:
            if sweeping:
                _sweep_cash(run, when, inflation_factor, vve_now)
            _close_tax_year(run, when)
        if sweeping:
            _sweep_cash(run, when, inflation_factor, vve_now)
        if when.month == 12:
            _true_up_withdrawal_tax(run, when.year)
            _settle_contribution_relief(run, when.year)
            run.tax_year.close_payouts()
        # 9: record — closing position for month `when`, at record index i + 1
        # (index 0 holds the opening position, recorded by `_open_run`).
        run.record(i + 1)

    net_worth = np.sum(list(run.recorded.values()), axis=0)
    # Per-index price level: index k is k months from start, so (1 + monthly)^k. The
    # in-loop `inflation_factor` deflates within a month; this snapshots the level at
    # each recorded month-end. Both derive from the same geometric monthly rate.
    price_level = (1.0 + monthly_inflation) ** np.arange(len(months))
    fire = _fire_metrics(
        plan,
        months,
        run.history,
        run.recorded,
        n_runs,
        run.investment_drag,
        run.year_index,
        price_level,
    )
    return Projection(
        months=months,
        net_worth=net_worth,
        inflation_factor=price_level,
        components=run.recorded,
        tax_paid=run.tax_paid,
        one_off_costs=run.one_off_costs,
        flow_totals=run.flow_totals,
        investment_income=run.investment_income,
        fire=fire,
        account_balances=run.history,
        cash_shortfall=_first_hit(run.history[run.cash_id] < 0, months),
        spending_cut=run.spending_cut,
        contribution_room=run.contribution_room,
    )


def _with_pension_unlocks(plan: PlanInput, regime: HouseholdTax) -> PlanInput:
    """`plan` with every owned PENSION account's unlock date filled in.

    A PENSION account with an owner and no stored liquid_from unlocks at the owner's
    derived state-pension date: pension_age_override first, then the regime's schedule
    under the AOW growth assumption. An explicitly stored date is the user's knowledge of
    their own contract and always wins. NOTE: derived from the regime the projection
    starts with; a mid-projection ChangeTaxResidence does not re-derive it.
    """
    people_by_id = {p.id: p for p in plan.people}
    effective_accounts = []
    for account in plan.accounts:
        effective = account
        if (
            account.kind is AccountKind.PENSION
            and account.liquid_from is None
            and account.owner_person_id is not None
        ):
            owner = people_by_id.get(account.owner_person_id)
            if owner is None:
                msg = (
                    f"account {account.name!r} is owned by unknown person {account.owner_person_id}"
                )
                raise ValueError(msg)
            if owner.pension_age_override is not None:
                unlock = _month_after(
                    owner.birth_date, _parse_age_override(owner.pension_age_override)
                )
            else:
                # Month-start, like the override path: the sweep compares month starts, so
                # a mid-month statutory date would unlock a month late.
                unlock = regime.state_pension_date(
                    owner.birth_date,
                    sex=owner.sex,
                    growth=plan.assumptions.state_pension_growth_months_per_decade,
                ).replace(day=1)
            effective = account.model_copy(update={"liquid_from": unlock})
        effective_accounts.append(effective)
    return replace(plan, accounts=effective_accounts)


def _open_run(
    plan: PlanInput,
    *,
    n_runs: int,
    tax_overrides: TaxOverrides | None,
    regime: TaxRegime | None,
) -> _Run:
    """Everything `project` sets up before the first month, opening position recorded."""
    active_country = plan.household.tax_country
    # Every projection runs through the composite, even with nothing to compose. Putting
    # the wrapper in unconditionally means the overlay path is the only path and cannot
    # rot unexercised, and a caller-supplied regime simply becomes the residence half of
    # it.
    overlays = overlays_for(
        plan.people, residence=active_country, usd_to_eur=plan.assumptions.usd_to_eur
    )
    for owner, overlay in overlays:
        # Fail before the first month rather than mid-projection: an unelected PFIC is a
        # position the app refuses to model, and the message names the ways out.
        overlay.validate_accounts(plan.accounts, person=owner)
    # The household's country can change after its accounts were saved, so this is
    # checked here, not only at save. It also refuses an unregistered country.
    check_treatments(plan.accounts, active_country, regime=regime)
    residence_regime = regime or regime_for(active_country)
    for account in plan.accounts:
        # Save refuses this; a row stored before that rule may still have no owner, and
        # its payouts would be taxed on nobody's income, below AOW age.
        if needs_owner(account.kind, account.tax_treatment) and account.owner_person_id is None:
            label = pension_label(account.name, account.kind, account.tax_treatment)
            msg = f"{label} has no owner: pick an owner in Accounts"
            raise ValueError(msg)
    household_tax = HouseholdTax(
        residence=residence_regime,
        overlays=overlays,
        overrides=ScenarioOverrides(tax=tax_overrides) if tax_overrides else None,
        index_inflation=_index_inflation(plan.assumptions),
    )
    plan = _with_pension_unlocks(plan, household_tax)

    n_records = _horizon_months(plan) + 1
    balances: dict[int, np.ndarray] = {
        a.id: np.full(n_runs, float(a.manual_value or Decimal(0)))
        for a in plan.accounts
        if a.id is not None
    }
    cash_ids = [a.id for a in plan.accounts if a.kind is AccountKind.CASH and a.id is not None]
    if not cash_ids:
        msg = "the plan needs at least one CASH account to absorb cash flow"
        raise ValueError(msg)

    calc_months = _month_starts(plan.start, n_records - 1)
    years = sorted({m.year for m in calc_months})
    account_ids = [a.id for a in plan.accounts if a.id is not None]
    run = _Run(
        plan=plan,
        n_runs=n_runs,
        regime=household_tax,
        # Lowest id, not first in the list: `plan.accounts` arrives from an unordered
        # query, and with two CASH accounts of different tax_treatment the choice of which
        # one absorbs every flow moves the Box 3 base. Must not depend on row order.
        cash_id=min(cash_ids),
        balances=balances,
        basis={
            a.id: (
                np.full(n_runs, float(a.cost_basis))
                if a.cost_basis is not None
                else balances[a.id].copy()
            )
            for a in plan.accounts
            if a.id is not None
        },
        home=_Home(value=np.zeros(n_runs), mortgage=np.zeros(n_runs), bought_on=plan.start),
        # Placeholder base, replaced below once the run can sum its own balances.
        tax_year=_TaxYear(n_runs, account_ids, np.zeros(n_runs)),
        flows=_FlowState.initial(plan.cash_flows),
        calc_months=calc_months,
        year_index={y: i for i, y in enumerate(years)},
        recorded={name: np.zeros((n_runs, n_records)) for name in _COMPONENTS},
        history={i: np.zeros((n_runs, n_records)) for i in account_ids},
        investment_income=np.zeros((n_runs, n_records)),
        flow_totals={
            k: np.zeros(n_records) for k in ("income", "expenses", "contributions", "housing")
        },
        tax_paid={
            "investment_tax": np.zeros((n_runs, len(years))),
            "housing_adjustment": np.zeros((n_runs, len(years))),
            "withdrawal_tax": np.zeros((n_runs, len(years))),
            "contribution_relief": np.zeros((n_runs, len(years))),
        },
        one_off_costs={"transfer_tax": np.zeros(n_runs)},
        investment_drag=np.zeros((n_runs, len(years))),
        contribution_room={p.id: np.zeros((n_runs, len(years))) for p in plan.people},
    )
    # The actual-return base opens at the projection start, so even the first tax year
    # has a computable investment gain — without this, a plan whose first December falls
    # under the WWR regime (start year >= regime_switch_year) cannot be taxed at all. A
    # mid-year start measures the gain since `start`, not since 1 January; the months
    # before the projection are unknowable.
    run.tax_year.year_start_investments = run.investment_base()
    run.record(0)
    return run
