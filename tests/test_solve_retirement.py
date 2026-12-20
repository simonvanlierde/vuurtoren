"""The early-retirement solver: bisect the retirement month, not a euro amount."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from test_engine import simple_plan
from test_solve import _HEAVY_TAX
from vuurtoren.domain import (
    Account,
    AccountKind,
    Assumptions,
    CashFlow,
    CashFlowKind,
    Household,
    IncomeChange,
    Milestone,
    Person,
    Retire,
)
from vuurtoren.engine import monthly_inflation_rate, project, projection_months
from vuurtoren.solve import _retirement_run, retire_at, retirement_success, solve_retirement

if TYPE_CHECKING:
    from vuurtoren.domain import PlanInput


def _plan(*, salary: str = "5000", spend: str = "2500", equity: str = "400000") -> PlanInput:
    """One earner, one spender, one pot — enough for retirement to be a real question."""
    household = Household(id=1, name="T", fiscal_partners=False, life_expectancy_age=90)
    people = [Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))]
    accounts = [
        Account(
            id=2,
            household_id=1,
            owner_person_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment="nl.box3_bank",
            manual_value=Decimal(20000),
            return_assumption=0.0,
        ),
        Account(
            id=1,
            household_id=1,
            owner_person_id=1,
            name="Equity",
            kind=AccountKind.EQUITY,
            tax_treatment="nl.box3_investment",
            manual_value=Decimal(equity),
            return_assumption=0.06,
            volatility_assumption=0.15,
        ),
    ]
    flows = [
        CashFlow(
            id=1,
            household_id=1,
            owner_person_id=1,
            label="salary",
            amount_monthly=Decimal(salary),
            kind=CashFlowKind.INCOME,
            inflation_linked=True,
        ),
        CashFlow(
            id=2,
            household_id=1,
            label="living",
            amount_monthly=Decimal(spend),
            kind=CashFlowKind.EXPENSE,
            inflation_linked=True,
        ),
    ]
    return simple_plan(household=household, people=people, accounts=accounts, cash_flows=flows)


def _no_inflation(plan: PlanInput) -> PlanInput:
    """`plan` at 0 % inflation, where a residual's quote is the residual itself."""
    return replace(plan, assumptions=replace(plan.assumptions, inflation=0.0))


def _one_year_plan(*, cash: str = "500") -> PlanInput:
    """Twelve flat months: one missing salary exhausts a pot below EUR 1,000."""
    plan = _plan(salary="1000", spend="1000", equity="0")
    return replace(
        plan,
        household=plan.household.model_copy(update={"life_expectancy_age": 37}),
        accounts=[plan.accounts[0].model_copy(update={"manual_value": Decimal(cash)})],
        assumptions=Assumptions(inflation=0.0, cash_buffer_mode="off"),
    )


@pytest.mark.parametrize(("cash", "month"), [("12000", 0), ("500", 11)])
def test_retirement_solver_places_the_earliest_feasible_boundary(cash: str, month: int) -> None:
    """The first and last placeable months are valid solutions, including an exact tie."""
    plan = _one_year_plan(cash=cash)
    result = solve_retirement(
        plan, probability=1.0, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    assert result.converged
    assert result.retire_date == projection_months(plan)[month]
    at_solution = project(retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(0)))
    assert result.achieved == at_solution.success_probability() == 1.0
    if month:
        earlier = project(retire_at(plan, month - 1, person_ids=[1], residual_monthly=Decimal(0)))
        assert earlier.success_probability() == 0.0


@pytest.mark.parametrize(("requested", "month"), [(0, 0), (11, 11)])
def test_retirement_odds_cover_the_simulated_months(requested: int, month: int) -> None:
    """The final reported month is an ending balance; retirement must fire before it."""
    plan = _one_year_plan()
    result = retirement_success(
        plan, at_month=requested, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    projection = project(retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(0)))
    assert result.retire_date == projection_months(plan)[month]
    assert result.achieved == projection.success_probability()
    assert result.fi_date == projection.fire.fi_dates[0]


@pytest.mark.parametrize(("requested", "month"), [("-1", 0), ("0.9", 0), ("11", 11), ("12", 11)])
def test_retirement_candidates_clamp_before_placing_a_milestone(requested: str, month: int) -> None:
    """A candidate truncates fractional indices and clamps at both simulation bounds."""
    plan = _one_year_plan()
    run = _retirement_run(
        plan,
        12,
        person_ids=[1],
        residual_monthly=Decimal(0),
        n_runs=1,
        seed=0,
        tax_overrides=None,
    )
    projection = run(Decimal(requested))
    expected = project(retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(0)))
    assert projection.flow_totals["income"].tolist() == expected.flow_totals["income"].tolist()


