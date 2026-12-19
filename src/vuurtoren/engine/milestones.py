"""Milestones: resolved and checked before the first month, applied in step 4."""

from dataclasses import replace
from datetime import MAXYEAR, MINYEAR, date
from decimal import Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import numpy as np

from vuurtoren.domain import (
    AccountKind,
    BuyProperty,
    CashFlow,
    CashFlowKind,
    ChangeTaxResidence,
    ContributionChange,
    ExpenseChange,
    ExtraRepayment,
    IncomeChange,
    LumpSumIn,
    LumpSumOut,
    Milestone,
    Person,
    PlanInput,
    Rebalance,
    Retire,
    SellProperty,
    needs_owner,
    pension_label,
)
from vuurtoren.engine.calendar import _age_on, monthly_inflation_rate, pays_before
from vuurtoren.engine.state import _FlowState
from vuurtoren.engine.tax_year import _book_moves
from vuurtoren.mortgage import annuity_payment
from vuurtoren.sweep import sellable_accounts
from vuurtoren.tax.registry import UnknownTreatmentError, check_treatments, regime_for

if TYPE_CHECKING:
    from vuurtoren.engine.state import _Run
    from vuurtoren.tax.household import HouseholdTax


def _claim_gift(
    amount: Decimal,
    recipient: Person,
    when: date,
    *,
    regime: HouseholdTax,
    onetime_used: dict[int, int],
    annual_used: dict[tuple[int, int], Decimal],
) -> None:
    """Fail loudly on a gift its exemption does not cover.

    Gift tax on the excess is deliberately not modelled — only gifts inside the
    exemption are — and silently accepting a larger one would understate tax.
    The exemption is per recipient and calendar year, so it is tested against the sum of
    the year's gifts, not each gift alone.
    """
    key = (recipient.id, when.year)
    total = annual_used.get(key, Decimal(0)) + amount
    # The one-time exemption replaces the annual one for the whole year it is claimed in,
    # so it stays available to a second gift in that same year.
    onetime_gone = onetime_used.get(recipient.id, when.year) != when.year
    free = regime.gift_tax_free_amount(
        total,
        recipient_birth_date=recipient.birth_date,
        gift_date=when,
        onetime_used=onetime_gone,
    )
    if free < total:
        msg = (
            f"gifts of {total} to {recipient.name!r} in {when.year} exceed their tax-free "
            f"exemption of {free}; gift tax on the excess is not modelled — reduce the gift"
        )
        raise ValueError(msg)
    # The one-time exemption is consumed only by a total the annual one does not cover: a
    # gift inside the annual exemption needs no claim, and marking it used would refuse a
    # later gift the recipient is still entitled to.
    annual_only = regime.gift_tax_free_amount(
        total,
        recipient_birth_date=recipient.birth_date,
        gift_date=when,
        onetime_used=True,
    )
    if annual_only < total:
        onetime_used[recipient.id] = when.year
    annual_used[key] = total


def check_milestones(plan: PlanInput) -> None:
    """Run the projection's milestone checks on `plan` without projecting it.

    For a save: every check `_schedule_milestones` makes, moves walked in order included,
    except the projection window, which depends on the start a later request picks.

    Raises:
        ValueError: A milestone the projection would refuse.
        NotImplementedError: A milestone the engine does not model.
    """
    # The four fields the schedule reads; the rest of a `_Run` is the simulation's.
    run = SimpleNamespace(
        plan=replace(plan, start=date(MINYEAR, 1, 1)),
        calc_months=[date(MAXYEAR, 12, 1)],
        people_by_id={p.id: p for p in plan.people},
        accounts_by_id={a.id: a for a in plan.accounts if a.id is not None},
    )
    _schedule_milestones(cast("_Run", run))


