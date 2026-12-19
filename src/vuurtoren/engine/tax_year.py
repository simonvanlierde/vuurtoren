"""The tax steps: the December close, cost-basis moves and the withdrawal tax."""

from dataclasses import replace
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from datetime import date

    from vuurtoren.engine.state import _Run, _SaleKey
    from vuurtoren.tax.regime import StepUpKey, YearState


def _apply_basis_move(
    basis: dict[int, np.ndarray],
    balances: dict[int, np.ndarray],
    account_id: int,
    delta: np.ndarray,
    *,
    capital_first: bool = False,
) -> np.ndarray:
    """Fold one sweep move into an account's cost basis; return the gain it realized.

    `delta` is signed as the sweep applied it, and `balances` already includes it, so the
    pre-move balance is `balance - delta`. A buy adds its full amount to the basis and
    realizes nothing. A sale of `w` from a position worth `v` consumes `basis * w / v` —
    the moving-average method — and realizes `w` minus that. With `capital_first` it
    consumes `min(basis, w)` instead (`TaxRegime.capital_first_treatments`).

    Returns an `(n_runs,)` array, zero in runs that bought or did nothing. A position at
    or below zero has no basis left to apportion, so its sale is treated as pure gain
    rather than dividing by zero.
    """
    if not np.any(delta < 0.0):
        # A pure buy: the general case below reduces to exactly this.
        basis[account_id] = basis[account_id] + delta
        return np.zeros_like(delta)
    before = balances[account_id] - delta
    bought = np.maximum(delta, 0.0)
    sold = np.maximum(-delta, 0.0)

    sellable = before > 0.0
    fraction = np.where(sellable, sold / np.where(sellable, before, 1.0), 0.0)
    # Selling the whole position must consume the whole basis, never more.
    consumed = np.minimum(
        sold if capital_first else basis[account_id] * fraction, basis[account_id]
    )
    consumed = np.where(sold > 0.0, consumed, 0.0)

    basis[account_id] = basis[account_id] + bought - consumed
    return np.where(sold > 0.0, sold - consumed, 0.0)


def _close_tax_year(run: _Run, when: date) -> None:
    """Step 7: charge the year's annual taxes, step up cost bases, open the next year.

    Deliberate convention: Box 3 for year Y is assessed here on the 31-Dec-Y balances the
    engine has just finished computing, not the statutory peildatum of 1-Jan-Y. The tax is
    charged in the month it accrues rather than the following spring, when it is actually
    assessed.
    """
    regime = run.regime
    s, invested = run.tax_year.year_state(run.plan, run.balances, run.home.value, regime, when.year)
    yi = run.year_index[when.year]
    run.tax_paid["investment_tax"][:, yi], run.regime = regime.close_year(s)
    without = None
    if run.tax_year.rebalance_gain_by_account:
        # A what-if on the same carry, so `annual_investment_tax` on the pre-close regime.
        without, _ = run.tax_year.year_state(
            run.plan, run.balances, run.home.value, regime, when.year, without_rebalance=True
        )
        due = run.tax_paid["investment_tax"][:, yi]
        run.rebalance_annual_tax[:, yi] = due - regime.annual_investment_tax(without)
    # The refund waits for the year's last sale: `_settle_refund`.
    run.closing_states = (s, without)
    run.tax_paid["housing_adjustment"][:, yi] = regime.annual_housing_adjustment(s)
    # The drag is a what-if on this year's state, so it needs the carry `close_year` read
    # (the regime before it advanced), or a loss year's offset goes missing.
    run.investment_drag[:, yi] = _investment_drag(
        run, replace(s, residence_carry=regime.residence_carry), invested
    )

    run.balances[run.cash_id] -= run.tax_paid["investment_tax"][:, yi]
    run.balances[run.cash_id] += run.tax_paid["housing_adjustment"][:, yi]
    _step_up_basis(run, regime.annual_basis_step_up(s))
    run.tax_year.close(invested)


def _investment_drag(run: _Run, s: YearState, invested: np.ndarray) -> np.ndarray:
    """The Box 3 drag on a *pure* investment portfolio this year, as a rate.

    Bank and debt are zeroed so the allowance and debt-netting don't distort the per-euro
    rate. Uses only the regime protocol, so the engine stays free of Dutch tax law
    (invariant 1 in CONTRIBUTING.md). `_fire_metrics` reads the FI year's rate, not year
    0's: the drag on the retirement-sized pot is the honest "4% after Box 3", where a
    still-accumulating pot below the allowance reads ~0.
    """
    actual = run.regime.actual_return_treatments()
    # The residence half only: the metric is a residence one, "the 4 % after Box 3". Bank
    # growth goes with the bank balances, or a regime that counts interest in the actual
    # return would credit the portfolio with it.
    inv_only = {
        owner: replace(
            maps,
            balances={k: v for k, v in maps.balances.items() if k in actual},
            value_growth={k: v for k, v in maps.value_growth.items() if k in actual},
        )
        for owner, maps in s.by_owner.items()
    }
    tax_inv = run.regime.residence.annual_investment_tax(
        replace(s, by_owner=inv_only), run.regime.cfg(s.year)
    )
    return np.where(invested > 0.0, tax_inv / np.where(invested > 0.0, invested, 1.0), 0.0)