@pytest.mark.parametrize("month", [0, 11])
def test_retirement_income_ends_after_the_named_month(month: int) -> None:
    """Salary includes the retirement month; the residual starts in the following month."""
    plan = replace(_one_year_plan(), start=date(2026, 7, 1))
    # Keep a full year after moving the start; the person turns 37 the following July.
    plan = replace(
        plan, people=[plan.people[0].model_copy(update={"birth_date": date(1990, 7, 1)})]
    )
    projection = project(retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(200)))
    assert projection.flow_totals["income"][1 : month + 2].tolist() == [1000.0] * (month + 1)
    assert projection.flow_totals["income"][month + 2 :].tolist() == [200.0] * (11 - month)
    assert len(projection.months) == 13


def test_retire_at_zeroes_the_owned_income_flow() -> None:
    """Residual 0 reproduces Retire: the person's own income stops, nothing else moves."""
    plan = _plan()
    out = retire_at(plan, 60, person_ids=[1], residual_monthly=Decimal(0))
    added = [m for m in out.milestones if m not in plan.milestones]
    assert len(added) == 1
    params = added[0].params
    assert isinstance(params, IncomeChange)
    assert params.new_amount_monthly == Decimal(0)
    # The salary itself ends in the retirement month; the change sets its continuation.
    flows = {f.id: f for f in out.cash_flows}
    assert flows[1].end_date == date(2031, 1, 1)
    assert flows[params.cash_flow_id].start_date == date(2031, 2, 1)


def test_retire_at_keeps_a_residual_for_barista() -> None:
    """BaristaFIRE is the same milestone with a non-zero amount — not a second path."""
    out = retire_at(_no_inflation(_plan()), 60, person_ids=[1], residual_monthly=Decimal(1500))
    added = [m.params for m in out.milestones if isinstance(m.params, IncomeChange)]
    assert added[0].new_amount_monthly == Decimal(1500)


def test_retire_at_leaves_flows_owned_by_others_alone() -> None:
    """Per-person: solving one person's date must not silently retire the household."""
    plan = _plan()
    other = plan.cash_flows[0].model_copy(update={"id": 9, "owner_person_id": 2})
    plan = replace(plan, cash_flows=[*plan.cash_flows, other])
    out = retire_at(plan, 60, person_ids=[1], residual_monthly=Decimal(0))
    ended = {f.id for f in out.cash_flows if f.end_date is not None}
    assert ended == {1}


def test_retire_at_splits_the_residual_across_several_owned_flows() -> None:
    """Two salaries, one residual: shares are preserved, and they sum to the residual."""
    plan = _plan()
    second = plan.cash_flows[0].model_copy(
        update={"id": 9, "amount_monthly": Decimal(5000), "label": "bonus"}
    )
    plan = replace(plan, cash_flows=[*plan.cash_flows, second])
    out = retire_at(_no_inflation(plan), 60, person_ids=[1], residual_monthly=Decimal(2000))
    amounts = [
        p.new_amount_monthly
        for p in (m.params for m in out.milestones)
        if isinstance(p, IncomeChange)
    ]
    assert sum(amounts) == Decimal(2000)
    assert amounts[0] == amounts[1]  # equal salaries -> equal halves


def _with_a_later_raise(plan: PlanInput) -> PlanInput:
    """`plan` with a stored raise to 7,000 a month that fires ten years in."""
    raise_ = Milestone(
        id=1,
        household_id=1,
        label="promotion",
        on_date=date(plan.start.year + 10, 1, 1),
        params=IncomeChange(cash_flow_id=1, new_amount_monthly=Decimal(7000)),
    )
    return replace(plan, milestones=[raise_])


def test_a_later_raise_does_not_bring_a_retired_salary_back() -> None:
    """Retiring at month 60 stops the salary for good, as a Retire milestone would.

    The retirement was an IncomeChange to zero, so a stored raise firing after it set the
    salary to 7,000 again and the "retired" person went back to work.
    """
    plan = _with_a_later_raise(_plan())
    income = project(retire_at(plan, 60, person_ids=[1], residual_monthly=Decimal(0)))
    assert income.flow_totals["income"][62:].max() == 0.0


