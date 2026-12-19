"""Request and response schemas.

Read models are the frozen `domain` value objects returned by each row's `to_domain()`
— Decimal fields serialise as strings there already, so no separate "Out" schema is
needed except for PricePoint, which has no domain equivalent (the plan reads only its
latest `value_eur`, folded into `Account.manual_value`). Every other response is typed
here too, so the frontend generates its types from them: `ExportDocument` beside
`ImportDocument`, the rest at the bottom of this file.

Write models validate on the way in. `Milestone.params` and `Scenario.overrides` are
typed as the domain discriminated unions directly, so a typo'd milestone type or a stray
override field fails FastAPI's request validation with 422 before it ever reaches the
database.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PastDate,
    field_validator,
    model_validator,
)

from vuurtoren import domain
from vuurtoren.scenarios import check_assumption_overrides
from vuurtoren.tax.config import Status, Unit, check_tax_overrides, pin_tax_override_source_years
from vuurtoren.tax.regime import Limitation
from vuurtoren.tax.registry import registered_countries


class ApiModel(BaseModel):
    """Base of every request and response model, so a field's docstring is its description."""

    model_config = ConfigDict(use_attribute_docstrings=True)


class HouseholdIn(ApiModel):
    """Request body for a household."""

    name: str = "Household"
    tax_country: str = "NL"
    fiscal_partners: bool = False
    life_expectancy_age: Annotated[int, Field(ge=0, le=130)] = 95

    @field_validator("tax_country")
    @classmethod
    def _known_country(cls, value: str) -> str:
        # Saved unchecked, an unknown country broke every projection with a 500.
        return _check_country(value)


def _check_country(value: str) -> str:
    if value not in registered_countries():
        msg = f"no tax regime for {value!r}; choose one of {registered_countries()}"
        raise ValueError(msg)
    return value


class PersonIn(ApiModel):
    """Request body for a person in the household."""

    household_id: domain.Id
    name: str
    birth_date: PastDate
    tax_residence: str = "NL"
    pension_age_override: domain.PensionAge | None = None
    sex: domain.Sex | None = None
    us_person: bool = False
    us_filing_status: domain.FilingStatus | None = None

    @field_validator("tax_residence")
    @classmethod
    def _known_residence(cls, value: str) -> str:
        return _check_country(value)


class AccountIn(ApiModel):
    """Request body for an account."""

    household_id: domain.Id
    owner_person_id: domain.Id | None = None
    name: str = ""
    kind: domain.AccountKind = domain.AccountKind.CASH
    # Required, no default. `""` is not a treatment any regime lists, so defaulting it
    # turned "the client forgot the field" into the regime's complaint about a value
    # nobody sent; pydantic names the field instead.
    tax_treatment: str
    overlay_treatment: str | None = None
    # Bounded here, not on `domain.Account`: an older stored symbol still reads back, and
    # an older export still imports, since it may be the browser user's only copy.
    isin: str | None = Field(None, max_length=domain.MAX_QUOTE_SYMBOL)
    price_source: domain.PriceSource = domain.PriceSource.MANUAL
    currency: domain.Currency = "EUR"
    units: domain.Amount | None = None
    manual_value: domain.Amount | None = None
    cost_basis: domain.Amount | None = None
    return_assumption: domain.AnnualRate = 0.0
    volatility_assumption: domain.AnnualRate = 0.0
    expense_ratio: domain.AnnualRate = 0.0
    distribution_yield: domain.AnnualRate = 0.0
    fund_realized_gain_yield: domain.AnnualRate = 0.0
    liquid_from: date | None = None

    @model_validator(mode="after")
    def _valid(self) -> AccountIn:
        _check_account(self)
        return self


class CashFlowIn(ApiModel):
    """Request body for a recurring cash flow."""

    household_id: domain.Id
    owner_person_id: domain.Id | None = None
    label: str = ""
    amount_monthly: domain.Amount = Decimal(0)
    kind: domain.CashFlowKind = domain.CashFlowKind.EXPENSE
    target_account_id: domain.Id | None = None
    start_date: date | None = None
    end_date: date | None = None
    inflation_linked: bool = True

    @model_validator(mode="after")
    def _valid(self) -> CashFlowIn:
        _check_cash_flow(self)
        return self


