"""One projection's mutable state, threaded through every monthly step."""

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import numpy as np

from vuurtoren.domain import Account, AccountKind, CashFlow, Person, PlanInput
from vuurtoren.tax.overlay import PersonSlice, TreatmentMaps
from vuurtoren.tax.regime import YearState

if TYPE_CHECKING:
    from datetime import date
    from decimal import Decimal

    from vuurtoren.tax.household import HouseholdTax


def _accrue_to_maps(
    maps: TreatmentMaps,
    account: Account,
    *,
    balance: np.ndarray,
    income: np.ndarray,
    fund_gains: np.ndarray,
    growth: np.ndarray,
    realized_gain: np.ndarray,
    key: str | None,
) -> None:
    """Add one account's year to a `TreatmentMaps`, under `key`.

    `key` is the account's overlay treatment for a `CitizenshipOverlay`'s maps (which may
    never read an `nl.*` key) and its tax treatment for the residence regime's. `None` —
    no overlay classification — is carried as a key rather than dropped, so an
    unclassified account's income still reaches the overlay.

    A yield is recorded only when the account declares one — a treatment absent from a map
    means "no such income", which is not the same as zero.

    Mutates `maps`. `TreatmentMaps` is frozen, but its dicts are not, which is what makes
    accumulating in place possible; `dataclasses.replace` per account would allocate four
    dicts per account per year for nothing.
    """
    maps.balances[key] = maps.balances.get(key, np.zeros_like(balance)) + balance
    if account.distribution_yield:
        maps.income[key] = maps.income.get(key, np.zeros_like(income)) + income
    if account.fund_realized_gain_yield:
        maps.fund_realized_gains[key] = (
            maps.fund_realized_gains.get(key, np.zeros_like(fund_gains)) + fund_gains
        )
    maps.value_growth[key] = maps.value_growth.get(key, np.zeros_like(growth)) + growth
    if np.any(realized_gain != 0.0):
        maps.realized_gains[key] = (
            maps.realized_gains.get(key, np.zeros_like(realized_gain)) + realized_gain
        )


@dataclass
class _FlowState:
    """The current amount of every cash flow, re-based by change milestones.

    `base` is the amount as quoted at `base_factor`'s point in time: after an
    Income/Expense/ContributionChange, the new figure is in the euros of the change
    month, so an inflation-linked flow inflates from there rather than from the
    projection start. `stopped` holds flows ended by a Retire milestone.
    """

    base: dict[int, float]
    base_factor: dict[int, float]
    stopped: set[int] = field(default_factory=set)

    @classmethod
    def initial(cls, flows: list[CashFlow]) -> _FlowState:
        return cls(
            {f.id: float(f.amount_monthly) for f in flows},
            dict.fromkeys((f.id for f in flows), 1.0),
        )

    def amount(self, flow: CashFlow, inflation_factor: float) -> float:
        if flow.id in self.stopped:
            return 0.0
        amount = self.base[flow.id]
        if flow.inflation_linked:
            amount *= inflation_factor / self.base_factor[flow.id]
        return amount

    def change(self, flow_id: int, new_amount: Decimal, inflation_factor: float) -> None:
        self.base[flow_id] = float(new_amount)
        self.base_factor[flow_id] = inflation_factor


_MORTGAGE_REPAID = 1e-6
"""Below this a mortgage counts as repaid, not outstanding. Float amortisation need not
land exactly on zero, and a stray fraction of a cent must not read as a live mortgage."""

_COMPONENTS = ("liquid_investments", "cash", "home_equity", "pension", "debt")


def _component_of(account: Account) -> str:
    """Classify by economic kind only. The engine must never read tax_treatment."""
    match account.kind:
        case AccountKind.PENSION:
            return "pension"
        case AccountKind.REAL_ESTATE:
            return "home_equity"
        case AccountKind.DEBT:
            return "debt"
        case AccountKind.CASH:
            return "cash"
        case _:
            return "liquid_investments"


@dataclass
class _Home:
    """The one property the engine models, and its mortgage.

    Value and mortgage balance are `(n_runs,)` arrays like every balance; the payment,
    rate, extra repayment and VvE are run-independent, so they are scalars.
    """

    value: np.ndarray
    mortgage: np.ndarray
    bought_on: date
    payment: float = 0.0
    rate: float = 0.0
    extra_repayment: float = 0.0
    """Extra monthly principal, once an ExtraRepayment milestone has fired."""
    vve_base: float = 0.0
    vve_base_factor: float = 1.0
    starter_exemption_used: bool = False

    def has_mortgage(self) -> bool:
        return bool(np.any(self.mortgage > _MORTGAGE_REPAID))