def _fire_month(milestone: Milestone, people_by_id: dict[int, Person], window: str) -> date:
    """The month a milestone fires: its date's month, or when the person turns `age_years`.

    `window` names the projection window in an out-of-range error.
    """
    if milestone.on_date is not None:
        return milestone.on_date.replace(day=1)
    if milestone.age_person_id is not None and milestone.age_years is not None:
        person = people_by_id.get(milestone.age_person_id)
        if person is None:
            msg = (
                f"milestone {milestone.label!r} is timed on the age of unknown "
                f"person {milestone.age_person_id}"
            )
            raise ValueError(msg)
        year = person.birth_date.year + milestone.age_years
        if not MINYEAR <= year <= MAXYEAR:
            # date() would raise OverflowError past a C long, which is no plan error.
            msg = (
                f"milestone {milestone.label!r} fires at age {milestone.age_years}, "
                f"outside the projection window {window}"
            )
            raise ValueError(msg)
        return date(year, person.birth_date.month, 1)
    msg = f"milestone {milestone.label!r} has neither on_date nor age-based timing"
    raise ValueError(msg)


def _schedule_milestones(run: _Run) -> list[tuple[date, Milestone]]:
    """Resolve every milestone to the month it fires; fail on anything unmodellable.

    Fails loudly, up front, on anything the engine cannot model or that references
    something that does not exist: nothing silently no-ops. Age-based timing resolves to
    the month the person turns `age_years`. Also checks every flow's target account.

    The one exception is a rebalance before `plan.start`, which is skipped: today's
    balances already reflect it, and a stored glidepath would otherwise stop projecting
    once its first step's month had passed. Any other past milestone is refused, since
    nothing says today's balances include it.
    """
    plan, calc_months = run.plan, run.calc_months
    flows_by_id = {f.id: f for f in plan.cash_flows}
    milestone_fires: list[tuple[date, Milestone]] = []
    for milestone in plan.milestones:
        fire = _fire_month(milestone, run.people_by_id, f"{plan.start} to {calc_months[-1]}")
        if fire < plan.start.replace(day=1) and isinstance(milestone.params, Rebalance):
            continue
        if fire < plan.start.replace(day=1) or fire > calc_months[-1]:
            msg = (
                f"milestone {milestone.label!r} fires {fire}, outside the "
                f"projection window {plan.start} to {calc_months[-1]}"
            )
            raise ValueError(msg)
        milestone_fires.append((fire, milestone))
        _validate_milestone(milestone, run, flows_by_id)
    _check_moves(run, milestone_fires)
    # A sale fires before everything else in its month, so moving house works whichever
    # milestone was created first, and a rebalance after everything else, so it is taxed
    # under a same-month move and reaches a same-month lump sum. The rest keep list (id)
    # order. The sort is stable.
    milestone_fires.sort(
        key=lambda f: (
            0
            if isinstance(f[1].params, SellProperty)
            else 2
            if isinstance(f[1].params, Rebalance)
            else 1
        )
    )

    # Same hazard on the flow side: a CONTRIBUTION's destination is indexed directly.
    for flow in plan.cash_flows:
        if flow.target_account_id is not None and flow.target_account_id not in run.accounts_by_id:
            msg = f"cash flow {flow.label!r} targets unknown account {flow.target_account_id}"
            raise ValueError(msg)
    return milestone_fires