def _check_account(a: AccountIn | domain.Account) -> None:
    """The account rules every way in shares: create, update and import."""
    domain.check_balance_sign(a.name, a.kind, a.manual_value)
    domain.check_pension_owner(a.name, a.kind, a.tax_treatment, a.owner_person_id)


def _check_cash_flow(f: CashFlowIn | domain.CashFlow) -> None:
    """The cash-flow rule create, update and import share."""
    if f.kind is domain.CashFlowKind.CONTRIBUTION and f.target_account_id is None:
        # Without a target the contribution leaves cash and arrives nowhere.
        msg = f"CONTRIBUTION {f.label!r} needs a target_account_id"
        raise ValueError(msg)


MilestoneAge = Annotated[int, Field(ge=0, le=130)]
"""An age a milestone fires at. Past the calendar's year 9999 every projection was a 500."""
MAX_TERM_MONTHS = 1200
"""A mortgage term: past it the payment rounds to interest only, which is no plan."""


class MilestoneIn(ApiModel):
    """Request body for a milestone; `params` is the domain discriminated union.

    Stricter than `domain.Milestone` on purpose: a stored row or an export from before a
    bound still reads back.
    """

    household_id: domain.Id
    label: str = ""
    on_date: date | None = None
    age_person_id: domain.Id | None = None
    age_years: MilestoneAge | None = None
    params: domain.MilestoneParams

    @model_validator(mode="after")
    def _term_in_range(self) -> MilestoneIn:
        # Checked here, not on `BuyProperty`, so a stored row still reads back.
        term = getattr(self.params, "term_months", None)
        if term is not None and not 1 <= term <= MAX_TERM_MONTHS:
            msg = f"term_months must be 1 to {MAX_TERM_MONTHS}"
            raise ValueError(msg)
        return self


class ScenarioIn(ApiModel):
    """Request body for a scenario and its override groups."""

    household_id: domain.Id
    name: str = ""
    overrides: domain.ScenarioOverrides = domain.ScenarioOverrides()

    @model_validator(mode="after")
    def _known_override_fields(self) -> ScenarioIn:
        check_tax_overrides(self.overrides.tax)
        check_assumption_overrides(self.overrides.assumptions)
        self.overrides = pin_tax_override_source_years(self.overrides)
        return self


class PricePointIn(ApiModel):
    """Request body for a price point."""

    account_id: domain.Id
    date: date
    price_native: domain.Amount
    currency: domain.Currency
    fx_rate_to_eur: domain.Amount
    value_eur: domain.Amount
    source: str


class PricePointOut(PricePointIn):
    """A stored price point, read back with its row id."""

    model_config = ConfigDict(
        from_attributes=True, json_schema_serialization_defaults_required=True
    )
    id: domain.Id


class ActualMonth(ApiModel):
    """One month's actual spending, net of refunds, from a budgeting-app import."""

    model_config = ConfigDict(from_attributes=True)
    household_id: domain.Id
    month: date
    """The month's first day."""
    spending: Annotated[domain.Amount, Field(decimal_places=2)]

    @field_validator("month")
    @classmethod
    def _first_of_month(cls, value: date) -> date:
        if value.day != 1:
            msg = "a month is stored by its first day"
            raise ValueError(msg)
        return value


MAX_STORED_MONTHS = 1200
"""A household's stored months: far past one import's, since they accumulate over years.
Apply stops there, and import refuses past it, so every export can be restored."""


class ActualMonthIn(ActualMonth):
    """A month to store, from 1900 to the current month.

    The bound is on input only: a stored month past a clock that was set back, or on
    another machine, must still list and export.
    """

    @field_validator("month")
    @classmethod
    def _in_range(cls, value: date) -> date:
        if value.year < 1900:
            msg = f"month {value} is before 1900"
            raise ValueError(msg)
        if value > date.today().replace(day=1):  # noqa: DTZ011 -- a calendar day
            msg = f"month {value} is after the current month"
            raise ValueError(msg)
        return value


