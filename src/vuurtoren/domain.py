"""The value objects the engine consumes. No SQLAlchemy, no session, no I/O.

Everything here is frozen: a projection must not be able to mutate its own inputs.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# Bounds on what a client or an import file may store. Past them a value is not a plan but
# an overflow: Money binds as integer cents (SQLite INTEGER is 64-bit), and a rate of 1e308
# makes every projection a 500. NaN and inf are refused here, not left to the database.
Amount = Annotated[Decimal, Field(ge=Decimal(-(10**13)), le=Decimal(10**13), allow_inf_nan=False)]
"""A euro amount or unit count, in either sign (debts are negative)."""
AnnualRate = Annotated[float, Field(ge=-1.0, le=1.0, allow_inf_nan=False)]
"""A yearly return, volatility, fee or yield as a fraction: 1.0 is 100 %."""
Id = Annotated[int, Field(ge=-(2**53 - 1), le=2**53 - 1)]
"""A row id. Past 2**53 the browser's JSON.parse rounds it, and an imported id near SQLite's
2**63 - 1 makes SQLite hand out random rowids. The engine's unsaved rows use 0 and below."""
MAX_QUOTE_SYMBOL = 32
"""Characters in `Account.isin`: an ISIN is 12, a ticker fewer, and it goes into the quote URL."""
PensionAge = Annotated[str, Field(pattern=r"^\d+y(\d+m)?$", max_length=12)]
"""'67y' or '67y3m', the form `Person.pension_age_override` is read in."""


class AccountKind(StrEnum):
    """Economic nature. Country-neutral. The ENGINE reads this.

    DEBT-kind account balances are stored NEGATIVE (the amount owed, signed): a
    EUR50,000 loan is ``manual_value = Decimal("-50000")``. Net worth sums the
    components, so debt must carry its own sign.
    """

    CASH = "cash"
    EQUITY = "equity"
    BOND = "bond"
    REAL_ESTATE = "real_estate"
    PENSION = "pension"
    DEBT = "debt"


def check_balance_sign(name: str, kind: AccountKind, manual_value: Decimal | None) -> None:
    """Refuse a balance with the wrong sign: DEBT is stored negative, every other kind not.

    The one rule the API's account create/update, the import and the seed all apply. A
    positive debt fails the Dutch Box 3 base and adds to net worth everywhere else; a
    negative asset is silently clamped out of the Box 3 base.
    """
    if manual_value is None:
        return
    if kind is AccountKind.DEBT and manual_value > 0:
        msg = (
            f"DEBT account {name!r} has a positive manual_value ({manual_value}): debts are "
            "stored negative, the amount owed with its sign"
        )
        raise ValueError(msg)
    if kind is not AccountKind.DEBT and manual_value < 0:
        msg = (
            f"account {name!r} has a negative manual_value ({manual_value}): only DEBT "
            "accounts are stored negative"
        )
        raise ValueError(msg)


# NOTE: mirrors the payout charges in `NLTaxRegime.withdrawal_tax` and
# `ATTaxRegime.withdrawal_tax`, which read the owner's income. The domain has no regime to
# ask; a test keeps this set inside the regimes' `withdrawal_taxed_treatments`.
OWNER_TAXED_TREATMENTS = frozenset(
    {"nl.box1_pension", "at.pension", "at.pension_own", "at.annuity"}
)


def pension_label(name: str, kind: AccountKind, treatment: str) -> str:
    """How an owner-needing account is named in an error: by its kind, or its treatment."""
    if kind is AccountKind.PENSION:
        return f"PENSION account {name!r}"
    return f"account {name!r} on {treatment}"


def needs_owner(kind: AccountKind, treatment: str) -> bool:
    """True for an account whose unlock or payout tax is its owner's: see `check_pension_owner`."""
    return kind is AccountKind.PENSION or treatment in OWNER_TAXED_TREATMENTS


def check_pension_owner(name: str, kind: AccountKind, treatment: str, owner: object) -> None:
    """Refuse a pension with no owner: the rule save, import and the seed apply.

    Pension and lijfrente rights are personal. The unlock date derives from the owner's
    state-pension age, and a payout is taxed on the owner's income and age; with no owner
    neither exists. A pension is a PENSION account or one on a treatment in
    `OWNER_TAXED_TREATMENTS`, whatever its kind.
    """
    if needs_owner(kind, treatment) and owner is None:
        msg = (
            f"{pension_label(name, kind, treatment)} needs an owner: pension rights belong "
            "to one person, whose age and income set its unlock date and its tax; pick an owner"
        )
        raise ValueError(msg)


