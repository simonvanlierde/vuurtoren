"""The monthly steps outside milestones and the December close.

Flows (steps 1-3), growth (5), housing (6) and the cash-buffer sweep (8), with the
withdrawal rule that scales spending.
"""

from functools import partial
from typing import TYPE_CHECKING

import numpy as np

from vuurtoren.domain import AccountKind, CashFlowKind, PlanInput
from vuurtoren.engine.calendar import flow_active
from vuurtoren.engine.state import _component_of, _FlowState, _Run
from vuurtoren.engine.tax_year import _book_moves
from vuurtoren.sweep import apply_sweep, sellable_accounts

if TYPE_CHECKING:
    from datetime import date

    from vuurtoren.returns import ReturnsProvider


def _buffer_target(
    plan: PlanInput,
    when: date,
    inflation_factor: float,
    fixed_outflow: float,
    flows: _FlowState | None = None,
) -> float:
    """How much cash the household wants on hand in month `when`.

    Run-independent — spending, the mortgage payment and the VvE are the same in every
    run — so this returns a scalar and numpy broadcasts it against the (n_runs,)
    balances. `fixed_outflow` is the month's non-flow outflow (mortgage payment + VvE).

    In months mode the expense side is computed with the same rule step 2 uses to
    debit: each active EXPENSE flow at its current `_FlowState` amount, inflated only
    where `inflation_linked` is set. A parallel rule here could drift from what is
    actually spent — which is why the engine passes its live flow state in.
    """
    a = plan.assumptions
    if a.cash_buffer_mode == "fixed":
        target = float(a.cash_buffer_fixed)
        return target * inflation_factor if a.cash_buffer_inflation_linked else target

    # The mortgage is debited in step 6 and is never an EXPENSE flow, so counting only
    # EXPENSE flows would size an owner's buffer as if its largest outflow did not
    # exist. Rent is an ordinary EXPENSE flow and is already counted, so leaving the
    # mortgage out would hand the buy scenario a smaller buffer than the rent scenario
    # as a pure artefact.
    state = flows if flows is not None else _FlowState.initial(plan.cash_flows)
    outflow = fixed_outflow
    for flow in plan.cash_flows:
        if flow.kind is not CashFlowKind.EXPENSE or not flow_active(flow, when):
            continue
        outflow += state.amount(flow, inflation_factor)
    return a.cash_buffer_months * outflow


def _apply_flows(run: _Run, when: date, i: int, inflation_factor: float) -> None:
    """Steps 1-3: income, expenses and contributions at their current `_FlowState` amounts.

    Change and retire milestones from earlier months are therefore in force.
    """
    balances, cash_id = run.balances, run.cash_id
    factor = _spending_factor(run, i)
    for flow in run.plan.cash_flows:
        if not flow_active(flow, when):
            continue
        amount = run.flows.amount(flow, inflation_factor)
        if flow.kind is CashFlowKind.INCOME:
            balances[cash_id] += amount
            run.flow_totals["income"][i + 1] += amount
            run.tax_year.earn(flow.owner_person_id, amount)
        elif flow.kind is CashFlowKind.EXPENSE:
            spent = amount * factor
            balances[cash_id] -= spent
            run.flow_totals["expenses"][i + 1] += amount
            run.spending_cut[:, i + 1] += amount - spent
        elif flow.kind is CashFlowKind.CONTRIBUTION:
            balances[cash_id] -= amount
            run.flow_totals["contributions"][i + 1] += amount
            if flow.target_account_id is not None:
                run.deposit(flow.target_account_id, amount)
                target = run.accounts_by_id[flow.target_account_id]
                run.tax_year.contribute((target.tax_treatment, target.owner_person_id), amount)


_SPELL_END_MONTHS = 12