_SaleKey = tuple[str, int | None]
"""(tax_treatment, owner_person_id): the pool a within-year loss offset works in."""

_ADULT_AGE = 18
"""The age, reached by the end of the year, from which a person counts as an adult."""


def adults(plan: PlanInput, year: int) -> list[int]:
    """The ids of the people who are adults by the end of `year`."""
    return [p.id for p in plan.people if year - p.birth_date.year >= _ADULT_AGE]


# The accruals `year_state` hands the residence regime from the year's last move, by the
# name `year_state` gives each. Realized gains come from the sale pools instead.
_YEAR_OF_ACCOUNT_KEY = {
    "income": "income",
    "fund_gains": "fund_gains",
    "growth": "growth",
}


@dataclass
class _TaxYear:
    """The running totals of the current tax year. `close` resets them each December.

    Everything here is `(n_runs,)` arrays, accrued month by month and read once, by the
    December step, as a `YearState`.
    """

    n_runs: int
    account_ids: list[int]
    year_start_investments: np.ndarray
    """The actual-return base: the actual-return-treated balances when this year (or the
    projection, or the current residence) opened."""
    net_inflow: np.ndarray = field(init=False)
    """Money moved into (or, negative, out of) the actual-return base this year. Neither
    direction is a gain, so `gain` subtracts it."""
    income: dict[int, np.ndarray] = field(init=False)
    """Ordinary income (dividends, coupons, bank interest) accrued per account."""
    fund_gains: dict[int, np.ndarray] = field(init=False)
    """Gains the fund itself realised by trading, per account."""
    growth: dict[int, np.ndarray] = field(init=False)
    """The year's growth from returns alone, per account."""
    accrued_before_move: dict[str, dict[int, np.ndarray]] = field(init=False)
    """`income`, `fund_gains`, `growth`, `realized_gain_by_account` and
    `rebalance_gain_by_account` as they stood at this year's last change of residence;
    empty without one. The residence regime is handed only what accrued after it (WWR
    bill art. 5.12: resident liability starts the year, lid 1, and ends it, lid 2); an
    overlay taxes its citizen all year and keeps the whole of it. See `since_move`."""
    earned_income: dict[int | None, np.ndarray] = field(init=False)
    """Earned income per person, for a citizenship overlay and for a payout taxed on top
    of it; None holds the income flows nobody owns. Household-level income is
    `flow_totals["income"]`; this is the same money attributed to whoever earns it."""
    interest: np.ndarray = field(init=False)
    """Mortgage interest paid this year."""
    sold_home_value: np.ndarray = field(init=False)
    unowned_home_value: np.ndarray = field(init=False)
    """A home sold this year, as the WOZ that pro-rates its forfait: value at sale times
    the months owned / 12. Below the forfait's upper threshold that is exactly the
    pro-rated forfait the regime would charge."""
    realized_gain_by_account: dict[int, np.ndarray] = field(init=False)
    """Per account rather than per sale pool: a citizenship overlay groups by its own
    classification, and only the account knows which that is. Charged annually, not per
    sale — see `TreatmentMaps.realized_gains`."""
    rebalance_gain_by_account: dict[int, np.ndarray] = field(init=False)
    """The part of `realized_gain_by_account` that rebalancing realized, so the guardrail
    can price the year's annual tax without it."""
    realized_gain: dict[_SaleKey, np.ndarray] = field(init=False)
    withdrawn: dict[_SaleKey, np.ndarray] = field(init=False)
    withdrawal_tax_charged: dict[_SaleKey, np.ndarray] = field(init=False)
    """Realized gains, gross withdrawals and the withdrawal tax already charged, all
    year-to-date and per sale pool. The tax is computed on the running totals and
    charged as the difference, so a later loss in the same year reduces it — a
    within-year loss offset.

    Keyed by treatment because pools must not mix: Austria is explicit that its 25% and
    27.5% buckets do not pool for loss relief, and a shared accumulator would also
    double-count, every treatment charging on the combined pool while subtracting only
    what it had charged itself. Keyed by owner because the offset is per taxpayer: one
    person's November loss must not reduce the tax on their partner's March gain.
    Austria's Verlustausgleich is explicitly per Steuerpflichtiger and is never pooled
    across spouses."""
    rebalance_pool_gain: dict[_SaleKey, np.ndarray] = field(init=False)
    rebalance_pool_withdrawn: dict[_SaleKey, np.ndarray] = field(init=False)
    """The part of `realized_gain` and `withdrawn` that rebalancing sold, per sale pool, so
    the year's sale tax can be priced without the rebalance (`_settle_refund`)."""
    rebalance_charge_at_move: dict[_SaleKey, np.ndarray] = field(init=False)
    """The rebalance's part of the charge on each pool a move left untaxed, priced by the
    old regime at the move (`_price_rebalance_at_move`): the new one cannot recharge it."""

    def __post_init__(self) -> None:
        self._reset()
        self.close_payouts()

    def _reset(self) -> None:
        n = self.n_runs
        self.net_inflow = np.zeros(n)
        self.income = {i: np.zeros(n) for i in self.account_ids}
        self.fund_gains = {i: np.zeros(n) for i in self.account_ids}
        self.growth = {i: np.zeros(n) for i in self.account_ids}
        self.accrued_before_move = {}
        self.interest = np.zeros(n)
        self.sold_home_value = np.zeros(n)
        self.unowned_home_value = np.zeros(n)
        self.realized_gain_by_account = {}
        self.rebalance_gain_by_account = {}

    def close(self, invested: np.ndarray) -> None:
        """Start the next tax year, its actual-return base opening on `invested`.

        The payout figures stay open: the December sweep runs after this and its sales
        belong to the year now closing. `close_payouts` resets them after it.
        """
        self._reset()
        self.year_start_investments = invested

    def close_payouts(self) -> None:
        """Start the next year's income and sale pools, once December's sweep has run."""
        self.earned_income = {}
        self.realized_gain = {}
        self.withdrawn = {}
        self.withdrawal_tax_charged = {}
        self.rebalance_pool_gain = {}
        self.rebalance_pool_withdrawn = {}
        self.rebalance_charge_at_move = {}

    def reopen_base(self, invested: np.ndarray) -> None:
        """Re-open the actual-return base mid-year, as on a change of residence."""
        self.year_start_investments = invested
        self.net_inflow = np.zeros(self.n_runs)
        # Shallow copies suffice: accruals rebind each array rather than add in place.
        self.accrued_before_move = {
            "income": dict(self.income),
            "fund_gains": dict(self.fund_gains),
            "growth": dict(self.growth),
        }

    def pool_gains(
        self, by_owner: dict[int | None, TreatmentMaps], *, without_rebalance: bool = False
    ) -> dict[int | None, TreatmentMaps]:
        """`by_owner` with each owner's realized gains read from this year's sale pools.

        The pools are what the year's withdrawal tax was charged on: keyed by the
        treatment at the sale, so a sale before a move stays under the old country's key,
        and closed only after December's post-close sweep, which sells into the closing
        year. A regime that gives back tax charged on sales (`annual_refund`) can
        therefore never give back more than was charged. A citizenship overlay keeps the
        per-account `realized_gain_by_account`.
        """
        gains: dict[int | None, dict[str | None, np.ndarray]] = {}
        for (treatment, owner), gain in self.realized_gain.items():
            if without_rebalance:
                gain = gain - self.rebalance_pool_gain.get((treatment, owner), 0.0)  # noqa: PLW2901
            if np.any(gain != 0.0):
                gains.setdefault(owner, {})[treatment] = gain
        return {
            owner: replace(maps, realized_gains=gains.get(owner, {}))
            for owner, maps in {**dict.fromkeys(gains, TreatmentMaps()), **by_owner}.items()
        }

    def since_move(self, name: str, account_id: int) -> np.ndarray:
        """One of the accruals in `accrued_before_move`, for the account, since the move."""
        zero = np.zeros(self.n_runs)
        accrued = getattr(self, name).get(account_id, zero)
        before = self.accrued_before_move.get(name)
        return accrued if before is None else accrued - before.get(account_id, zero)

    def add_inflow(self, amount: np.ndarray | float) -> None:
        self.net_inflow = self.net_inflow + amount

    def earn(self, person_id: int | None, amount: float) -> None:
        self.earned_income[person_id] = (
            self.earned_income.get(person_id, np.zeros(self.n_runs)) + amount
        )

    def income_of(self, person_id: int | None, plan: PlanInput, year: int) -> np.ndarray:
        """A person's income so far this year plus an equal share of the unowned income.

        Shared among the adults (`adults`), equally because the model records no ownership
        fractions: a child's empty tariff band is not a parent's to fill. Among everyone
        when no one is an adult. Zero for None: a joint account's payout has no one person
        whose income it lands on.
        """
        zero = np.zeros(self.n_runs)
        if person_id is None:
            return zero
        sharing = adults(plan, year) or [p.id for p in plan.people]
        share = self.earned_income.get(None, zero) / len(sharing) if person_id in sharing else 0.0
        return self.earned_income.get(person_id, zero) + share

    def accrue_return(self, account: Account, before: np.ndarray, after: np.ndarray) -> None:
        """Record one month's return on `account`, which grew from `before` to `after`.

        The income share is accrued on the pre-growth balance. It is a *decomposition* of
        the total return, not an addition: the balance still grows by `return_assumption`
        alone, and this only records how much of that growth a tax authority would call
        income. Growth is the change a unit price would show — deposits and withdrawals
        are applied elsewhere — rather than the change in the holder's stake.
        """
        if account.id is None:
            return
        if account.distribution_yield:
            self.income[account.id] = self.income[account.id] + (
                before * account.distribution_yield / 12.0
            )
        if account.fund_realized_gain_yield:
            self.fund_gains[account.id] = self.fund_gains[account.id] + (
                before * account.fund_realized_gain_yield / 12.0
            )
        self.growth[account.id] = self.growth[account.id] + (after - before)

    def record_sale(self, account_id: int, realized: np.ndarray) -> None:
        self.realized_gain_by_account[account_id] = (
            self.realized_gain_by_account.get(account_id, np.zeros(self.n_runs)) + realized
        )

    def add_sale(self, key: _SaleKey, withdrawn: np.ndarray, realized: np.ndarray) -> None:
        """Add one sale to its pool's year-to-date withdrawn sum and gain."""
        self.withdrawn[key] = self.withdrawn.get(key, np.zeros(self.n_runs)) + withdrawn
        self.realized_gain[key] = self.realized_gain.get(key, np.zeros(self.n_runs)) + realized

    def charge_withdrawal(self, key: _SaleKey, due: np.ndarray) -> np.ndarray:
        """The part of the pool's year-to-date `due` not yet charged; marks it charged."""
        already = self.withdrawal_tax_charged.get(key, np.zeros(self.n_runs))
        self.withdrawal_tax_charged[key] = due
        return due - already

    def year_state(
        self,
        plan: PlanInput,
        balances: dict[int, np.ndarray],
        home_value: np.ndarray,
        regime: HouseholdTax,
        year: int,
        *,
        without_rebalance: bool = False,
    ) -> tuple[YearState, np.ndarray]:
        """The year as the regime sees it, plus the actual-return-treated balance total.

        `without_rebalance` leaves out the gains rebalancing realized.

        The engine groups balances by owner and `tax_treatment` and sums them, but does
        not interpret the keys — it hands the mapping to the regime.
        """
        n_runs = self.n_runs
        # Per-person view for a citizenship overlay. Ownership only: the engine says who
        # holds what and stops there, because how much of a joint holding falls inside
        # another country's net is that country's rule (invariant 1 in CONTRIBUTING.md).
        # The same ownership split keyed by tax_treatment feeds the residence regime
        # (`YearState.by_owner`): non-partners are taxed per person.
        owned_maps: dict[int, TreatmentMaps] = {}
        joint_maps = TreatmentMaps()
        by_owner: dict[int | None, TreatmentMaps] = {p.id: TreatmentMaps() for p in plan.people}
        by_owner[None] = TreatmentMaps()
        for account in plan.accounts:
            if account.id is None:
                continue
            target = (
                joint_maps
                if account.owner_person_id is None
                else owned_maps.setdefault(account.owner_person_id, TreatmentMaps())
            )
            year_of_account = {
                "balance": balances[account.id],
                "income": self.income[account.id],
                "fund_gains": self.fund_gains[account.id],
                "growth": self.growth[account.id],
                "realized_gain": self.realized_gain_by_account.get(account.id, np.zeros(n_runs))
                - (
                    self.rebalance_gain_by_account.get(account.id, 0.0)
                    if without_rebalance
                    else 0.0
                ),
            }
            _accrue_to_maps(target, account, **year_of_account, key=account.overlay_treatment)
            since_move = {
                key: self.since_move(name, account.id)
                for name, key in _YEAR_OF_ACCOUNT_KEY.items()
                if name in self.accrued_before_move
            }
            since_move["realized_gain"] = np.zeros(n_runs)  # from the pools, below
            _accrue_to_maps(
                by_owner.setdefault(account.owner_person_id, TreatmentMaps()),
                account,
                **(year_of_account | since_move),
                key=account.tax_treatment,
            )
        by_person = {
            person.id: PersonSlice(
                person_id=person.id,
                owned=owned_maps.get(person.id, TreatmentMaps()),
                joint=joint_maps,
                earned_income=self.earned_income.get(person.id, np.zeros(n_runs)),
            )
            for person in plan.people
        }

        # One call for all runs: the seam works in (n_runs,) arrays (invariant 6).
        s = YearState(
            year=year,
            home_value=home_value + self.sold_home_value - self.unowned_home_value,
            mortgage_interest_paid=self.interest,
            fiscal_partners=plan.household.fiscal_partners,
            by_person=by_person,
            by_owner=self.pool_gains(by_owner, without_rebalance=without_rebalance),
            # Adults only: with none, no one's tariff can stand in for the flat rate.
            income_by_person={i: self.income_of(i, plan, year) for i in adults(plan, year)},
            # The first year runs from the start month; a later year closes whole.
            months=13 - plan.start.month if year == plan.start.year else 12,
        )
        invested = sum(
            (
                v
                for k, v in s.balances_by_treatment.items()
                if k in regime.actual_return_treatments()
            ),
            start=np.zeros(n_runs),
        )
        gain = invested - self.year_start_investments - self.net_inflow
        return replace(s, investment_gain=gain), invested