def _step_up_basis(run: _Run, step_up: dict[StepUpKey, np.ndarray]) -> None:
    """Raise cost bases by income the regime taxed while the holding was still held.

    So selling later does not tax the same euro twice. The regime returns one figure per
    treatment and owner and does not know about accounts, so each figure is spread across
    that owner's accounts of that treatment in proportion to the income each earned. By
    owner because each owner is charged on their own base. Keyed by treatment
    because a regime may charge one treatment on an estimate rather than on reported
    income (a fund that reports nothing): split across every account by reported income,
    that estimate landed on a neighbour that did report, and the fund it was charged on
    was taxed again at sale. Equality on the key only — the engine still does not know
    what any treatment string means (invariant 1 in CONTRIBUTING.md).

    Every account of the treatment takes part, yields or not. Where none of them reported
    income in a run, the year's positive growth carries the split instead, and in a year
    with neither (a down year, where a floor-based charge still falls due) the year-end
    balances do.
    """
    ty = run.tax_year
    for (treatment, owner), raised in step_up.items():
        if not np.any(raised != 0.0):
            continue
        ids = [
            a.id
            for a in run.plan.accounts
            if a.id is not None and a.tax_treatment == treatment and a.owner_person_id == owner
        ]
        # The residence regime's year: the step-up is what it charged, on accruals since a move.
        deemed = {i: ty.since_move("income", i) + ty.since_move("fund_gains", i) for i in ids}
        grown = {i: np.maximum(ty.since_move("growth", i), 0.0) for i in ids}
        total_deemed = sum(deemed.values(), start=np.zeros(run.n_runs))
        total_grown = sum(grown.values(), start=np.zeros(run.n_runs))
        by_income = total_deemed > 0.0
        by_growth = ~by_income & (total_grown > 0.0)
        held = {i: np.maximum(run.balances[i], 0.0) for i in ids}
        total_held = sum(held.values(), start=np.zeros(run.n_runs))
        by_balance = ~by_income & ~by_growth & (total_held > 0.0)
        for account_id in ids:
            share = np.where(
                by_income,
                deemed[account_id] / np.where(by_income, total_deemed, 1.0),
                np.where(
                    by_growth,
                    grown[account_id] / np.where(by_growth, total_grown, 1.0),
                    np.where(
                        by_balance,
                        held[account_id] / np.where(by_balance, total_held, 1.0),
                        0.0,
                    ),
                ),
            )
            run.basis[account_id] = run.basis[account_id] + raised * share


def _book_moves(run: _Run, when: date, moved: dict[int, np.ndarray]) -> None:
    """Book money already moved into (positive) or out of each account this month.

    Neither direction is a gain, so both are flows. Miss this and every move manufactures
    a phantom capital gain or loss, which under the tegenbewijs and the 2028 WWR regime
    feeds straight into the wealth tax. A sale realizes its gain over the cost basis, and
    the regime's withdrawal tax falls due on it.
    """
    regime = run.regime
    realized_gains: dict[int, np.ndarray] = {}
    for account_id, delta in moved.items():
        if not np.any(delta):
            # Nothing moved: every update below would add zero.
            continue
        if run.accounts_by_id[account_id].tax_treatment in regime.actual_return_treatments():
            run.tax_year.add_inflow(delta)
        realized_gains[account_id] = _apply_basis_move(
            run.basis,
            run.balances,
            account_id,
            delta,
            capital_first=run.accounts_by_id[account_id].tax_treatment
            in regime.capital_first_treatments(),
        )
        run.tax_year.record_sale(account_id, realized_gains[account_id])
    if regime.withdrawal_taxed_treatments():
        _charge_withdrawal_tax(run, when, moved, realized_gains)


def _charge_withdrawal_tax(
    run: _Run, when: date, moved: dict[int, np.ndarray], realized_gains: dict[int, np.ndarray]
) -> None:
    """Tax on what the sweep or a rebalance sold this month.

    Charged on the gross sum taken out, so cash nets less than the sale raised and the
    buffer is left short by the tax; the next month's sweep closes the gap. Deliberately
    not grossed up: inverting the charge to sell exactly enough would need the regime to
    be invertible, and the buffer is best-effort anyway.

    Charged on the year's running totals, then netted against what has already been
    charged this year. For a flat rate the result is identical to charging each sale on
    its own; where a regime's charge is not linear in the gain it is not, and that is the
    point — a loss in November reduces the tax on a gain realized in March, which is
    exactly the within-year Verlustausgleich an Austrian depot bank performs. A
    progressive income tax on a payout works the same way: each month pays the rise in
    the tax on the year so far, stacked on the owner's income so far, and
    `_true_up_withdrawal_tax` settles the year against its full income.
    """
    taxed_on_withdrawal = run.regime.withdrawal_taxed_treatments()
    for account_id, delta in moved.items():
        account = run.accounts_by_id[account_id]
        treatment = account.tax_treatment
        if treatment not in taxed_on_withdrawal or not np.any(delta < 0.0):
            continue
        key = (treatment, account.owner_person_id)
        run.tax_year.add_sale(
            key,
            np.maximum(-delta, 0.0),
            realized_gains.get(account_id, np.zeros(run.n_runs)),
        )
        _charge_pool(run, key, when.year)