def check_one_row_per_month(months: list[ActualMonthIn]) -> None:
    """Refuse two rows for one household's month: the second would be stored over the first."""
    if len({(m.household_id, m.month) for m in months}) < len(months):
        msg = "two actual months share a month"
        raise ValueError(msg)


class ManualPriceIn(ApiModel):
    """Request body for /api/price-points/manual: the server does the FX."""

    account_id: domain.Id
    date: date
    price: domain.Amount | None = None
    value: domain.Amount | None = None


class AssumptionsIn(ApiModel):
    """Economy-wide assumptions for one projection run."""

    # A misspelt or retired field (`aow_growth_months_per_decade`) is a 422, not a default.
    # A NaN or infinite rate is a 422 too: it would turn every balance into NaN.
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    inflation: float = 0.02
    swr: float = 0.04
    coast_return: float = 0.06
    house_appreciation: float = 0.02
    state_pension_growth_months_per_decade: int = 3
    """Months the state pension age drifts later per decade of birth year. See `Assumptions`."""
    index_tax_allowances: bool = True
    usd_to_eur: Decimal = Decimal("0.851")
    """Euros per dollar, the assumed yearly average — the rate the IRS mandates for
    translating income and creditable foreign taxes. Only a household with a US person
    reads it. See `Assumptions.usd_to_eur`."""
    spending_rule: Literal["fixed", "guardrail"] = "fixed"
    """See `Assumptions.spending_rule`."""
    guardrail_band: float = 0.2
    guardrail_cut: float = 0.1

    @model_validator(mode="after")
    def _rates_in_range(self) -> AssumptionsIn:
        check_assumption_overrides(self.model_dump())
        return self


_MAX_PROJECT_RUNS = 10_000
"""Each run is a full (n_months,) series per account; past this a request is a memory
problem, not a sharper fan chart."""

MAX_SOLVE_RUNS = 2000
"""Monte Carlo runs per step on solve, retirement and sweep, which repeat the simulation
many times per request."""

MAX_SWEEP_POINTS = 60
"""Curve points per sweep; each point is its own Monte Carlo evaluation."""