class PriceSource(StrEnum):
    """Where an account's unit price comes from."""

    STOOQ = "stooq"
    MANUAL = "manual"


# The currencies an account may be *quoted* in. Reporting is always EUR; this is only
# what a price fetch has to convert from, so every member needs an ECB daily reference
# rate. Widen it when a holding needs one.
# NOTE: a plain Literal, not an ISO-4217 type — validating all ~300 codes would
# accept currencies the price layer cannot convert.
Currency = Literal["EUR", "USD"]


class CashFlowKind(StrEnum):
    """What a recurring monthly flow does: earn, spend, or invest."""

    INCOME = "income"
    EXPENSE = "expense"
    CONTRIBUTION = "contribution"


class _Frozen(BaseModel):
    # A field with a default is always present in a response, so the response schema
    # marks it required and the generated frontend types do not make it optional.
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)


# --- milestone params ---


class BuyProperty(_Frozen):
    """Milestone params: buy a home, funded by an annuity mortgage."""

    type: Literal["buy_property"] = "buy_property"
    price: Decimal
    mortgage: Decimal
    annual_rate: Decimal
    term_months: int = 360
    vve_monthly: Decimal = Decimal(0)
    buyer_person_id: Id | None = None
    gift_used: Decimal = Decimal(0)
    own_occupancy: bool = True


class ExtraRepayment(_Frozen):
    """Milestone params: pay `monthly_amount` extra into the mortgage, every month.

    The aflossen half of aflossen-vs-beleggen. It runs from the milestone
    date until the mortgage is gone; the annuity payment is *not* recalculated, so the
    term shortens rather than the monthly payment dropping — "looptijd verkorten", not
    "maandlast verlagen". The other choice is not modelled: re-amortising would lower the
    payment and save less interest, so this models the variant that favours repaying.
    """

    type: Literal["extra_repayment"] = "extra_repayment"
    monthly_amount: Decimal


class SellProperty(_Frozen):
    """Milestone params: sell the home, netting `costs` off the proceeds."""

    type: Literal["sell_property"] = "sell_property"
    costs: Decimal = Decimal(0)


class IncomeChange(_Frozen):
    """Milestone params: reset an income cash flow's monthly amount."""

    type: Literal["income_change"] = "income_change"
    cash_flow_id: Id
    new_amount_monthly: Decimal


class ExpenseChange(_Frozen):
    """Milestone params: reset an expense cash flow's monthly amount."""

    type: Literal["expense_change"] = "expense_change"
    cash_flow_id: Id
    new_amount_monthly: Decimal


class LumpSumIn(_Frozen):
    """Milestone params: a one-off inflow — inheritance, bonus, or a parental gift."""

    type: Literal["lump_sum_in"] = "lump_sum_in"
    amount: Decimal
    target_account_id: Id | None = None
    is_gift_exemption: bool = False


class LumpSumOut(_Frozen):
    """Milestone params: a one-off outflow."""

    type: Literal["lump_sum_out"] = "lump_sum_out"
    amount: Decimal


class Retire(_Frozen):
    """Milestone params: a person stops working.

    From the month after it fires, the person's own INCOME flows that first paid before its
    month stop for good; joint flows keep flowing, and so do owned flows whose first
    payment falls in or after it (their own AOW; a mid-month start first pays the next
    month). A flow carries no job-or-pension flag, so retiring after an owned pension has
    started stops that pension too.
    """

    type: Literal["retire"] = "retire"
    person_id: Id


class ContributionChange(_Frozen):
    """Milestone params: reset a recurring contribution's monthly amount."""

    type: Literal["contribution_change"] = "contribution_change"
    cash_flow_id: Id
    new_amount_monthly: Decimal