def _true_up_withdrawal_tax(run: _Run, year: int) -> None:
    """Recharge each of the year's sale pools on the year's final figures.

    Income that arrives after the year's last sale (a December bonus) still lands under
    the payouts, so the year's charges sum to the tax on the whole year. For a charge
    that does not read the owner's income this changes nothing. Pools from before a
    move are left alone: the new regime does not tax their treatment.
    """
    taxed_on_withdrawal = run.regime.withdrawal_taxed_treatments()
    for key in list(run.tax_year.withdrawn):
        if key[0] in taxed_on_withdrawal:
            _charge_pool(run, key, year)


def _pool_due(
    run: _Run, key: _SaleKey, year: int, *, without_rebalance: bool = False
) -> np.ndarray:
    """The pool's year-to-date withdrawal tax, optionally as if nothing was rebalanced."""
    treatment, owner = key
    ty = run.tax_year
    withdrawn, gain = ty.withdrawn[key], ty.realized_gain[key]
    if without_rebalance:
        withdrawn = withdrawn - ty.rebalance_pool_withdrawn.get(key, 0.0)
        gain = gain - ty.rebalance_pool_gain.get(key, 0.0)
    return run.regime.withdrawal_tax(
        withdrawn,
        treatment=treatment,
        realized_gain=gain,
        owner_person_id=owner,
        owner_income=ty.income_of(owner, run.plan, year),
        owner_state_pension_date=None if owner is None else run.state_pension_dates.get(owner),
        year=year,
    )


def _settle_refund(run: _Run, year: int) -> None:
    """Book what the regime gives back for the year, and the rebalance's share of the tax.

    Runs after the true-up, once the year's last sale (December's post-close sweep) is in
    the pools, and asks the regime once (`TaxRegime.annual_refund`): the annual part
    comes off the year's investment tax and the sale part off its withdrawal tax. One
    comparison on the final pools, so the two parts can never add to more or less than
    the election saves, and neither can give back more than its charge took.

    The rebalance's share is the year's net tax less what it would have been without
    the rebalance, on that same basis: every taxed pool recharged without the
    rebalance's gains and withdrawals, and the refund asked again on those pools. Split
    by the order of sales instead, a rebalance loss before a sweep gain took the tax and
    left the sweep a negative one. A pool a move left untaxed takes the rebalance's part
    as the old regime priced it at the move.
    """
    if run.closing_states is None:
        return
    s, without = run.closing_states
    run.closing_states = None
    ty = run.tax_year
    yi = run.year_index[year]
    on_holdings, on_sales = run.regime.annual_refund(replace(s, by_owner=ty.pool_gains(s.by_owner)))
    run.tax_paid["investment_tax"][:, yi] -= on_holdings
    run.tax_paid["withdrawal_tax"][:, yi] -= on_sales
    run.balances[run.cash_id] += on_holdings + on_sales
    if without is None:
        return
    taxed = run.regime.withdrawal_taxed_treatments()
    charged = sum(ty.withdrawal_tax_charged.values(), start=np.zeros(run.n_runs))
    charged_without = sum(
        (
            _pool_due(run, key, year, without_rebalance=True)
            if key[0] in taxed
            else paid - ty.rebalance_charge_at_move.get(key, 0.0)
            for key, paid in ty.withdrawal_tax_charged.items()
        ),
        start=np.zeros(run.n_runs),
    )
    holdings_without, sales_without = run.regime.annual_refund(
        replace(without, by_owner=ty.pool_gains(without.by_owner, without_rebalance=True))
    )
    run.rebalance_tax[:, yi] = (charged - on_sales) - (charged_without - sales_without)
    run.rebalance_annual_tax[:, yi] -= on_holdings - holdings_without


def _price_rebalance_at_move(run: _Run, year: int, new_taxed: frozenset[str]) -> None:
    """Keep the rebalance's part of each pool the new regime will not tax.

    Called before the move, while the old regime can still price the pool without the
    rebalance; at December the new regime cannot, and the whole charge would read as
    the sweep's.
    """
    ty = run.tax_year
    for key, paid in ty.withdrawal_tax_charged.items():
        if key in ty.rebalance_pool_gain and key[0] not in new_taxed:
            ty.rebalance_charge_at_move[key] = paid - _pool_due(
                run, key, year, without_rebalance=True
            )


def _charge_pool(run: _Run, key: _SaleKey, year: int) -> None:
    """Charge what the pool's year-to-date tax adds to what it has already been charged."""
    due = _pool_due(run, key, year)
    charge = run.tax_year.charge_withdrawal(key, due)
    run.balances[run.cash_id] -= charge
    run.tax_paid["withdrawal_tax"][:, run.year_index[year]] += charge