def test_a_later_raise_does_not_replace_a_barista_residual() -> None:
    """The residual is what the person earns after retiring, whatever the old job did."""
    plan = replace(_with_a_later_raise(_plan()), assumptions=Assumptions(inflation=0.0))
    income = project(retire_at(plan, 60, person_ids=[1], residual_monthly=Decimal(1500)))
    assert income.flow_totals["income"][62:].max() == 1500.0
    assert income.flow_totals["income"][1:61].min() == 5000.0


def test_retire_at_retires_an_income_below_one_euro() -> None:
    """Only no owned income at all leaves the plan untouched, however small the income."""
    out = retire_at(_plan(salary="0.50"), 60, person_ids=[1], residual_monthly=Decimal(0))
    assert {f.id: f.end_date for f in out.cash_flows}[1] == date(2031, 1, 1)


def test_retire_at_with_no_owned_income_changes_nothing() -> None:
    """Nothing to retire from is not a division by zero."""
    plan = _plan()
    out = retire_at(plan, 60, person_ids=[99], residual_monthly=Decimal(0))
    assert out.milestones == plan.milestones


def test_solving_finds_a_date_and_it_clears_the_target() -> None:
    """The solved month actually achieves the requested probability."""
    r = solve_retirement(
        _plan(), person_ids=[1], residual_monthly=Decimal(0), probability=0.85, n_runs=200
    )
    assert r.converged
    assert r.retire_date is not None
    assert r.achieved is not None
    assert r.achieved >= 0.80  # bisection tolerance, not an exact equality


def test_retiring_later_is_never_worse() -> None:
    """The monotonicity the bisection rests on, asserted rather than assumed."""
    plan = _plan()
    early = retirement_success(
        plan, at_month=60, person_ids=[1], residual_monthly=Decimal(0), n_runs=200
    )
    late = retirement_success(
        plan, at_month=300, person_ids=[1], residual_monthly=Decimal(0), n_runs=200
    )
    assert late.achieved is not None
    assert early.achieved is not None
    assert late.achieved >= early.achieved


def test_a_residual_beats_retiring_outright_on_the_same_date() -> None:
    """BaristaFIRE is strictly easier than full FIRE, which is the whole point of it."""
    plan = _plan()
    full = retirement_success(
        plan, at_month=120, person_ids=[1], residual_monthly=Decimal(0), n_runs=200
    )
    barista = retirement_success(
        plan, at_month=120, person_ids=[1], residual_monthly=Decimal(1500), n_runs=200
    )
    assert barista.achieved is not None
    assert full.achieved is not None
    assert barista.achieved >= full.achieved


def test_an_unreachable_target_does_not_converge() -> None:
    """A household that cannot retire at any date says so, rather than returning month 0.

    It has to be one that fails *while still working*: retiring in the horizon's last
    months is barely retiring at all, so any household still solvent at the end can
    always clear a target by picking a late enough date. Spending above income with no
    pot is the case where no date works.
    """
    poor = _plan(salary="2000", spend="3000", equity="1000")
    r = solve_retirement(
        poor, person_ids=[1], residual_monthly=Decimal(0), probability=0.90, n_runs=100
    )
    assert not r.converged
    assert r.retire_date is None


def test_a_household_that_can_retire_today_gets_month_zero() -> None:
    """Clearing the target at once is an answer, not a failure to converge."""
    rich = _plan(equity="5000000")
    r = solve_retirement(
        rich, person_ids=[1], residual_monthly=Decimal(0), probability=0.5, n_runs=50
    )
    assert r.converged
    assert r.retire_date == rich.start


def test_a_certain_target_returns_the_earliest_month_that_reaches_it() -> None:
    """At p = 1.0 every later month ties at the target; the earliest one is the answer.

    A tie used to move the low end up, so the solve walked to the horizon's last month.
    """
    plan = _plan()
    r = solve_retirement(
        plan, person_ids=[1], residual_monthly=Decimal(0), probability=1.0, n_runs=50
    )
    assert r.converged
    assert r.retire_date is not None
    month = (r.retire_date.year - plan.start.year) * 12 + r.retire_date.month - plan.start.month
    earlier = retirement_success(
        plan, at_month=month - 1, person_ids=[1], residual_monthly=Decimal(0), n_runs=50
    )
    assert earlier.achieved is not None
    assert earlier.achieved < 1.0