def _check_moves(run: _Run, milestone_fires: list[tuple[date, Milestone]]) -> None:
    """Fail up front on a residence change that leaves an account the new regime cannot tax.

    Walks the moves in firing order, applying each one's `retag`, so a return trip is
    checked against the treatments its first leg set. A retag onto a pension treatment
    needs an owner, as a save does (`needs_owner`): its payout is taxed on their income.
    """
    treatments = {a.id: a.tax_treatment for a in run.plan.accounts if a.id is not None}
    for _fire, milestone in sorted(milestone_fires, key=lambda f: f[0]):
        params = milestone.params
        if not isinstance(params, ChangeTaxResidence):
            continue
        unknown = sorted(set(params.retag) - set(treatments))
        if unknown:
            msg = f"milestone {milestone.label!r} retags unknown account(s) {unknown}"
            raise ValueError(msg)
        treatments |= params.retag
        ownerless = [
            pension_label(a.name, a.kind, treatments[a.id])
            for a in run.plan.accounts
            if a.id in params.retag
            and a.owner_person_id is None
            and needs_owner(a.kind, treatments[a.id])
        ]
        if ownerless:
            msg = (
                f"milestone {milestone.label!r} retags {', '.join(ownerless)}, which has "
                "no owner: a pension is taxed on its owner's income, so pick an owner in Accounts"
            )
            raise ValueError(msg)
        retagged = [
            run.accounts_by_id[i].model_copy(update={"tax_treatment": t})
            for i, t in treatments.items()
        ]
        try:
            check_treatments(retagged, params.country)
        except UnknownTreatmentError as e:
            # Worded for the move: the fix is a retag on this milestone, not in Accounts.
            stale = ", ".join(f"{a.name} ({a.tax_treatment})" for a in e.stale)
            msg = (
                f"milestone {milestone.label!r} moves to {params.country}, but these "
                f"accounts keep a tax treatment {params.country} does not know: "
                f"{stale}. Retag them on the milestone: {sorted(e.valid)}"
            )
            raise ValueError(msg) from None


_EXPECTED_FLOW_KIND: dict[type[IncomeChange | ExpenseChange | ContributionChange], CashFlowKind] = {
    IncomeChange: CashFlowKind.INCOME,
    ExpenseChange: CashFlowKind.EXPENSE,
    ContributionChange: CashFlowKind.CONTRIBUTION,
}


def _validate_milestone(milestone: Milestone, run: _Run, flows_by_id: dict[int, CashFlow]) -> None:
    params = milestone.params
    if isinstance(params, ChangeTaxResidence):
        try:
            regime_for(params.country)
        except KeyError:
            msg = (
                f"milestone {milestone.label!r} switches tax residence to "
                f"{params.country!r}, for which no tax regime exists"
            )
            raise ValueError(msg) from None
    elif isinstance(params, BuyProperty) and not params.own_occupancy:
        msg = (
            f"a non-own-occupancy purchase is not implemented: milestone "
            f"{milestone.label!r}. A non-primary residence is a Box 3 asset (not the "
            f"Box 1 eigenwoning the engine models); the engine folds every purchase "
            f"into home_value and only models a primary residence."
        )
        raise NotImplementedError(msg)
    elif isinstance(params, IncomeChange | ExpenseChange | ContributionChange):
        flow = flows_by_id.get(params.cash_flow_id)
        if flow is None:
            msg = f"milestone {milestone.label!r} changes unknown cash flow {params.cash_flow_id}"
            raise ValueError(msg)
        expected = _EXPECTED_FLOW_KIND[type(params)]
        if flow.kind is not expected:
            msg = (
                f"milestone {milestone.label!r} needs an {expected.name} flow, but "
                f"cash flow {params.cash_flow_id} is {flow.kind.name}"
            )
            raise ValueError(msg)
    elif isinstance(params, Retire) and params.person_id not in run.people_by_id:
        msg = f"milestone {milestone.label!r} retires unknown person {params.person_id}"
        raise ValueError(msg)
    if (
        isinstance(params, LumpSumIn)
        and params.target_account_id is not None
        and params.target_account_id not in run.accounts_by_id
    ):
        # `balances[target_id] += ...` would raise KeyError halfway through the run, which
        # reaches the API as a 500. Say what is wrong before anything moves.
        msg = f"milestone {milestone.label!r} targets unknown account {params.target_account_id}"
        raise ValueError(msg)