class PlanRequestBase(ApiModel):
    """The fields every request that names a plan carries.

    `scenario_id` and `overrides` are mutually exclusive: one names a stored scenario,
    the other is an unsaved one (a drawer preview, live tax edits in `overrides.tax`).
    An unknown field is a 422, not ignored: a misspelt or retired field would otherwise
    run a different plan than the caller meant.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    household_id: domain.Id | None = None
    """None picks the sole household — there is exactly one in v1."""
    scenario_id: domain.Id | None = None
    start: date = Field(ge=date(1900, 1, 1), le=date(2200, 12, 31))
    """Wide on purpose: past it a projection runs for millennia, not a plan."""
    assumptions: AssumptionsIn = AssumptionsIn()
    overrides: domain.ScenarioOverrides | None = None
    """Inline scenario overrides, applied through `apply_scenario` and never persisted."""


class ProjectRequest(PlanRequestBase):
    """Request body for /api/project."""

    n_runs: int = Field(1, ge=1, le=_MAX_PROJECT_RUNS)
    seed: int | None = Field(None, ge=0, le=2**53 - 1)
    """Monte Carlo seed. None with n_runs > 1 gets one assigned and echoed back."""
    mode: Literal["gaussian", "historical", "sequential"] = "gaussian"
    """Returns model for n_runs > 1. "gaussian" draws per-month shocks from
    the account assumptions; "historical" bootstraps blocks of real global-equity years;
    "sequential" runs each real start year as its own path, so a run has a
    calendar name. Ignored at n_runs == 1 — the deterministic path uses
    fixed returns — and "historical" there is rejected rather than silently ignored.
    "sequential" ignores `n_runs` and `seed` entirely: the dataset fixes the run count
    and there is no rng to seed. Both are echoed back as what actually ran."""
    min_end_net_worth: float | None = None
    """Bequest floor / die-with-zero: a run counts as a success only if it ends with at
    least this much net worth. None keeps plain solvency. Monte Carlo only — it shapes
    `success_probability`, which the deterministic run does not report."""


class TaxExplanationRequest(PlanRequestBase):
    """The deterministic plan plus the closed tax year to inspect."""

    year: int = Field(ge=1, le=9999)


class SolveGoal(ApiModel):
    """The target /api/solve bisects toward. Fields used depend on `type`."""

    model_config = ConfigDict(allow_inf_nan=False)
    type: Literal["fire_by", "net_worth_at", "success_at_least"]
    year: int | None = Field(None, ge=1, le=9999)
    """fire_by / net_worth_at: reach the goal on or before December of this year."""
    at_least: float | None = None
    """net_worth_at: the end-year net worth to land on. 0 is die-with-zero."""
    probability: float | None = Field(None, gt=0, lt=1)
    """success_at_least: the Monte Carlo solvency fraction to hold."""
    n_runs: int = Field(1000, ge=1, le=MAX_SOLVE_RUNS)
    """success_at_least: Monte Carlo runs per bisection step."""
    min_end_net_worth: float | None = None
    """success_at_least: the bequest floor, as on `ProjectRequest`. None keeps plain
    solvency."""


class SolveRequest(PlanRequestBase):
    """Request body for /api/solve — the plan-assembly half of ProjectRequest plus a knob.

    Carries the knob to bisect and the goal to hit. No n_runs/seed/mode here: the
    deterministic goals run at n_runs=1 and success_at_least carries its own n_runs.
    """

    knob: Literal["monthly_spending", "monthly_contributions"]
    goal: SolveGoal


class RetirementRequest(PlanRequestBase):
    """Request body for /api/retirement — early retirement, both directions.

    Exactly one of `at_date` / `probability`: the first reports the odds for a date the
    user names, the second solves for the earliest date clearing a probability they name.
    Sending both is a caller error rather than a silently-picked default.

    Shaped like `SolveRequest` rather than `ProjectRequest`: `mode` and
    `min_end_net_worth` mean nothing here, and the run count is the only knob wanted.
    """

    person_ids: list[domain.Id] = Field(min_length=1)
    """Whose income stops. One id solves one person's date; several solve a shared one —
    "retire together" is a longer list, not a second mode."""
    residual_monthly: domain.Amount = Decimal(0)
    """What the named people still earn afterwards. 0 is full retirement; a positive
    figure is baristaFIRE. The UI's %-of-salary / %-of-expenses toggles resolve to this
    absolute amount before sending, so the server has no opinion about which produced it."""
    at_date: date | None = None
    probability: float | None = Field(None, gt=0, lt=1)
    n_runs: int = Field(1000, ge=1, le=MAX_SOLVE_RUNS)


class SensitivityRequest(PlanRequestBase):
    """Request body for /api/sensitivity — the plan-assembly half plus the metric to rank on.

    No knob: the tornado moves every assumption it can, which is the point of it. No
    n_runs/seed either — it is the deterministic path throughout.
    """

    metric: Literal["fi_year", "end_net_worth"] = "fi_year"


class SweepRequest(PlanRequestBase):
    """Request body for /api/sweep — like SolveRequest but a whole curve, not one answer."""

    knob: Literal["monthly_spending", "monthly_contributions"]
    points: int = Field(25, ge=2, le=MAX_SWEEP_POINTS)
    n_runs: int = Field(500, ge=1, le=MAX_SOLVE_RUNS)


class FbarRequest(ProjectRequest):
    """A projection request plus the reporting year to read off it.

    Subclasses `ProjectRequest` rather than repeating it: the worksheet is a *reading* of
    a projection, so it must be built from the same plan, the same assumptions and the
    same start date the user is looking at. Monte Carlo fields are inherited and ignored —
    a filing obligation is not a distribution, so run 0 is what gets read.
    """

    year: int = Field(ge=1, le=9999)
    usd_per_eur_override: Decimal | None = Field(default=None, gt=0)
    """Skip the Treasury fetch and use this rate instead — `exchange_rate` as Treasury
    publishes it, foreign currency per one US dollar. For a year Treasury has not published
    yet, which every projected year is."""


_OLD_PENSION_GROWTH = "aow_growth_months_per_decade"
_REMOVED_TAX_FIELD = "pension_withdrawal_rate"


def _drop_removed_tax_field(tax: dict[str, object]) -> None:
    """Pop `pension_withdrawal_rate` from every country and year, in place.

    A year or country that leaves empty overrides nothing, so it goes too, as the
    migrations prune a database.
    """
    for code, country in list(tax.items()):
        if not isinstance(country, dict):
            continue
        for key, year in list(country.items()):
            if isinstance(year, dict):
                year.pop(_REMOVED_TAX_FIELD, None)
                if not year:
                    del country[key]
        if not country:
            del tax[code]


class ExportDocument(ApiModel):
    """One household and every row hanging off it, as `/api/export` writes it.

    Users keep these files, so this is a stable format: a change to any model below
    must leave the JSON of an existing export unchanged (`test_export_document_bytes`).
    """

    version: int
    """1, or 2 when a scenario stores a tax money override with its price year."""
    household: domain.Household
    people: list[domain.Person]
    accounts: list[domain.Account]
    price_points: list[PricePointOut]
    cash_flows: list[domain.CashFlow]
    milestones: list[domain.Milestone]
    scenarios: list[domain.Scenario]
    actual_months: list[ActualMonth] = Field(default=[], exclude_if=lambda months: not months)
    """Left out when empty, so an export from before it existed keeps its bytes."""


class ImportDocument(ExportDocument):
    """An export document read back for import.

    Each section is typed as the same model the export dumped, so a malformed document
    fails FastAPI validation with 422 before a single row is written. A missing section
    reads as empty.
    """

    people: list[domain.Person] = []
    accounts: list[domain.Account] = []
    price_points: list[PricePointOut] = []
    cash_flows: list[domain.CashFlow] = []
    milestones: list[domain.Milestone] = []
    scenarios: list[domain.Scenario] = []
    actual_months: list[ActualMonthIn] = Field(default=[], max_length=MAX_STORED_MONTHS)  # ty: ignore[incompatible-attribute-override] -- import checks the input bound; export reads without it

    @model_validator(mode="before")
    @classmethod
    def _upgrade_legacy_scenarios(cls, data: object) -> object:
        # Older exports still import, upgraded as the migrations upgrade a database.
        # v0.1.0 wrote an empty `milestones` group into every scenario's overrides, a
        # group it never applied: dropped here, while a non-empty one is left for
        # `ScenarioOverrides` to refuse as an unknown key. And the assumption
        # `aow_growth_months_per_decade` is renamed; where both names are stored the new
        # one is kept. The tax field `pension_withdrawal_rate` no longer exists, so an
        # override of it is dropped from every country and year.
        scenarios = data.get("scenarios") if isinstance(data, dict) else None
        for s in scenarios if isinstance(scenarios, list) else []:
            overrides = s.get("overrides") if isinstance(s, dict) else None
            if not isinstance(overrides, dict):
                continue
            if overrides.get("milestones") == {}:
                del overrides["milestones"]
            assumptions = overrides.get("assumptions")
            if isinstance(assumptions, dict) and _OLD_PENSION_GROWTH in assumptions:
                old = assumptions.pop(_OLD_PENSION_GROWTH)
                assumptions.setdefault("state_pension_growth_months_per_decade", old)
            if isinstance(tax := overrides.get("tax"), dict):
                _drop_removed_tax_field(tax)
        return data

    @model_validator(mode="before")
    @classmethod
    def _own_legacy_pensions(cls, data: object) -> object:
        # A PENSION account exported before every one needed an owner may have none. With
        # one person in the household it can only be theirs, as the migration decides for
        # a database; otherwise `_check_account` refuses it.
        if not isinstance(data, dict):
            return data
        people, accounts = data.get("people"), data.get("accounts")
        if not (isinstance(people, list) and len(people) == 1 and isinstance(accounts, list)):
            return data
        person_id = people[0].get("id") if isinstance(people[0], dict) else None
        for a in accounts:
            if (
                isinstance(a, dict)
                and a.get("owner_person_id") is None
                and a.get("kind") in domain.AccountKind
                and domain.needs_owner(domain.AccountKind(a["kind"]), a.get("tax_treatment", ""))
            ):
                a["owner_person_id"] = person_id
        return data

    @model_validator(mode="after")
    def _valid(self) -> ImportDocument:
        # Import writes straight to the tables, so it applies the create rules itself.
        for a in self.accounts:
            if domain.needs_owner(a.kind, a.tax_treatment) and a.owner_person_id is None:
                # The file may be the only copy (the browser build keeps nothing else), so
                # the fix is named in the file's own terms.
                label = domain.pension_label(a.name, a.kind, a.tax_treatment)
                msg = (
                    f"{label} needs an owner the import cannot guess: "
                    "set its owner_person_id in the file to one of the people's ids"
                )
                raise ValueError(msg)
            _check_account(a)
        for f in self.cash_flows:
            _check_cash_flow(f)
        for p in self.people:
            _check_country(p.tax_residence)
        _check_references(self)
        for m in self.actual_months:
            if m.household_id != self.household.id:
                msg = f"actual month {m.month}: household_id points outside the document"
                raise ValueError(msg)
        check_one_row_per_month(self.actual_months)
        for s in self.scenarios:
            # The checks a scenario save runs, so a stored scenario can always project.
            try:
                check_tax_overrides(s.overrides.tax)
                check_assumption_overrides(s.overrides.assumptions)
            except ValueError as exc:
                msg = f"scenario {s.id} ({s.name!r}): {exc}"
                raise ValueError(msg) from exc
        return self


# A field named with one of these suffixes holds the id of that kind of row.
_REF_SUFFIXES = (
    ("household_id", "household"),
    ("person_id", "person"),
    ("account_id", "account"),
    ("cash_flow_id", "cash_flow"),
)
# Dicts keyed by row id: milestone `retag`, and scenario `overrides.accounts`/`.cash_flows`.
_ID_KEYED = {"retag": "account", "accounts": "account", "cash_flows": "cash_flow"}


def _check_references(doc: ImportDocument) -> None:
    """Refuse a row that names a household, person, account or cash flow the document lacks.

    Import keeps ids verbatim, so such a reference would graft the row onto a household
    the document does not describe. The walk goes by field name, through milestone params
    and scenario overrides too, so a new `*_person_id` field is covered without a list.
    """
    ids: dict[str, set[int | None]] = {
        "household": {doc.household.id},
        "person": {p.id for p in doc.people},
        "account": {a.id for a in doc.accounts},
        "cash_flow": {c.id for c in doc.cash_flows},
    }
    sections = {
        "person": doc.people,
        "account": doc.accounts,
        "price point": doc.price_points,
        "cash flow": doc.cash_flows,
        "milestone": doc.milestones,
        "scenario": doc.scenarios,
    }
    for name, rows in sections.items():
        seen: set[int] = set()
        for row in rows:
            if row.id in seen:
                msg = f"two {name} rows share id {row.id}"
                raise ValueError(msg)
            seen.add(row.id)
            if where := _outside_reference(row.model_dump(), ids, ""):
                msg = f"{name} {row.id}: {where} points outside the document"
                raise ValueError(msg)


def _as_id(value: object) -> int | None:
    """`value` as a row id, or None when it cannot be one.

    A numeric string counts: untyped overrides (`added_milestones`) may hold `"1"`, which
    the projection's `Milestone.model_validate` coerces, so such an export must re-import.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdecimal():
        return int(value)
    return None