def _month_of(plan: PlanInput, d: date) -> int:
    return projection_months(plan).index(d)


def test_retirement_success_reports_the_month_it_was_asked_about() -> None:
    """Month 0 is today; the last month a milestone fits is accepted as asked."""
    plan = _plan()
    months = projection_months(plan)
    first = retirement_success(
        plan, at_month=0, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    assert first.retire_date == plan.start
    assert first.converged is True
    last = retirement_success(
        plan, at_month=len(months) - 2, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    assert last.retire_date == months[-2]


@pytest.mark.parametrize("at_month", [-1, 12, 13])
def test_retirement_success_refuses_a_month_outside_the_plan(at_month: int) -> None:
    """The one-year plan places a milestone in months 0 to 11; month 12 is its end balance."""
    plan = _one_year_plan()
    assert len(projection_months(plan)) == 13
    with pytest.raises(ValueError, match=r"^retirement month .* window 0 to 11$"):
        retirement_success(
            plan, at_month=at_month, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
        )


def test_a_single_run_retirement_is_the_deterministic_projection() -> None:
    """With one run there is no Monte Carlo: the fixed returns, and run 0's FI date."""
    plan = _plan()
    at = retirement_success(
        plan, at_month=60, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    alone = project(retire_at(plan, 60, person_ids=[1], residual_monthly=Decimal(0)))
    assert at.fi_date == alone.fire.fi_dates[0]
    assert at.achieved == alone.success_probability()
    solved = solve_retirement(
        plan, probability=1.0, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    assert solved.retire_date is not None
    at_solution = project(
        retire_at(
            plan, _month_of(plan, solved.retire_date), person_ids=[1], residual_monthly=Decimal(0)
        )
    )
    assert solved.fi_date == at_solution.fire.fi_dates[0]


def test_a_seeded_retirement_is_the_seeded_monte_carlo() -> None:
    """Both modes report the success of `n_runs` seeded runs at the date.

    The FI date is the retired plan's expected path, the one a printed report shows.
    """
    plan = _plan()
    at = retirement_success(
        plan, at_month=180, n_runs=40, seed=3, person_ids=[1], residual_monthly=Decimal(0)
    )
    runs = project(
        retire_at(plan, 180, person_ids=[1], residual_monthly=Decimal(0)), n_runs=40, seed=3
    )
    success = runs.success_probability()
    assert at.achieved == success
    assert 0.0 < success < 1.0  # a month where the runs disagree, so the seed matters
    expected = project(retire_at(plan, 180, person_ids=[1], residual_monthly=Decimal(0)))
    assert at.fi_date == expected.fire.fi_dates[0]
    assert at.fi_date != runs.fire.fi_dates[0]  # run 0 is one random path, not this one
    solved = solve_retirement(
        plan, probability=0.5, n_runs=40, seed=3, person_ids=[1], residual_monthly=Decimal(0)
    )
    assert solved.retire_date is not None
    month = _month_of(plan, solved.retire_date)
    runs = project(
        retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(0)), n_runs=40, seed=3
    )
    assert solved.achieved == runs.success_probability()
    expected = project(retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(0)))
    assert solved.fi_date == expected.fire.fi_dates[0]


@pytest.mark.parametrize("stored", [date(2030, 1, 1), date(2036, 3, 1)])
def test_a_stored_retire_leaves_no_income_to_cut(stored: date) -> None:
    """Retiring after a stored Retire revives none of the stopped salary as residual.

    The engine stops it at runtime, in the solver as in a report.
    """
    plan = _plan()
    retire = Milestone(
        id=9,
        household_id=1,
        label="Retire",
        on_date=stored,
        params=Retire(person_id=1),
    )
    plan = replace(plan, milestones=[retire])
    month = _month_of(plan, date(2036, 3, 1))
    assert retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(1000)) == plan
    later = retire_at(plan, month - 1, person_ids=[1], residual_monthly=Decimal(1000))
    # A month before the stored stop there is still a salary to cut.
    assert (later == plan) is (stored < date(2036, 3, 1))


def _with_stored_retire(timing: str) -> tuple[PlanInput, int]:
    """`_plan()` with a stored Retire for person 1 in January 2036, and that month's index.

    By date or by age: person 1 was born in January 1990, so 46 is the same month.
    """
    plan = _plan()
    stored = Milestone(id=9, household_id=1, label="Retire", params=Retire(person_id=1))
    if timing == "age":
        stored = stored.model_copy(update={"age_person_id": 1, "age_years": 46})
    else:
        stored = stored.model_copy(update={"on_date": date(2036, 1, 1)})
    plan = replace(plan, milestones=[stored])
    return plan, _month_of(plan, date(2036, 1, 1))


@pytest.mark.parametrize("timing", ["date", "age"])
@pytest.mark.parametrize("gap", [1, 2, 3])
def test_a_later_stored_retire_ends_the_residual(timing: str, gap: int) -> None:
    """A stored Retire after the retirement month ends the residual too, at every gap.

    The residual (3000) is less than the salary (5000) it replaces until the stored stop,
    so retiring earlier must end poorer than the plan, never richer.
    """
    plan, stop = _with_stored_retire(timing)
    retired = retire_at(plan, stop - gap, person_ids=[1], residual_monthly=Decimal(3000))
    assert project(retired).net_worth[0, -1] < project(plan).net_worth[0, -1]


@pytest.mark.parametrize("timing", ["date", "age"])
def test_success_never_falls_as_retirement_nears_a_stored_retire(timing: str) -> None:
    """Retiring later is never worse, also across the month of a stored Retire."""
    plan, stop = _with_stored_retire(timing)
    odds = [
        retirement_success(
            plan,
            at_month=month,
            n_runs=50,
            seed=1,
            person_ids=[1],
            residual_monthly=Decimal(3000),
        ).achieved
        or 0.0
        for month in range(stop - 3, stop + 2)
    ]
    assert odds == sorted(odds)


def test_retirement_solves_apply_the_tax_overrides() -> None:
    """A heavier Box 3 pushes the solved date back and the FI date at a fixed date out."""
    plan = _plan()
    taxed = solve_retirement(
        plan,
        probability=1.0,
        n_runs=1,
        tax_overrides=_HEAVY_TAX,
        person_ids=[1],
        residual_monthly=Decimal(0),
    )
    plain = solve_retirement(
        plan, probability=1.0, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    assert taxed.retire_date is not None
    assert plain.retire_date is not None
    assert taxed.retire_date > plain.retire_date
    taxed_at = retirement_success(
        plan,
        at_month=120,
        n_runs=1,
        tax_overrides=_HEAVY_TAX,
        person_ids=[1],
        residual_monthly=Decimal(0),
    )
    plain_at = retirement_success(
        plan, at_month=120, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    # Untaxed, retiring in 2036 reaches FI; at twice the Box 3 rate it never does.
    assert plain_at.fi_date is not None
    assert taxed_at.fi_date is None


def test_an_unreachable_target_reports_false_not_just_falsy() -> None:
    """`converged` is a bool in the API response, so None would serialise as null."""
    poor = _plan(salary="2000", spend="3000", equity="1000")
    r = solve_retirement(
        poor, probability=0.90, n_runs=1, person_ids=[1], residual_monthly=Decimal(0)
    )
    assert r.converged is False


def test_retire_at_dates_follow_a_mid_year_start() -> None:
    """Month 4 from a July start is November; its continuation starts in December."""
    plan = replace(_plan(), start=date(2026, 7, 1))
    out = retire_at(plan, 4, person_ids=[1], residual_monthly=Decimal(0))
    flows = {f.id: f for f in out.cash_flows}
    assert flows[1].end_date == date(2026, 11, 1)
    added = [m for m in out.milestones if m not in plan.milestones]
    assert [m.on_date for m in added] == [date(2026, 11, 1)]
    assert isinstance(added[0].params, IncomeChange)
    assert flows[added[0].params.cash_flow_id].start_date == date(2026, 12, 1)


def test_retire_at_ids_never_collide_with_stored_ones() -> None:
    """The synthetic flows and milestones exist only in the candidate: their ids are negative."""
    plan = _plan()
    other = plan.cash_flows[0].model_copy(update={"id": 9})
    plan = replace(plan, cash_flows=[*plan.cash_flows, other])
    out = retire_at(plan, 60, person_ids=[1], residual_monthly=Decimal(0))
    added = [m for m in out.milestones if m not in plan.milestones]
    assert sorted(m.id for m in added) == [-2, -1]


def test_the_residual_splits_over_running_flows_and_later_ones_stay_untouched() -> None:
    """Only income running before the retirement month is retired and shares the residual.

    A job that ended earlier must not dilute the share, a job whose last month is the
    retirement month still runs then and does, and the person's own AOW, starting in or
    after the retirement month, neither ends nor starts early (issue 86).
    """
    retire_month = date(2027, 1, 1)  # month 12 of a plan starting in January 2026
    salary = _plan().cash_flows[0]
    old_job = salary.model_copy(update={"id": 7, "label": "old job", "end_date": date(2026, 6, 1)})
    aow_now = salary.model_copy(
        update={
            "id": 8,
            "label": "AOW",
            "amount_monthly": Decimal(1500),
            "start_date": retire_month,
        }
    )
    aow_later = aow_now.model_copy(update={"id": 9, "start_date": date(2040, 1, 1)})
    last_job = salary.model_copy(update={"id": 10, "label": "last job", "end_date": retire_month})
    flows = [*_plan().cash_flows, old_job, aow_now, aow_later, last_job]
    plan = replace(_plan(), cash_flows=flows)
    out = retire_at(_no_inflation(plan), 12, person_ids=[1], residual_monthly=Decimal(1000))
    changes = [m.params for m in out.milestones if isinstance(m.params, IncomeChange)]
    assert [c.new_amount_monthly for c in changes] == [Decimal(500), Decimal(500)]
    assert {aow_now, aow_later, old_job} <= set(out.cash_flows)


@pytest.mark.parametrize("starts", [date(2026, 12, 15), date(2027, 1, 15)])
def test_retire_at_leaves_income_that_first_pays_in_or_after_its_month(starts: date) -> None:
    """A mid-month start first pays on the next 1st, so its first payment month is what counts."""
    aow = (
        _plan()
        .cash_flows[0]
        .model_copy(
            update={"id": 8, "label": "AOW", "amount_monthly": Decimal(1500), "start_date": starts}
        )
    )
    plan = replace(_plan(), cash_flows=[*_plan().cash_flows, aow])
    out = retire_at(plan, 12, person_ids=[1], residual_monthly=Decimal(0))
    assert aow in out.cash_flows


@pytest.mark.parametrize("at_month", [-1, 10_000])
def test_retirement_success_refuses_a_month_outside_the_window(at_month: int) -> None:
    """A date outside the projection is an error, not a clamped answer (issue 86)."""
    with pytest.raises(ValueError, match="window"):
        retirement_success(
            _plan(), at_month=at_month, person_ids=[1], residual_monthly=Decimal(0), n_runs=1
        )


def test_the_retirement_solvers_refuse_an_unknown_person() -> None:
    """A person id the plan does not have used to leave the plan unchanged (issue 86)."""
    with pytest.raises(ValueError, match="99"):
        retirement_success(
            _plan(), at_month=12, person_ids=[99], residual_monthly=Decimal(0), n_runs=1
        )
    with pytest.raises(ValueError, match="99"):
        solve_retirement(
            _plan(), person_ids=[99], residual_monthly=Decimal(0), probability=0.5, n_runs=1
        )


@pytest.mark.parametrize("month", [1, 120])
def test_a_residual_is_quoted_in_todays_euros(month: int) -> None:
    """Half of today's salary as residual pays half the salary of the month after.

    The "% of salary" the panel offers, in real terms, for an inflation-linked salary.
    """
    plan = _plan()  # salary 5000, inflation-linked, 2 % inflation
    retired = retire_at(plan, month, person_ids=[1], residual_monthly=Decimal(2500))
    income = project(retired).flow_totals["income"]
    salary = project(plan).flow_totals["income"]
    # Index 0 is the opening position, so calc month `month + 1` is index `month + 2`.
    # To the cent: the quoted amount is rounded to cents in the retirement month's euros.
    assert income[month + 2] == pytest.approx(salary[month + 2] / 2, abs=0.01)


def _level(plan: PlanInput, month: int) -> Decimal:
    """The engine's price level at calc month `month`, as `retire_at` reads it."""
    return Decimal((1.0 + monthly_inflation_rate(plan.assumptions)) ** month)


@pytest.mark.parametrize(("indexed", "fixed"), [("0", "5000"), ("4000", "1000"), ("5000", "0")])
def test_a_residual_is_todays_euros_when_you_stop(indexed: str, fixed: str) -> None:
    """Over any mix of indexed and fixed income, the residual is today's euros when you stop.

    An indexed share keeps growing from there and a fixed one stays flat, as each income
    would.
    """
    base = _plan()
    salary = base.cash_flows[0]
    flows = [
        salary.model_copy(update={"amount_monthly": Decimal(indexed)}),
        salary.model_copy(
            update={"id": 9, "amount_monthly": Decimal(fixed), "inflation_linked": False}
        ),
        base.cash_flows[1],
    ]
    plan = replace(base, cash_flows=[f for f in flows if f.amount_monthly > 0])
    out = retire_at(plan, 120, person_ids=[1], residual_monthly=Decimal(2500))
    quoted = sum(
        m.params.new_amount_monthly for m in out.milestones if isinstance(m.params, IncomeChange)
    )
    assert quoted == pytest.approx(Decimal(2500) * _level(plan, 120), abs=Decimal("0.02"))


def test_a_salary_share_counts_only_the_income_that_stops() -> None:
    """Half of the salary is half of what stops, not of an AOW that starts later."""
    base = _plan()
    salary = base.cash_flows[0]
    aow = salary.model_copy(
        update={"id": 9, "amount_monthly": Decimal(1500), "start_date": date(2050, 1, 1)}
    )
    plan = replace(base, cash_flows=[*base.cash_flows, aow])
    out = retire_at(
        plan, 120, person_ids=[1], residual_monthly=Decimal(0), residual_share=Decimal("0.5")
    )
    changes = [m.params for m in out.milestones if isinstance(m.params, IncomeChange)]
    assert [c.new_amount_monthly for c in changes] == [
        (Decimal(2500) * _level(plan, 120)).quantize(Decimal("0.01"))
    ]


def _salary_change(on: date, amount: str) -> Milestone:
    return Milestone(
        id=8,
        household_id=1,
        label="change",
        on_date=on,
        params=IncomeChange(cash_flow_id=1, new_amount_monthly=Decimal(amount)),
    )


@pytest.mark.parametrize(
    ("linked", "changes"),
    [
        (False, []),
        (True, []),
        (True, [_salary_change(date(2028, 1, 1), "8000")]),
        (False, [_salary_change(date(2028, 1, 1), "8000")]),
        (True, [_salary_change(date(2030, 1, 1), "0")]),
    ],
    ids=["fixed", "linked", "raise-linked", "raise-fixed", "cut-to-zero"],
)
def test_a_share_pays_that_share_of_what_the_plan_pays(
    linked: bool,  # noqa: FBT001  # a parametrize column
    changes: list[Milestone],
) -> None:
    """Half of the salary is half of what the plan itself pays the month after stopping.

    Read from the engine's own flow state, so a stored raise or cut before retiring
    counts, and a fixed salary is not inflated a second time.
    """
    base = _plan()
    salary = base.cash_flows[0].model_copy(update={"inflation_linked": linked})
    plan = replace(base, cash_flows=[salary, *base.cash_flows[1:]], milestones=changes)
    month = 120
    retired = retire_at(
        plan, month, person_ids=[1], residual_monthly=Decimal(0), residual_share=Decimal("0.5")
    )
    paid = project(retired).flow_totals["income"][month + 2]
    planned = project(plan).flow_totals["income"][month + 2]
    assert paid == pytest.approx(planned / 2, abs=0.01)


@pytest.mark.parametrize(("residual", "share"), [("1000", None), ("0", "0.5")])
def test_retiring_during_a_sabbatical_stops_the_salary_for_good(
    residual: str, share: str | None
) -> None:
    """A salary cut to 0 that resumes later is still the person's income to stop.

    Nothing pays when they stop, so a share of it is 0 and an amount still pays in full;
    the resumed salary never comes back either way.
    """
    sabbatical = _salary_change(date(2030, 1, 1), "0")
    back = _salary_change(date(2040, 1, 1), "5000").model_copy(update={"id": 9})
    plan = replace(_plan(), milestones=[sabbatical, back])
    month = 120
    retired = retire_at(
        plan,
        month,
        person_ids=[1],
        residual_monthly=Decimal(residual),
        residual_share=None if share is None else Decimal(share),
    )
    income = project(retired).flow_totals["income"]
    # Index 0 is the opening position, so calc month k is index k + 1.
    for k in (month + 1, _month_of(plan, date(2045, 1, 1))):
        assert income[k + 1] == pytest.approx(float(Decimal(residual) * _level(plan, k)), abs=0.02)