def _fire_milestone(run: _Run, milestone: Milestone, when: date, inflation_factor: float) -> None:
    """Step 4: apply one milestone firing this month."""
    params = milestone.params
    # Age and exemption tests use the notary date; `when` is only the month's first day.
    on = milestone.on_date or when
    if isinstance(params, ChangeTaxResidence):
        _change_residence(run, params)
    elif isinstance(params, BuyProperty):
        _buy_property(run, params, when, inflation_factor, on)
    elif isinstance(params, LumpSumIn):
        _receive_lump_sum(run, params, on)
    elif isinstance(params, LumpSumOut):
        run.balances[run.cash_id] -= float(params.amount)
    elif isinstance(params, IncomeChange | ExpenseChange | ContributionChange | Retire):
        _fire_on_flows(run.flows, run.plan.cash_flows, params, when, inflation_factor)
    elif isinstance(params, ExtraRepayment):
        # Runs from here until the mortgage is gone. Deliberately additive, so a second
        # milestone raises the amount rather than replacing it — two "aflossen more"
        # decisions compose the way a user would expect.
        run.home.extra_repayment += float(params.monthly_amount)
    elif isinstance(params, SellProperty):
        _sell_property(run, milestone, params, when)
    elif isinstance(params, Rebalance):
        _rebalance(run, milestone, params, when)


def _fire_on_flows(
    flows: _FlowState,
    cash_flows: list[CashFlow],
    params: IncomeChange | ExpenseChange | ContributionChange | Retire,
    when: date,
    inflation_factor: float,
) -> None:
    """The milestones that move cash flow amounts, applied to `flows`."""
    if isinstance(params, Retire):
        flows.stopped.update(
            f.id
            for f in cash_flows
            if f.kind is CashFlowKind.INCOME
            and f.owner_person_id == params.person_id
            # Income first paying this month or later (their own AOW) is not a job they
            # leave; this month's flows already ran, so the stop takes effect from the next.
            and pays_before(f, when)
        )
    else:
        # Takes effect from the next month: this month's flows already ran in steps 1-3.
        # The new amount is quoted in this month's euros.
        flows.change(params.cash_flow_id, params.new_amount_monthly, inflation_factor)


def flow_amounts_after(plan: PlanInput, month_index: int) -> dict[int, float]:
    """Each cash flow's monthly amount after `month_index`, as the engine pays it.

    Quoted in the euros of `month_index`, as a change milestone firing then would be.
    Replays the stored changes and Retires that fire up to and including that month
    through the engine's own `_FlowState`, so a raise, a cut or a stop counts. A
    milestone the engine would refuse is skipped here; the projection refuses it.
    """
    people = {p.id: p for p in plan.people}
    step = 1.0 + monthly_inflation_rate(plan.assumptions)
    start = plan.start.year * 12 + plan.start.month - 1
    fires: list[tuple[int, date, Milestone]] = []
    for m in plan.milestones:
        if not isinstance(m.params, IncomeChange | ExpenseChange | ContributionChange | Retire):
            continue
        try:
            fire = _fire_month(m, people, "")
        except ValueError:
            continue
        index = fire.year * 12 + fire.month - 1 - start
        if 0 <= index <= month_index:
            fires.append((index, fire, m))
    flows = _FlowState.initial(plan.cash_flows)
    # Month by month, and within a month in list order, as the engine fires them.
    for index, fire, m in sorted(fires, key=lambda x: x[0]):
        params = cast("IncomeChange | ExpenseChange | ContributionChange | Retire", m.params)
        _fire_on_flows(flows, plan.cash_flows, params, fire, step**index)
    return {f.id: flows.amount(f, step**month_index) for f in plan.cash_flows}