def _outside_reference(node: object, ids: dict[str, set[int | None]], path: str) -> str | None:
    """The path and value of the first reference in `node` that `ids` lacks, if any."""
    items = (
        enumerate(node)
        if isinstance(node, list)
        else node.items()
        if isinstance(node, dict)
        else ()
    )
    for key, value in items:
        where = f"{path}.{key}" if path else str(key)
        if isinstance(value, dict) and (keyed := _ID_KEYED.get(key)):
            for ref in value:
                if _as_id(ref) not in ids[keyed]:
                    return f"{where} key {ref!r}"
        kind = next((k for suffix, k in _REF_SUFFIXES if str(key).endswith(suffix)), None)
        if kind and value is not None:
            if _as_id(value) not in ids[kind]:
                return f"{where} {value!r}"
            continue
        if found := _outside_reference(value, ids, where):
            return found
    return None


# --- compute responses ---
# Field order is the JSON key order, so it must match what the endpoints return.


class FlowTotalsOut(ApiModel):
    """Monthly flow totals, run-independent. Index 0 is the opening position."""

    income: list[float]
    expenses: list[float]
    contributions: list[float]
    housing: list[float]


class FireOut(ApiModel):
    """The deterministic projection's FI/FIRE figures. Every list is per run."""

    fire_number: float
    fi_dates: list[date | None]
    """None = that run never reached FI."""
    coast_fire_dates: list[date | None]
    savings_rate: float
    fire_usable: list[list[float]]
    """(n_runs, n_months)."""
    net_swr: float
    """Gross SWR minus the Box 3 drag on the investment portfolio: "4% after Box 3"."""