def _spending_factor(run: _Run, i: int) -> np.ndarray | float:
    """The withdrawal rule: month `i`'s multiplier on every EXPENSE flow, per run.

    Reads record indices up to `i`, the close of the month before, so a rule reacts the
    month after. The one hook a new rule plugs into; see `Assumptions.spending_rule`.
    """
    a = run.plan.assumptions
    if a.spending_rule == "fixed":
        return 1.0
    totals = run.flow_totals
    planned_gap = totals["expenses"][i] + totals["housing"][i] - totals["income"][i]
    if run.drawdown_from is None:
        if planned_gap <= 0.0:
            return 1.0
        run.drawdown_from = i
    elif planned_gap > 0.0:
        run.covered_months = 0
    else:
        run.covered_months += 1
        if run.covered_months == _SPELL_END_MONTHS:
            # A year of income paying for everything ends the spell: the next shortfall
            # (retirement after a career break) measures its own initial rate.
            run.drawdown_from = None
            run.initial_rate = None
            run.cutting = np.zeros(run.n_runs, dtype=bool)
            run.covered_months = 0
            return 1.0
    window = slice(max(run.drawdown_from, i - 11), i + 1)
    funded = (
        totals["expenses"][window] + totals["housing"][window] - totals["income"][window]
    ) - run.spending_cut[:, window]
    annual = funded.sum(axis=1) * 12.0 / (window.stop - window.start)
    # What the sweep could sell at that close, so an unlocked pension counts and a locked
    # brokerage account does not: the money spending is actually drawn from.
    closed = run.calc_months[max(i - 1, 0)]
    sellable = sellable_accounts(run.plan.accounts, closed, a.cash_sweep_order)
    spendable = run.recorded["cash"][:, i] + sum(
        (run.history[acc.id][:, i] for acc in sellable if acc.id is not None),
        start=np.zeros(run.n_runs),
    )
    has_balance = spendable > 0.0
    tax = _portfolio_tax(run, i, annual)
    known = tax is not None
    tax = np.zeros(run.n_runs) if tax is None else tax
    rate = np.divide(annual + tax, spendable, out=np.zeros(run.n_runs), where=has_balance)
    if run.initial_rate is None:
        run.initial_rate = np.zeros(run.n_runs)
        run.anchor_has_tax = np.zeros(run.n_runs, dtype=bool)
    establish_rate = (run.initial_rate == 0.0) & (rate > 0.0) & np.isfinite(rate)
    np.copyto(run.initial_rate, rate, where=establish_rate)
    if known:
        # The spell anchored before its first full year closed, with no bill to count;
        # that first bill joins the anchor, or its arrival alone would read as a jump in
        # spending and cut. A bill that rises later still counts.
        late = (run.initial_rate > 0.0) & ~run.anchor_has_tax & ~establish_rate
        run.initial_rate += np.divide(tax, spendable, out=np.zeros(run.n_runs), where=late)
        run.anchor_has_tax |= run.initial_rate > 0.0
    # Use the planned gap so a full cut cannot switch itself off while money is still needed.
    exhausted = ~has_balance & (planned_gap > 0.0)
    # Between the initial rate and the top of the band, a run keeps what it was doing.
    above_band = rate > run.initial_rate * (1.0 + a.guardrail_band)
    run.cutting = exhausted | above_band | (run.cutting & (rate > run.initial_rate))
    return np.where(run.cutting, 1.0 - a.guardrail_cut, 1.0)


def _portfolio_tax(run: _Run, i: int, annual: np.ndarray) -> np.ndarray | None:
    """The yearly tax the portfolio pays alongside `annual` spending, per run.

    Read from the last year closed by record index `i`, a whole calendar year at a
    time: the annual tax lands in one December, and a progressive withdrawal tax charges
    more each month as the year's payouts climb the brackets. The annual tax counts as
    billed, less what it charged on a rebalance's gain; a rebalance's withdrawal tax does
    not count either. The withdrawal tax counts as its share of what the sweep raised that year,
    applied to `annual`, so a year whose sales started late still says what each euro
    of spending costs in tax. Only a year wholly inside the drawdown spell counts;
    None until the first such year closes.
    """
    began = run.calc_months[(run.drawdown_from or i) - 1]
    first_full = began.year if began.month == 1 else began.year + 1
    closed = run.calc_months[i - 1]
    year = closed.year if closed.month == 12 else closed.year - 1
    if year < first_full:
        return None
    yi = run.year_index[year]
    sale_tax = run.tax_paid["withdrawal_tax"][:, yi] - run.rebalance_tax[:, yi]
    raised = run.sold[:, yi] - sale_tax
    per_euro = np.divide(sale_tax, raised, out=np.zeros(run.n_runs), where=raised > 0.0)
    annual_tax = run.tax_paid["investment_tax"][:, yi] - run.rebalance_annual_tax[:, yi]
    return annual_tax + annual * per_euro


def _grow(run: _Run, returns: ReturnsProvider, i: int) -> None:
    """Step 5: one month's return on every account.

    No short-circuit on return_assumption == 0.0: a stochastic provider can draw nonzero
    returns for an account whose mean is zero.
    """
    balances = run.balances
    for account in run.plan.accounts:
        if account.id is None:
            continue
        before = balances[account.id].copy()
        # TER is a nominal annual drag (the same convention as `fixed_returns`), so it
        # comes off the monthly gross return as `expense_ratio / 12`, whatever provider
        # produced it.
        balances[account.id] *= 1.0 + returns(account, i, run.n_runs) - account.expense_ratio / 12.0
        run.tax_year.accrue_return(account, before, balances[account.id])
        if _component_of(account) == "liquid_investments":
            # The euro gain this month, net of TER — the crossover chart's passive income.
            run.investment_income[:, i + 1] += balances[account.id] - before