class ChangeTaxResidence(_Frozen):
    """A move to another country. Swaps the active TaxRegime mid-projection."""

    type: Literal["change_tax_residence"] = "change_tax_residence"
    country: str
    retag: dict[int, str] = {}
    """The new `tax_treatment` per account id, applied in the month of the move.

    A treatment is scoped to its country, so after the move every account must carry
    one the new regime knows. A plan that leaves any account on a key the new regime
    does not know is refused: that account would otherwise be taxed as nothing.
    """


class Rebalance(_Frozen):
    """Milestone params: move money so equity is `equity_share` of the liquid investments.

    Over the liquid EQUITY and BOND accounts only: a pension, a locked account and a
    wrapper the regime keeps surplus cash out of stay as they are. Within each kind the
    accounts keep their relative weights. A sale is taxed as any other sale, so under a
    realization tax it costs the tax on the gain. A glidepath is several of these.
    """

    type: Literal["rebalance"] = "rebalance"
    equity_share: Annotated[Decimal, Field(ge=0, le=1)]


MilestoneParams = Annotated[
    BuyProperty
    | ExtraRepayment
    | SellProperty
    | IncomeChange
    | ExpenseChange
    | LumpSumIn
    | LumpSumOut
    | Retire
    | ContributionChange
    | ChangeTaxResidence
    | Rebalance,
    Field(discriminator="type"),
]


class TaxMoneyOverride(_Frozen):
    """An indexed tax amount and the price year in which it was entered."""

    model_config = ConfigDict(extra="forbid")

    value: Decimal
    source_year: Annotated[int, Field(ge=1, le=9999)]


TaxOverrides = Mapping[str, Mapping[int, Mapping[str, Decimal | TaxMoneyOverride]]]
"""Per-scenario tax figures by country, application year and field."""


class ScenarioOverrides(_Frozen):
    """A scenario's deviations from the stored plan.

    Only `tax` is read by the engine (`project()`); the caller applies the rest when
    building the `PlanInput` it hands to the engine. An unknown group is a validation
    error, so a typo cannot be stored and then silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    accounts: dict[int, dict[str, object]] = {}
    cash_flows: dict[int, dict[str, object]] = {}
    added_milestones: list[dict[str, object]] = []
    household: dict[str, object] = {}
    # `object`, not `Decimal`: the cash-buffer assumptions include two Literal strings
    # (mode, sweep order) and a bool. Matches `accounts` and `household` above.
    assumptions: dict[str, object] = {}
    tax: TaxOverrides = {}


# --- entities ---


class Household(_Frozen):
    """The unit every other row hangs off, and the owner of the tax country."""

    id: Id
    name: str
    tax_country: str = "NL"
    fiscal_partners: bool = False
    life_expectancy_age: Annotated[int, Field(ge=0, le=130)] = 95


FilingStatus = Literal["single", "married_filing_separately", "married_filing_jointly"]
"""How a US person files. Three values, because only three change the arithmetic.

Married filing separately is the expatriate norm: electing to file jointly drags a
non-resident-alien spouse onto the US return. It is an input rather than an assumption
because it is a decision a real filer makes, and the app should price it rather than
presume it. Head of household is deliberately absent — it needs a qualifying dependent
and a maintained household, neither of which the domain models.
"""

Sex = Literal["female", "male"]
"""Only Austria's pension age reads it: women's Regelpensionsalter is still rising to 65."""


class Person(_Frozen):
    """A household member. `birth_date` drives AOW age and age-triggered milestones."""

    id: Id
    household_id: Id
    name: str
    birth_date: date = date(1990, 1, 1)
    tax_residence: str = "NL"
    pension_age_override: PensionAge | None = None
    sex: Sex | None = None
    """`None` means not recorded, and a regime then applies its men's age: later, never earlier."""
    us_person: bool = False
    """Whether US citizenship-based taxation reaches this person.

    Named for the tax concept rather than `citizenship`, because green-card holders are
    US persons too. A boolean rather than a list of citizenships because the United
    States is the only country that broadly taxes by citizenship — every other
    expatriate is taxed by residence alone, and a foreign holding is one regime plus a
    withholding leak. A tax input and nothing else.
    """

    us_filing_status: FilingStatus | None = None
    """Only meaningful when `us_person`. `None` means not recorded."""