class ProjectionOut(ApiModel):
    """/api/project at n_runs=1.

    `net_worth`, `components` and `investment_income` are (n_runs, n_months) matrices even
    at n_runs=1, so every reader slices run 0 itself.
    """

    months: list[date]
    inflation_factor: list[float]
    """Cumulative price level per month, 1.0 at the start: the real-terms deflator."""
    flow_totals: FlowTotalsOut
    net_worth: list[list[float]]
    components: dict[str, list[list[float]]]
    tax_paid: dict[str, list[list[float]]]
    """Per tax year, (n_runs, n_years): investment_tax, housing_adjustment, withdrawal_tax."""
    one_off_costs: dict[str, list[float]]
    """Per run: transfer_tax."""
    investment_income: list[list[float]]
    fire: FireOut
    cash_shortfall: list[date | None]
    """Per run, the month cash first went negative; None if it never did."""


class BandsOut(ApiModel):
    """Net-worth percentiles per month across the runs."""

    p10: list[float]
    p50: list[float]
    p90: list[float]


class MonteCarloFireOut(ApiModel):
    """The Monte Carlo FI figures. `fi_dates` is per run and drives the FIRE-date histogram."""

    fire_number: float
    savings_rate: float
    fi_dates: list[date | None]
    net_swr: float