def _pay_housing(run: _Run, when: date, i: int, inflation_factor: float) -> float:
    """Step 6: the mortgage payment, any extra repayment and the VvE; returns the VvE."""
    home, cash_id = run.home, run.cash_id
    if home.payment > 0.0:
        interest = home.mortgage * home.rate / 12
        shortfall = (home.mortgage > 0.0) & (home.payment < interest)
        if np.any(shortfall):
            r = int(np.argmax(shortfall))
            msg = (
                f"in {when} (run {r}) the monthly payment {home.payment} does not "
                f"cover the interest {interest[r]} accrued on a balance of "
                f"{home.mortgage[r]} at {home.rate:.4%}: the mortgage would "
                f"amortise negatively"
            )
            raise ValueError(msg)
        principal = np.minimum(home.payment - interest, home.mortgage)
        had_balance = home.mortgage > 0.0
        home.mortgage = np.maximum(home.mortgage - principal, 0.0)
        run.tax_year.interest += interest
        debit = np.where(had_balance, interest + principal, 0.0)
        # Aflossen: straight off the principal, capped at what is left so a large
        # repayment clears the mortgage rather than overshooting. `payment` is untouched,
        # so the term shortens — see ExtraRepayment.
        if home.extra_repayment > 0.0:
            paid_extra = np.where(had_balance, np.minimum(home.extra_repayment, home.mortgage), 0.0)
            home.mortgage = home.mortgage - paid_extra
            debit = debit + paid_extra
        run.balances[cash_id] -= debit
        # The mortgage is run-independent by construction, so run 0 speaks for all.
        run.flow_totals["housing"][i + 1] += float(debit[0])
    # VvE service costs while a property is owned — part of the net housing cost,
    # inflation-linked from the purchase month like any price-level figure.
    vve_now = (
        home.vve_base * (inflation_factor / home.vve_base_factor) if home.vve_base > 0.0 else 0.0
    )
    if vve_now:
        run.balances[cash_id] -= vve_now
        run.flow_totals["housing"][i + 1] += vve_now
    # Geometric for the same reason as monthly_inflation: house appreciation is a
    # year-on-year price change, not a nominal rate.
    home.value *= (1.0 + run.plan.assumptions.house_appreciation) ** (1 / 12)
    return vve_now


def _sweep_cash(run: _Run, when: date, inflation_factor: float, vve_now: float) -> None:
    """Step 8: move money between cash and investments so cash sits inside its buffer."""
    plan, regime = run.plan, run.regime
    sources = sellable_accounts(plan.accounts, when, plan.assumptions.cash_sweep_order)
    sweep_excluded = regime.sweep_excluded_treatments()
    # Wrappers the regime says are bad destinations (locked or penalised) are sellable but
    # never receive surplus cash. This is deliberately NOT the withdrawal-taxed set: under
    # a realization tax every ordinary brokerage account is taxed on the way out and is
    # still exactly where cash belongs. Set membership only — the engine still does not
    # know what any treatment string means.
    buy_targets = [a for a in sources if a.tax_treatment not in sweep_excluded]
    # The pension pots `Assumptions.pension_draw` orders: PENSION by kind, or any wrapper
    # the regime keeps surplus cash out of (a lijfrente held as EQUITY). Kind and set
    # membership only, as above (invariant 2).
    pots = [
        a for a in sources if a.kind is AccountKind.PENSION or a.tax_treatment in sweep_excluded
    ]
    rest = [a for a in sources if a not in pots]
    tiers = {"first": [pots, rest], "last": [rest, pots]}.get(plan.assumptions.pension_draw)
    # One pass when either group is empty: `apply_sweep` skips its buy pass on no sources.
    if tiers is None or not pots or not rest:
        tiers = [sources]
    sweep = partial(
        apply_sweep,
        run.balances,
        run.cash_id,
        # Once the mortgage is repaid the payment stops leaving cash, so it must stop
        # sizing the buffer too — `payment` is set at purchase and never cleared, and
        # step 6 zeroes only the debit, not the variable.
        target=_buffer_target(
            plan,
            when,
            inflation_factor,
            (run.home.payment if np.any(run.home.mortgage > 0.0) else 0.0) + vve_now,
            flows=run.flows,
        ),
        deadband=plan.assumptions.cash_buffer_deadband,
        # `pro_rata` is a SweepOrder member, not a magic value.
        pro_rata=plan.assumptions.cash_sweep_order == "pro_rata",
    )
    # Every tier but the last only sells: the floor is reached tier by tier, and the
    # surplus pass runs once, on the last call.
    moved: dict[int, np.ndarray] = {}
    for n, tier in enumerate(tiers, start=1):
        flows = sweep(tier, buy_targets=buy_targets if n == len(tiers) else [])
        for i, delta in flows.items():
            moved[i] = moved[i] + delta if i in moved else delta
    for delta in moved.values():
        run.sold[:, run.year_index[when.year]] += np.maximum(-delta, 0.0)
    _book_moves(run, when, moved)