@dataclass
class _Run:
    """One projection's state, threaded through the monthly steps in `project`.

    Mutable on purpose: each step moves money between the balances it holds. Lives for one
    `project` call only, so nothing in it — the tax-config cache included — can leak
    between scenarios.
    """

    plan: PlanInput
    n_runs: int
    regime: HouseholdTax
    """Replaced at every year end by the composite `close_year` returns, which carries the
    overlays' state into the next year."""
    cash_id: int
    balances: dict[int, np.ndarray]
    basis: dict[int, np.ndarray]
    """Running cost basis per account, for regimes that tax a realized gain rather than
    the gross withdrawal. Seeded from the user's stated `cost_basis`; an account with none
    opens at its own value, i.e. no unrealised gain yet — the neutral assumption, and the
    only one available when nobody recorded what was paid.

    Buys raise it, sells reduce it pro rata, and growth deliberately does not touch it
    (that is the gain). Pro-rata reduction is the moving-average method: it is what
    Austria's gleitender Durchschnittspreis (§ 27a Abs 4 Z 3 EStG) requires, so the
    obvious implementation is also the legally correct one."""
    home: _Home
    tax_year: _TaxYear
    flows: _FlowState
    calc_months: list[date]
    """The month starts simulated. `when` in every step is one of these."""
    year_index: dict[int, int]
    recorded: dict[str, np.ndarray]
    history: dict[int, np.ndarray]
    investment_income: np.ndarray
    """Per-month euro gain on liquid investments — the "passive income" the crossover
    chart crosses against expenses. Captured at the growth step; net of TER."""
    flow_totals: dict[str, np.ndarray]
    tax_paid: dict[str, np.ndarray]
    one_off_costs: dict[str, np.ndarray]
    investment_drag: np.ndarray
    """The Box 3 drag on a pure investment portfolio, per tax year — the net-SWR
    headline's input. Filled each December; `_fire_metrics` reads the FI year's column."""
    accounts_by_id: dict[int, Account] = field(init=False)
    people_by_id: dict[int, Person] = field(init=False)
    state_pension_dates: dict[int, date] = field(init=False)
    """Per person, the statutory date from the residence regime's schedule, re-derived by
    a ChangeTaxResidence. Deliberately not `pension_age_override`: that moves a pension's
    unlock, not the age at which the tax schedule changes."""
    gift_onetime_used: dict[int, int] = field(default_factory=dict)
    """Per person, the year their one-time gift exemption was claimed in."""
    gift_annual_used: dict[tuple[int, int], Decimal] = field(default_factory=dict)
    """Gifts received per (person, year), summed against that year's exemption."""
    drawdown_from: int | None = None
    """The record index of the first month planned expenses plus housing exceed income."""
    initial_rate: np.ndarray | None = None
    """Each run's starting withdrawal rate. Zero until the run has a finite positive rate."""
    covered_months: int = 0
    """Consecutive months in drawdown that income covered spending; twelve end the spell."""
    sold: np.ndarray = field(init=False)
    """Per run and tax year, the gross the cash sweep sold, before any withdrawal tax."""
    rebalance_tax: np.ndarray = field(init=False)
    """Per run and tax year, the withdrawal tax rebalancing charged. Not spending, so the
    guardrail leaves it out, as `sold` leaves out what a rebalance sold.

    The tax comes out of cash, and the next sweep sale refills it. That refill stays in
    `sold`, with its own withdrawal tax in the sale tax, so the guardrail's price per
    euro is the year's average over every sweep sale. Taking out only the refill's gross
    would leave its tax in and overstate the price, and how much of a sale is refill
    depends on the cash buffer, which the engine does not attribute."""
    closing_states: tuple[YearState, YearState | None] | None = None
    """The year just closed, and the same year without its rebalance (None without one),
    kept from the close until `_settle_refund` books the year's refund."""
    rebalance_annual_tax: np.ndarray = field(init=False)
    """Per run and tax year, the part of the annual tax owed on gains rebalancing
    realized (a US person's tax on the sale, say). Left out of the guardrail for the
    same reason. Only the rebalance year's: a rebalance gain can use up the US § 904
    credit carryforward, and the higher US tax that leaves in later years is not
    attributed to the rebalance."""
    anchor_has_tax: np.ndarray = field(init=False)
    """Per run, whether the spell's initial rate includes a closed year's tax bill."""
    cutting: np.ndarray = field(init=False)
    """Per run, whether the guardrail is cutting spending this month."""
    spending_cut: np.ndarray = field(init=False)
    """See `Projection.spending_cut`."""

    def __post_init__(self) -> None:
        self.spending_cut = np.zeros_like(self.investment_income)
        self.cutting = np.zeros(self.n_runs, dtype=bool)
        self.sold = np.zeros_like(self.investment_drag)
        self.rebalance_tax = np.zeros_like(self.investment_drag)
        self.rebalance_annual_tax = np.zeros_like(self.investment_drag)
        self.accounts_by_id = {a.id: a for a in self.plan.accounts if a.id is not None}
        self.people_by_id = {p.id: p for p in self.plan.people}
        self.derive_state_pension_dates()

    def derive_state_pension_dates(self) -> None:
        """Read each person's state-pension date off the current residence regime."""
        growth = self.plan.assumptions.state_pension_growth_months_per_decade
        self.state_pension_dates = {
            p.id: self.regime.state_pension_date(p.birth_date, sex=p.sex, growth=growth)
            for p in self.plan.people
        }

    def deposit(self, account_id: int, amount: np.ndarray | float) -> None:
        """Move new money into an account: balance, cost basis and the year's inflow together.

        The inflow is recorded only when the regime counts an actual return on the account.
        New money is not a gain, so it raises the basis in full; and an inflow left out of
        the year's net flows would read as return and be taxed as one.
        """
        self.balances[account_id] += amount
        self.basis[account_id] = self.basis[account_id] + amount
        account = self.accounts_by_id.get(account_id)
        if account is not None and account.tax_treatment in self.regime.actual_return_treatments():
            self.tax_year.add_inflow(amount)

    def investment_base(self) -> np.ndarray:
        """Today's total over the accounts the regime counts an actual return on."""
        return sum(
            (
                self.balances[a.id]
                for a in self.plan.accounts
                if a.id is not None and a.tax_treatment in self.regime.actual_return_treatments()
            ),
            start=np.zeros(self.n_runs),
        )

    def record(self, k: int) -> None:
        """Write the current position into record index `k`."""
        for account in self.plan.accounts:
            if account.id is None:
                continue
            self.recorded[_component_of(account)][:, k] += self.balances[account.id]
            self.history[account.id][:, k] = self.balances[account.id]
        self.recorded["home_equity"][:, k] += self.home.value
        self.recorded["debt"][:, k] -= self.home.mortgage