class Account(_Frozen):
    """One asset or debt position.

    `kind` is the country-neutral economic nature the engine reads; `tax_treatment` is
    the country-scoped key only the regime interprets. DEBT balances are negative.
    """

    id: Id
    household_id: Id
    name: str
    kind: AccountKind
    tax_treatment: str
    overlay_treatment: str | None = None
    """The citizenship overlay's classification, as `tax_treatment` is the residence
    regime's.

    Third of three orthogonal classifications, and the seam depends on them staying
    orthogonal: `kind` is country-neutral economic nature for the engine,
    `tax_treatment` is residence-scoped (`nl.box3_investment`), and this is
    citizenship-scoped (`us.non_pfic`). The US overlay must never read an `nl.*` key,
    and NL must never read a `us.*` one.

    `None` means no overlay applies to this account, which is every account in a
    household with no US person.
    """

    owner_person_id: Id | None = None
    isin: str | None = None
    price_source: PriceSource = PriceSource.MANUAL
    # Quote currency, for the price layer only. The engine reads EUR values throughout.
    currency: Currency = "EUR"
    units: Amount | None = None
    manual_value: Amount | None = None
    cost_basis: Amount | None = None
    return_assumption: AnnualRate = 0.0
    volatility_assumption: AnnualRate = 0.0
    # Annual fund cost (TER), a drag on gross return. Nominal like `return_assumption`,
    # so the engine deducts `expense_ratio / 12` a month.
    expense_ratio: AnnualRate = 0.0
    distribution_yield: AnnualRate = 0.0
    """The share of this holding's value that arrives each year as ordinary income —
    dividends, coupons or bank interest — rather than as price appreciation.

    A *decomposition* of `return_assumption`, not an addition to it: the balance still
    grows by the total return, and this only says how much of that growth the tax
    authorities see as income. An accumulating fund reinvests it and the balance is
    unaffected, which is exactly the case that matters, because several countries tax
    that income anyway.

    Zero by default, which means "no income component modelled" and leaves every
    projection that predates this field unchanged. A world equity ETF is around 0.018.
    """
    fund_realized_gain_yield: AnnualRate = 0.0
    """The share of this holding's value that the *fund itself* realises as capital gains
    each year by trading its own portfolio.

    Nothing to do with the holder selling: this is turnover inside the wrapper, which
    some countries pass through and tax annually even though the holder did nothing
    (Austria deems 60% of it distributed). Distinct from `distribution_yield`, which is
    dividends and interest, because the two are taxed on different fractions.

    Zero by default, which is close to true for a physically replicating index ETF —
    in-kind creation and redemption means it rarely realises anything. An actively
    managed fund is materially above zero.
    """
    liquid_from: date | None = None


class CashFlow(_Frozen):
    """A recurring monthly income, expense or contribution."""

    id: Id
    household_id: Id
    label: str
    amount_monthly: Amount
    kind: CashFlowKind
    owner_person_id: Id | None = None
    target_account_id: Id | None = None
    start_date: date | None = None
    end_date: date | None = None
    inflation_linked: bool = True


class Milestone(_Frozen):
    """A one-off event that changes the plan, fired on a date or at a person's age.

    Milestones of one month fire in a fixed order: a `SellProperty` first, so a sale and a
    purchase in the same month move house whichever was created first; a `Rebalance` last;
    every other type in id order.
    """

    id: Id
    household_id: Id
    label: str
    params: MilestoneParams
    on_date: date | None = None
    age_person_id: Id | None = None
    age_years: int | None = None


class Scenario(_Frozen):
    """A named what-if: the stored plan plus a set of overrides."""

    id: Id
    household_id: Id
    name: str
    overrides: ScenarioOverrides = ScenarioOverrides()


SweepOrder = Literal["pro_rata", "safest_first", "riskiest_first"]
"""How a shortfall is raised. Selling only — buying is always pro-rata.

A withdrawal order is a real, named strategy and it governs roughly thirty years of
decumulation; a deposit order is not, and pro-rata buying keeps the allocation from
drifting.
"""

PensionDraw = Literal["alongside", "first", "last"]
"""When the sweep sells the unlocked pension pots against the rest.

"alongside" treats them like any other sellable account under `SweepOrder`; "first" and
"last" drain one group before touching the other, each in `SweepOrder` within itself.
A pension pot is a PENSION account or one on a wrapper the regime keeps surplus cash out
of (`TaxRegime.sweep_excluded_treatments`): a Dutch lijfrente, an Austrian Pensionskasse.
The household picks; choosing for it by tax is the regime's job, not this dial's.
"""