class SpendingCutsOut(ApiModel):
    """How often the withdrawal rule cut spending across the Monte Carlo runs."""

    share_of_runs: float
    """Fraction of runs that cut spending in at least one month. 0 under the fixed rule."""
    median_months: float | None
    """Among the runs that cut, the median number of months spent cut. None if none did."""


class MonteCarloOut(ApiModel):
    """/api/project at n_runs > 1: percentile bands, not n_runs x n_months of JSON."""

    months: list[date]
    inflation_factor: list[float]
    n_runs: int
    seed: int | None
    """None in sequential mode, which has no rng to seed."""
    mode: Literal["gaussian", "historical", "sequential"]
    start_years: list[int] | None
    """Sequential mode only: run r is start year start_years[r]."""
    bands: BandsOut
    success_probability: float
    solvent_fraction: list[float]
    """Fraction of runs still solvent at each month."""
    survival: list[float]
    """P(at least one person alive) per month, from the CBS life table."""
    flow_totals: FlowTotalsOut
    fire: MonteCarloFireOut
    spending_cuts: SpendingCutsOut


class SolveOut(ApiModel):
    """/api/solve. `solved_monthly` is None when the goal has no solution in range."""

    knob: Literal["monthly_spending", "monthly_contributions"]
    baseline_monthly: float
    solved_monthly: float | None
    achieved: float | None
    converged: bool


class RetirementOut(ApiModel):
    """/api/retirement. `fi_date` is the 4%-rule date from the same run, shown beside it."""

    retire_date: date | None
    achieved: float | None
    fi_date: date | None
    converged: bool