def _change_residence(run: _Run, params: ChangeTaxResidence) -> None:
    country = params.country
    # Treatments are scoped to the country, so the move carries its own retag;
    # `_check_moves` has already proved every account ends on a key the new regime knows.
    if params.retag:
        run.plan = replace(
            run.plan,
            accounts=[
                a.model_copy(update={"tax_treatment": params.retag[a.id]})
                if a.id in params.retag
                else a
                for a in run.plan.accounts
            ],
        )
        run.accounts_by_id = {a.id: a for a in run.plan.accounts if a.id is not None}
    # Only the residence half changes: assigning the bare regime would drop every
    # citizenship overlay, so a US person who emigrated would stop owing the United States
    # anything. The overlays and their carries (credit bank, PFIC pool) move with the
    # composite. Their treaty layer does not re-pick — see `USCitizenshipOverlay.residence`.
    # The residence carry (the Dutch loss pool) waits for a return; see `move_to`.
    run.regime = run.regime.move_to(regime_for(country))
    # The payout schedule switches at the new country's state-pension age, not the old
    # one's. A pension's unlock date stays as derived at the start (`_with_pension_unlocks`).
    run.derive_state_pension_dates()
    # The actual-return base is the new regime's own: re-open it on today's balances, as
    # at the projection start. Carried over, it holds whatever the old regime counted —
    # nothing, after a spell under a regime without one — and the first December back
    # would tax the whole portfolio as gain.
    run.tax_year.reopen_base(run.investment_base())


def _buy_property(
    run: _Run, params: BuyProperty, when: date, inflation_factor: float, on: date
) -> None:
    home, plan = run.home, run.plan
    if home.has_mortgage():
        msg = (
            "a second BuyProperty while a mortgage is still outstanding is "
            "not supported: the engine models a single mortgage"
        )
        raise NotImplementedError(msg)
    if params.buyer_person_id is None:
        buyer = plan.people[0]
    else:
        buyer = next((p for p in plan.people if p.id == params.buyer_person_id), None)
        if buyer is None:
            msg = (
                f"BuyProperty buyer_person_id {params.buyer_person_id} matches "
                f"no person in the household"
            )
            raise ValueError(msg)
    age = _age_on(buyer.birth_date, on)
    raw_duty, consumed = run.regime.purchase_costs(
        params.price,
        buyer_age=age,
        own_occupancy=params.own_occupancy,
        starter_exemption_used=home.starter_exemption_used,
        mortgage_amount=params.mortgage,
        year=when.year,
    )
    duty = float(raw_duty)
    home.starter_exemption_used = home.starter_exemption_used or consumed
    run.one_off_costs["transfer_tax"] += duty
    if params.gift_used != 0:
        # The gift funds the purchase, and the exemption is claimed by the buyer at the
        # milestone date.
        _claim_gift(
            params.gift_used,
            buyer,
            on,
            regime=run.regime,
            onetime_used=run.gift_onetime_used,
            annual_used=run.gift_annual_used,
        )
        run.balances[run.cash_id] += float(params.gift_used)
    deposit = float(params.price - params.mortgage)
    run.balances[run.cash_id] -= deposit + duty
    home.value = home.value + float(params.price)
    home.mortgage = home.mortgage + float(params.mortgage)
    home.rate = float(params.annual_rate)
    home.payment = float(annuity_payment(params.mortgage, params.annual_rate, params.term_months))
    home.vve_base = float(params.vve_monthly)
    home.vve_base_factor = inflation_factor
    home.bought_on = when
    # The forfait runs from the purchase month, like the interest: drop the months before
    # it from the year-end value that `year_state` reads.
    run.tax_year.unowned_home_value = (
        run.tax_year.unowned_home_value + float(params.price) * (when.month - 1) / 12
    )


def _receive_lump_sum(run: _Run, params: LumpSumIn, when: date) -> None:
    target_id = params.target_account_id or run.cash_id
    target = run.accounts_by_id.get(target_id)
    if params.is_gift_exemption:
        # The recipient is the target account's owner; a joint or cash-defaulted gift is
        # claimed by the first person, mirroring BuyProperty's buyer default.
        recipient = run.plan.people[0]
        if target is not None and target.owner_person_id is not None:
            recipient = run.people_by_id.get(target.owner_person_id) or recipient
        _claim_gift(
            params.amount,
            recipient,
            when,
            regime=run.regime,
            onetime_used=run.gift_onetime_used,
            annual_used=run.gift_annual_used,
        )
    run.deposit(target_id, float(params.amount))