@dataclass(frozen=True)
class Assumptions:
    """The projection's economic and behavioural dials, with the defaults the app ships.

    Frozen: `scenarios.apply_scenario` builds a modified copy rather than mutating the
    baseline, so two scenarios projected back-to-back cannot leak into each other.
    """

    inflation: float = 0.02
    swr: float = 0.04
    coast_return: float = 0.06
    """Assumed nominal return when projecting whether today's capital coasts to FI."""
    coast_target_age: int = 67
    """The age (of the youngest person) by which coasting capital must reach the FIRE
    number. Coast-FIRE promises "you could stop saving today and still retire on time",
    so the runway ends at a retirement age, not at life expectancy.

    # NOTE: a stored age, not the AOW-derived pension date. Deriving it via
    # regime.state_pension_date, as the pension unlock does, would be more faithful.
    """
    house_appreciation: float = 0.02
    state_pension_growth_months_per_decade: int = 3
    """Months the state pension age drifts later per decade of birth year.

    Named for the seam, not for the Dutch instrument behind it: `TaxRegime.state_pension_date`
    takes it, and Austria's flat 65 ignores it entirely.
    """
    index_tax_allowances: bool = True

    usd_to_eur: Decimal = Decimal("0.851")
    """Euros per dollar — the assumed **yearly average** rate, which is the one the IRS
    mandates for the arithmetic that uses it.

    Direction, because getting it backwards is the classic error and this repo has already
    written it down once for the FBAR feed: this is euros per *one dollar*, the same
    convention as `prices.py`'s `fx_rate_to_eur`. Inverting it would move every US
    threshold by ~38 % in the wrong direction.

    **Why an average and not a spot rate.** § 986(a)(1)(A) requires foreign income taxes
    claimed as a credit to be translated at the average rate for the year they relate to,
    and Publication 54 lets income received evenly through the year use the yearly average
    too — which a projection's income is by construction, since it is an annual figure with
    no dates inside it. So the average is both the mandated rule and the only one a
    forward projection can honestly apply.

    **Why it is flat, and why that is not laziness.** No structural exchange-rate model
    beats a random walk out of sample (Meese & Rogoff, 1983, and it has held up), and a
    random walk's forecast is today's rate carried forward unchanged. Holding it flat is
    the best available forecast rather than an absence of one. A user who disagrees moves
    the dial.

    The default is the last rate this repo has a dated source for — the Treasury Reporting
    Rate of Exchange at 2025-12-31, recorded in `docs/decisions.md`. It is a *dial*, not a
    tax figure, so it carries no `Provenance`: nothing about 2065 can be sourced.
    """

    # --- cash buffer (the monthly sweep step) ---
    cash_buffer_mode: Literal["months", "fixed", "off"] = "months"
    """"months" sizes the buffer from spending and self-scales with inflation; "fixed"
    is a flat amount; "off" skips the sweep entirely.

    An explicit mode rather than `cash_buffer_fixed: Decimal | None` where non-None
    wins: that idiom silently ignores whichever field lost, and a user who sets both
    gets no signal about which one is live.

    Note that "fixed" with `cash_buffer_fixed = 0` is a hard overdraft floor *and*
    sweeps every positive euro of cash into investments each month, since the buy
    threshold is `0 * deadband`. Coherent, but it overrides the household's own
    CONTRIBUTION flows in practice.
    """
    cash_buffer_months: float = 6.0
    cash_buffer_fixed: Decimal = Decimal(0)
    cash_buffer_inflation_linked: bool = True
    """Fixed mode only. A flat nominal buffer decays to roughly half its real value over
    forty years, and that decay would be invisible in every chart."""
    cash_buffer_deadband: float = 1.5
    """Invest only above `target * deadband`, so the engine is not trading every month
    over rounding. Selling has no deadband: the target is a hard floor."""
    cash_sweep_order: SweepOrder = "pro_rata"
    pension_draw: PensionDraw = "alongside"
    """Pension payouts are usually taxed as income and other investments as capital, so the
    order decides which tax falls in which year of a drawdown; see `PensionDraw`."""

    # --- withdrawal rule (`_spending_factor`) ---
    spending_rule: Literal["fixed", "guardrail"] = "fixed"
    """"fixed" spends every EXPENSE flow as planned. "guardrail" is Guyton-Klinger's
    capital-preservation rule: it cuts them all by `guardrail_cut` in any run whose
    withdrawal rate rises above its initial rate times `1 + guardrail_band`, and restores
    them once the rate is back at or below the initial rate.

    The rule sleeps until drawdown: the first month whose EXPENSE flows plus housing
    (mortgage payment and VvE) exceed income, so the portfolio funds spending. Flows and
    housing are the same in every run, so drawdown starts in the same month in all of
    them; the rates differ. The withdrawal rate uses up to twelve months of funded
    spending, annualised, plus the tax the portfolio pays (the annual tax and the
    withdrawal tax of the last calendar year wholly inside the spell; see
    `_portfolio_tax`), divided by cash plus every account the cash sweep may sell at
    month-end (an unlocked pension counts; an account before its `liquid_from` does not).
    Until that first full year closes, the rate leaves tax out; its first bill then joins
    the starting rate, so only a tax that grows faster than spending moves the rate.
    A realization tax that rises per withdrawn euro as gains build up (Austrian KESt)
    counts in full, because it is money leaving the portfolio. A rebalance's tax does not
    count: neither the withdrawal tax on its sales nor the annual tax on the gain it
    realized (a US person's), because it is the cost of the switch, not of spending.
    Each run starts from its first finite positive rate with a positive balance.
    A run also cuts when that balance is exhausted and planned expenses plus housing
    still exceed income. Twelve months in a row of income covering spending end the
    spell (a career break followed by work), and the next shortfall starts a new one
    with its own starting rate; a shorter stretch of income inside drawdown changes
    nothing.

    Read at the close of the month before, so a cut applies the month after, like a
    flow-change milestone. All EXPENSE flows, because a flow carries no discretionary
    flag; the mortgage is never cut."""
    guardrail_band: float = 0.2
    guardrail_cut: float = 0.1

    def __post_init__(self) -> None:
        # Validated here because `ScenarioOverrides.assumptions` is `dict[str, object]`,
        # so a typo'd mode or a nonsense number arrives from the API as an ordinary
        # value. A deadband below 1 makes the sell and buy thresholds overlap and the
        # engine churns every month; a negative target makes `surplus` exceed `cash` and
        # the sweep invests money that does not exist.
        if self.cash_buffer_mode not in ("months", "fixed", "off"):
            msg = f"unknown cash_buffer_mode {self.cash_buffer_mode!r}"
            raise ValueError(msg)
        if self.cash_sweep_order not in ("pro_rata", "safest_first", "riskiest_first"):
            msg = f"unknown cash_sweep_order {self.cash_sweep_order!r}"
            raise ValueError(msg)
        if self.pension_draw not in ("alongside", "first", "last"):
            msg = f"unknown pension_draw {self.pension_draw!r}"
            raise ValueError(msg)
        if self.spending_rule not in ("fixed", "guardrail"):
            msg = f"unknown spending_rule {self.spending_rule!r}"
            raise ValueError(msg)
        if self.cash_buffer_deadband < 1.0:
            msg = f"cash_buffer_deadband must be >= 1, got {self.cash_buffer_deadband}"
            raise ValueError(msg)
        if self.cash_buffer_months < 0 or self.cash_buffer_fixed < 0:
            msg = "the cash buffer target must not be negative"
            raise ValueError(msg)
        # Zero or negative would collapse every dollar threshold to nothing or flip its
        # sign, and both fail far downstream — inside a tax ladder, as a charge nobody
        # can explain.
        if self.usd_to_eur <= 0:
            msg = f"usd_to_eur must be a positive rate, got {self.usd_to_eur}"
            raise ValueError(msg)


@dataclass(frozen=True)
class PlanInput:
    """Everything the engine needs, as plain values. Built by the API layer from the DB."""

    household: Household
    people: list[Person]
    accounts: list[Account]
    cash_flows: list[CashFlow]
    milestones: list[Milestone]
    start: date
    assumptions: Assumptions = field(default_factory=Assumptions)