class SweepPointOut(ApiModel):
    """One knob level on the spending-vs-success curve."""

    monthly: float
    success: float
    end_worth: float


class SweepOut(ApiModel):
    """/api/sweep."""

    knob: Literal["monthly_spending", "monthly_contributions"]
    baseline_monthly: float
    points: list[SweepPointOut]


class SensitivityRowOut(ApiModel):
    """One tornado bar. `low`/`high` are None when FI is not reached that way."""

    knob: Literal["return_assumption", "inflation", "swr", "house_appreciation"]
    delta: float
    low: float | None
    high: float | None


class SensitivityOut(ApiModel):
    """/api/sensitivity. `baseline` is None for an FI year the baseline never reaches."""

    metric: Literal["fi_year", "end_net_worth"]
    baseline: float | None
    rows: list[SensitivityRowOut]


class TaxFieldOut(ApiModel):
    """One resolved tax figure with its provenance, as the tax panel shows it."""

    value: str
    unit: Unit | None
    source_year: int
    description: str | None
    status: Status
    source: str
    sources: list[str] = Field(default_factory=list)
    verified_on: str


class TaxConfigOut(ApiModel):
    """/api/tax-config. `currency` is the ISO code the money figures are denominated in."""

    country: str
    year: int
    currency: str
    valid_treatments: list[str]
    fields: dict[str, TaxFieldOut]


class ImportedCountsOut(ApiModel):
    """Rows written per section."""

    people: int
    accounts: int
    price_points: int
    cash_flows: int
    milestones: int
    scenarios: int
    actual_months: int


class ImportOut(ApiModel):
    """/api/import: the household the document created, and what it held."""

    household_id: domain.Id
    imported: ImportedCountsOut


class MetaOut(ApiModel):
    """/api/meta: what a first-time reader needs to judge the numbers in front of them."""

    version: str
    """The server's package version."""
    example_data: bool
    """The stored household is still the committed fictional one, matched on names."""
    tax_country: str | None
    """None when no household is stored."""
    overlay_countries: list[str]
    """Citizenship taxes that also reach the household, such as "US"."""
    limitations: list[Limitation]


class RefreshOutcomeOut(ApiModel):
    """One account's price refresh. A failure is an entry here, never an error response."""

    account_id: domain.Id
    account_name: str
    ok: bool
    value_eur: str | None
    """The new value as a decimal string; None when the refresh failed."""
    error: str | None


class FbarRateOut(ApiModel):
    """The Treasury year-end rate the worksheet used, or the override in its place."""

    record_date: str
    exchange_rate: str
    """Foreign currency per one US dollar, Treasury's convention, as a decimal string."""


class FbarAccountOut(ApiModel):
    """One account's line on a worksheet. Money is a decimal string."""

    account_id: domain.Id
    name: str
    peak_local: str
    year_end_local: str
    peak_usd: str
    year_end_usd: str


class FbarWorksheetOut(ApiModel):
    """One US person's FBAR and Form 8938 figures for the year. Money is a decimal string."""

    person_id: domain.Id
    person_name: str
    filing_status: domain.FilingStatus
    accounts: list[FbarAccountOut]
    aggregate_peak_usd: str
    aggregate_year_end_usd: str
    fbar_triggered: bool
    fbar_threshold_usd: str
    fatca_aggregate_peak_usd: str
    fatca_aggregate_year_end_usd: str
    fatca_triggered: bool
    fatca_trigger_reason: Literal["both", "last_day", "any_time"] | None
    """Which of the two Form 8938 tests crossed: either alone is enough to trigger."""
    fatca_last_day_threshold_usd: str
    fatca_any_time_threshold_usd: str


class FbarOut(ApiModel):
    """/api/reporting/fbar, one worksheet per US person in the household."""

    year: int
    rate: FbarRateOut | None
    """None when the household has no US person, and so no worksheet needed a rate."""
    worksheets: list[FbarWorksheetOut]
    """Empty for a household with no US person: a real answer, not an error."""