def _sell_property(run: _Run, milestone: Milestone, params: SellProperty, when: date) -> None:
    home = run.home
    if not np.any(home.value > 0.0):
        msg = f"milestone {milestone.label!r} sells a property in {when}, but none is owned"
        raise ValueError(msg)
    # Equity comes back to cash net of the mortgage payoff and selling costs; from here the
    # capital is in the wealth-tax base again, which is the asymmetry rent-vs-buy turns on.
    run.balances[run.cash_id] += home.value - home.mortgage - float(params.costs)
    # The interest paid before the sale is still deductible this year, against a forfait
    # for the months the home was owned. Months Jan..`when`-1: the sale fires at the start
    # of `when`, before that month's payment.
    owned_from = home.bought_on.month if home.bought_on.year == when.year else 1
    run.tax_year.sold_home_value = (
        run.tax_year.sold_home_value + home.value * (when.month - owned_from) / 12
    )
    # The sale's own pro-rating above already starts at the purchase month.
    run.tax_year.unowned_home_value = np.zeros(run.n_runs)
    home.value = np.zeros(run.n_runs)
    home.mortgage = np.zeros(run.n_runs)
    home.payment = 0.0
    home.rate = 0.0
    home.extra_repayment = 0.0
    home.vve_base = 0.0


def _rebalance(run: _Run, milestone: Milestone, params: Rebalance, when: date) -> None:
    """Move money between the liquid equity and bond accounts to reach `equity_share`.

    The same accounts the sweep buys into, split by kind; each run reaches the share of its
    own total. Within a kind the accounts keep their relative weights, and a kind holding
    nothing is split evenly, as the sweep does. A withdrawal tax on the sales comes out of
    cash, as the sweep's does, and the next sweep refills it.
    """
    excluded = run.regime.sweep_excluded_treatments()
    liquid = [
        a
        for a in sellable_accounts(run.plan.accounts, when, "pro_rata")
        if a.tax_treatment not in excluded
    ]
    share = float(params.equity_share)
    sides = {AccountKind.EQUITY: share, AccountKind.BOND: 1.0 - share}
    ids = {kind: [a.id for a in liquid if a.kind is kind] for kind in sides}
    missing = [kind.value for kind, fraction in sides.items() if fraction > 0.0 and not ids[kind]]
    if missing:
        msg = (
            f"milestone {milestone.label!r} rebalances in {when}, but there is no liquid "
            f"{' or '.join(missing)} account outside a pension to rebalance into"
        )
        raise ValueError(msg)
    balances = run.balances
    total = sum((balances[i] for kind in sides for i in ids[kind]), start=np.zeros(run.n_runs))
    moved: dict[int, np.ndarray] = {}
    for kind, fraction in sides.items():
        held = sum((balances[i] for i in ids[kind]), start=np.zeros(run.n_runs))
        for i in ids[kind]:
            weight = np.divide(
                balances[i], held, out=np.full(run.n_runs, 1 / len(ids[kind])), where=held > 0
            )
            new = total * fraction * weight
            moved[i] = new - balances[i]
            balances[i] = new
    yi = run.year_index[when.year]
    charged = run.tax_paid["withdrawal_tax"][:, yi].copy()
    ty = run.tax_year
    gains = dict(ty.realized_gain_by_account)
    _book_moves(run, when, moved)
    run.rebalance_tax[:, yi] += run.tax_paid["withdrawal_tax"][:, yi] - charged
    for i, gain in ty.realized_gain_by_account.items():
        ty.rebalance_gain_by_account[i] = (
            ty.rebalance_gain_by_account.get(i, 0.0) + gain - gains.get(i, 0.0)
        )
