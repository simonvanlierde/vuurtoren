"""The jaarruimte (Wet IB 2001 art. 3.127) and the Box 1 deduction of lijfrente premiums."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import numpy as np
import pytest

import vuurtoren.engine.milestones
from vuurtoren.domain import (
    Account,
    AccountKind,
    Assumptions,
    CashFlow,
    CashFlowKind,
    ChangeTaxResidence,
    Milestone,
    PlanInput,
)
from vuurtoren.engine import Projection, project
from vuurtoren.tax.at.config import ATTaxConfig
from vuurtoren.tax.at.regime import ATTaxRegime
from vuurtoren.tax.config import defaults_for
from vuurtoren.tax.nl.box1 import box1_tax_array, gross_from_net_array
from vuurtoren.tax.nl.config import NLTaxConfig
from vuurtoren.tax.nl.explanation import NLTaxExplanation
from vuurtoren.tax.nl.regime import NLTaxRegime

from .test_engine import simple_plan

CFG_2026 = defaults_for("NL", 2026, expect=NLTaxConfig)
CFG_2027 = defaults_for("NL", 2027, expect=NLTaxConfig)
AOW = date(2057, 4, 1)  # far off: a person born in 1990


def _gross(net: float, cfg: NLTaxConfig) -> float:
    """The gross wage whose take-home pay is `net`, as the regime grosses it up."""
    return float(gross_from_net_array(np.array([net]), aow_share=0.0, cfg=cfg)[0])


def _room(gross: float, *, year: int = 2026, cfg: NLTaxConfig = CFG_2026, aow: date = AOW) -> float:
    net = gross - float(
        box1_tax_array(np.array([gross]), labour_income=np.array([gross]), aow_share=0.0, cfg=cfg)[
            0
        ]
    )
    room = NLTaxRegime().contribution_room(
        prior_income=np.array([net]),
        owner_state_pension_date=aow,
        year=year,
        cfg=cfg,
        prior_cfg=cfg,
    )
    return float(room[0])


@pytest.mark.parametrize(
    ("gross", "year", "cfg", "expected"),
    [
        # 30% x (70,000 - 19,172): the worked example with no pension accrual.
        (70_000.0, 2026, CFG_2026, 15_248.40),
        # Income above the 137,800 cap: the 2026 maximum, 30% x 118,628.
        (200_000.0, 2026, CFG_2026, 35_588.40),
        # Below the AOW-franchise there is no room at all.
        (15_000.0, 2026, CFG_2026, 0.0),
        # 2027: the cap stays frozen at 137,800 and the franchise rises to 19,892.
        (200_000.0, 2027, CFG_2027, 35_372.40),
    ],
)
def test_jaarruimte_is_30_percent_of_the_capped_income_above_the_franchise(
    gross: float, year: int, cfg: NLTaxConfig, expected: float
) -> None:
    """Art. 3.127 lid 1 and 3, against the published 2026 and provisional 2027 maxima."""
    assert _room(gross, year=year, cfg=cfg) == pytest.approx(expected, abs=0.5)


def test_jaarruimte_ends_five_years_past_aow_age() -> None:
    """Art. 3.127 lid 1: only someone not yet five years past AOW age on 1 January."""
    aow = date(2021, 3, 1)
    assert _room(70_000.0, aow=aow) > 0.0  # 2026-03-01 is five years past: not yet on 1 Jan
    assert _room(70_000.0, year=2027, cfg=CFG_2027, aow=aow) == 0.0


def _relief(contributed: float, *, net_income: float, withdrawn: float = 0.0, room: float) -> float:
    out = NLTaxRegime().contribution_relief(
        np.array([contributed]),
        treatment="nl.box1_pension",
        owner_person_id=1,
        room=np.array([room]),
        withdrawn=np.array([withdrawn]),
        owner_income=np.array([net_income]),
        owner_state_pension_date=AOW,
        year=2026,
        cfg=CFG_2026,
    )
    return float(out[0][0])


def _tax(gross: float, labour: float) -> float:
    return float(
        box1_tax_array(
            np.array([gross]), labour_income=np.array([labour]), aow_share=0.0, cfg=CFG_2026
        )[0]
    )


def test_a_premium_inside_the_room_saves_the_tax_on_it() -> None:
    """The relief is the tax on the income with the premium, less the tax without it."""
    gross = _gross(48_000.0, CFG_2026)
    relief = _relief(6_000.0, net_income=48_000.0, room=20_000.0)
    assert relief == pytest.approx(_tax(gross, gross) - _tax(gross - 6_000.0, gross), abs=0.02)
    assert 6_000.0 * 0.3 < relief < 6_000.0 * 0.5


def test_a_premium_above_the_room_is_deducted_only_up_to_it() -> None:
    """What exceeds the jaarruimte is not deductible."""
    inside = _relief(10_000.0, net_income=48_000.0, room=10_000.0)
    above = _relief(36_000.0, net_income=48_000.0, room=10_000.0)
    assert above == pytest.approx(inside)


def test_the_relief_and_the_payout_tax_sum_to_the_tax_on_the_net_income() -> None:
    """Paid in and drawn in one year: T(G + W - D) - T(G), however it is split."""
    gross = _gross(30_000.0, CFG_2026)
    withdrawn = 20_000.0
    payout_tax = float(
        NLTaxRegime().withdrawal_tax(
            np.array([withdrawn]),
            treatment="nl.box1_pension",
            realized_gain=np.zeros(1),
            owner_person_id=1,
            owner_income=np.array([30_000.0]),
            owner_state_pension_date=AOW,
            year=2026,
            cfg=CFG_2026,
        )[0]
    )
    relief = _relief(5_000.0, net_income=30_000.0, withdrawn=withdrawn, room=20_000.0)
    expected = _tax(gross + withdrawn - 5_000.0, gross) - _tax(gross, gross)
    assert payout_tax - relief == pytest.approx(expected, abs=0.05)


@pytest.mark.parametrize("treatment", ["nl.box3_investment", "nl.box3_bank"])
def test_a_deposit_outside_the_lijfrente_deducts_nothing(treatment: str) -> None:
    """Only a lijfrente premium is an uitgave voor inkomensvoorziening."""
    out = NLTaxRegime().contribution_relief(
        np.array([5_000.0]),
        treatment=treatment,
        owner_person_id=1,
        room=np.array([20_000.0]),
        withdrawn=np.zeros(1),
        owner_income=np.array([48_000.0]),
        owner_state_pension_date=AOW,
        year=2026,
        cfg=CFG_2026,
    )
    assert out[0][0] == 0.0


def test_austria_gives_no_room_and_no_relief() -> None:
    """Austria pays pensions from taxed income: the seam answers zero."""
    cfg = defaults_for("AT", 2026, expect=ATTaxConfig)
    at = ATTaxRegime()
    room = at.contribution_room(
        prior_income=np.array([48_000.0]),
        owner_state_pension_date=AOW,
        year=2026,
        cfg=cfg,
        prior_cfg=cfg,
    )
    relief, _ = at.contribution_relief(
        np.array([5_000.0]),
        treatment="at.pension",
        owner_person_id=1,
        room=np.array([20_000.0]),
        withdrawn=np.zeros(1),
        owner_income=np.array([48_000.0]),
        owner_state_pension_date=AOW,
        year=2026,
        cfg=cfg,
    )
    assert room[0] == 0.0
    assert relief[0] == 0.0


def _lijfrente_plan(monthly: float, *, salary_until: date | None = None) -> PlanInput:
    accounts = [
        *simple_plan().accounts,
        Account(
            id=3,
            household_id=1,
            owner_person_id=1,
            name="Lijfrente",
            kind=AccountKind.PENSION,
            tax_treatment="nl.box1_pension",
            manual_value=Decimal(0),
            return_assumption=0.0,
        ),
    ]
    flows = [
        CashFlow(
            id=1,
            household_id=1,
            owner_person_id=1,
            label="salary",
            amount_monthly=Decimal(4000),
            kind=CashFlowKind.INCOME,
            inflation_linked=False,
            end_date=salary_until,
        ),
        CashFlow(
            id=2,
            household_id=1,
            label="lijfrente",
            amount_monthly=Decimal(str(monthly)),
            kind=CashFlowKind.CONTRIBUTION,
            target_account_id=3,
            inflation_linked=False,
        ),
    ]
    return simple_plan(accounts=accounts, cash_flows=flows)


def test_the_engine_refunds_the_tax_on_a_premium_inside_the_room() -> None:
    """The December true-up pays the relief into cash and reports the room."""
    p = project(_lijfrente_plan(500.0))
    # The year before the projection is unknown, so 2026 reads its own income.
    room = p.contribution_room[1][0, 0]
    assert room == pytest.approx(_room(_gross(48_000.0, CFG_2026)), abs=1)
    relief = p.tax_paid["contribution_relief"][0, 0]
    assert relief == pytest.approx(_relief(6_000.0, net_income=48_000.0, room=room), abs=0.05)
    assert relief > 0.0

    # Cash, unswept: the premium went out, the relief came back in December, and Box 3
    # no longer taxes the premium.
    def cash(monthly: float) -> tuple[float, float]:
        plan = _lijfrente_plan(monthly)
        q = project(replace(plan, assumptions=Assumptions(cash_buffer_mode="off")))
        return q.account_balances[1][0, 12], q.tax_paid["investment_tax"][0, 0]

    (paid, box3), (unpaid, box3_unpaid) = cash(500.0), cash(0.0)
    assert paid == pytest.approx(unpaid - 6_000.0 + relief + box3_unpaid - box3, abs=0.05)


def test_the_engine_deducts_a_premium_only_up_to_the_room() -> None:
    """A premium above the room saves only the tax on the room."""
    inside = project(_lijfrente_plan(500.0)).tax_paid["contribution_relief"][0, 0]
    above = project(_lijfrente_plan(4000.0))
    room = above.contribution_room[1][0, 0]
    assert 12 * 4000 > room > 0.0
    capped = _relief(48_000.0, net_income=48_000.0, room=room)
    assert above.tax_paid["contribution_relief"][0, 0] == pytest.approx(capped, abs=0.05)
    assert above.tax_paid["contribution_relief"][0, 0] > inside


def test_the_room_reads_the_year_before() -> None:
    """Room in the year after the salary stops still comes from the last working year."""
    p = project(_lijfrente_plan(500.0, salary_until=date(2026, 12, 31)))
    assert p.contribution_room[1][0, 1] > 10_000.0  # 2027, from 2026's salary
    assert p.contribution_room[1][0, 2] == 0.0  # 2028, from a 2027 without income


def _room_from(net: float, *, year: int, prior_cfg: NLTaxConfig) -> float:
    """30% of the capped gross above `year`'s franchise, grossed up on the prior year's schedule."""
    cfg = defaults_for("NL", year, expect=NLTaxConfig)
    gross = min(_gross(net, prior_cfg), float(cfg.jaarruimte_income_cap))
    return round(0.3 * max(gross - float(cfg.jaarruimte_franchise), 0.0), 2)


def test_the_second_year_grosses_up_last_years_pay_on_last_years_schedule() -> None:
    """2027's room reads 2026's take-home through the 2026 schedule, the 2027 franchise."""
    p = project(_lijfrente_plan(500.0))
    expected = _room_from(48_000.0, year=2027, prior_cfg=CFG_2026)
    assert p.contribution_room[1][0, 1] == pytest.approx(expected, abs=0.5)


@pytest.mark.parametrize("start", [date(2026, 7, 1), date(2026, 12, 1)])
def test_a_mid_year_start_annualises_the_first_years_income(start: date) -> None:
    """The months before the start are unknown, so the first year counts as twelve.

    Both the first year's own room and the second year's, which reads the first as its
    year before, see a whole year's salary rather than the few months simulated.
    """
    plan = replace(_lijfrente_plan(500.0), start=start)
    p = project(plan)
    assert p.contribution_room[1][0, 0] == pytest.approx(_room(_gross(48_000.0, CFG_2026)), abs=1)
    expected = _room_from(48_000.0, year=2027, prior_cfg=CFG_2026)
    assert p.contribution_room[1][0, 1] == pytest.approx(expected, abs=1)
    assert p.tax_paid["contribution_relief"][0, 0] > 0.0


def test_a_move_abroad_settles_the_dutch_months_premiums() -> None:
    """NL to AT in July: the Dutch months' premiums are deducted at the move, not lost."""
    move = Milestone(
        id=1,
        household_id=1,
        label="to Vienna",
        on_date=date(2026, 7, 1),
        params=ChangeTaxResidence(
            country="AT", retag={1: "at.bank", 2: "at.investment", 3: "at.pension"}
        ),
    )
    plan = replace(_lijfrente_plan(500.0), milestones=[move])
    p = project(plan)
    relief = p.tax_paid["contribution_relief"][0, 0]
    # January to July: the move month's flows run before the move, so seven of each,
    # priced on the income so far.
    assert relief == pytest.approx(
        _relief(3_500.0, net_income=28_000.0, room=p.contribution_room[1][0, 0]), abs=0.05
    )
    assert relief > 0.0


def test_the_explanation_shows_the_premium_deduction() -> None:
    """The year's relief total comes with its own Box 1 calculation."""
    recorder = NLTaxExplanation(2026)
    project(_lijfrente_plan(500.0), regime=recorder)
    (calc,) = [c for c in recorder.calculations if "lijfrentepremie" in c.label]
    assert calc.person_id == 1
    values = {step.rule: Decimal(step.value) for step in calc.steps}
    assert values["Ingelegde lijfrentepremie"] == Decimal("6000.00")
    assert values["Belastingvoordeel van de aftrek"] > 0


def test_a_last_year_that_ends_before_december_still_has_its_room() -> None:
    """A plan ending in June settles its last year at its last month."""
    plan = _lijfrente_plan(500.0)
    plan = replace(
        plan,
        household=plan.household.model_copy(update={"life_expectancy_age": 40}),
        people=[plan.people[0].model_copy(update={"birth_date": date(1990, 6, 1)})],
    )
    p = project(plan)
    assert p.contribution_room[1][0, -1] > 10_000.0
    assert p.tax_paid["contribution_relief"][0, -1] > 0.0


def _moves(*moves: tuple[date, str]) -> list[Milestone]:
    retag = {
        "AT": {1: "at.bank", 2: "at.investment", 3: "at.pension"},
        "NL": {1: "nl.box3_bank", 2: "nl.box3_investment", 3: "nl.box1_pension"},
    }
    return [
        Milestone(
            id=i,
            household_id=1,
            label=f"to {country}",
            on_date=on,
            params=ChangeTaxResidence(country=country, retag=retag[country]),
        )
        for i, (on, country) in enumerate(moves, start=1)
    ]


def _recorded(
    plan: PlanInput, monkeypatch: pytest.MonkeyPatch
) -> tuple[NLTaxExplanation, Projection]:
    """Run `plan` with one recorder standing in for NL, before and after every move."""
    recorder = NLTaxExplanation(2026)
    real = vuurtoren.engine.milestones.regime_for
    monkeypatch.setattr(
        vuurtoren.engine.milestones, "regime_for", lambda c: recorder if c == "NL" else real(c)
    )
    return recorder, project(plan, regime=recorder)


@pytest.mark.parametrize("year", [2026, 2027])
@pytest.mark.parametrize(
    "moves",
    [((4, "AT"), (9, "NL")), ((6, "NL"),), ((1, "NL"),)],
    ids=["nl-at-nl", "nl-nl-june", "nl-nl-january"],
)
def test_a_year_settled_more_than_once_saves_what_one_settlement_does(
    moves: tuple[tuple[int, str], ...], year: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move abroad and back, or a move to where you already live, changes nothing.

    Each settlement prices the year's premiums so far and pays or charges back the change
    in relief, so the year's relief is the last settlement's price and an early settlement
    cannot spend the room at a low price.
    """
    dated = tuple((date(year, month, 1), country) for month, country in moves)
    plan = replace(_lijfrente_plan(4000.0), milestones=_moves(*dated))
    yi = year - 2026
    recorder = NLTaxExplanation(year)
    real = vuurtoren.engine.milestones.regime_for
    monkeypatch.setattr(
        vuurtoren.engine.milestones, "regime_for", lambda c: recorder if c == "NL" else real(c)
    )
    p = project(plan, regime=recorder)
    single = project(_lijfrente_plan(4000.0))
    relief = p.tax_paid["contribution_relief"][0, yi]
    assert relief == pytest.approx(single.tax_paid["contribution_relief"][0, yi], abs=0.005)
    room = p.contribution_room[1][0, yi]
    (calc,) = [c for c in recorder.calculations if "lijfrentepremie" in c.label]
    values = {step.rule: float(step.value) for step in calc.steps}
    assert values["Jaarruimte (uit het inkomen van vorig jaar)"] == pytest.approx(room, abs=0.005)
    assert values["Aftrekbare premie, tot de jaarruimte"] == pytest.approx(room, abs=0.005)
    assert values["Belastingvoordeel van de aftrek"] == pytest.approx(relief, abs=0.005)


def _net_of(gross: float, cfg: NLTaxConfig) -> float:
    tax = box1_tax_array(
        np.array([gross]), labour_income=np.array([gross]), aow_share=0.0, cfg=cfg
    )[0]
    return gross - float(tax)


def test_the_80k_household_keeps_its_room_and_relief() -> None:
    """A January start at EUR 80,000 gross with EUR 500 a month, checked by hand."""
    monthly = round(_net_of(80_000.0, CFG_2026) / 12, 2)
    plan = _lijfrente_plan(500.0)
    salary = plan.cash_flows[0].model_copy(update={"amount_monthly": Decimal(str(monthly))})
    p = project(replace(plan, cash_flows=[salary, plan.cash_flows[1]]))
    room, relief = p.contribution_room[1][0], p.tax_paid["contribution_relief"][0]
    assert (room[0], relief[0]) == pytest.approx((18_248.40, 2_724.52), abs=0.5)
    assert (room[1], relief[1]) == pytest.approx((18_032.40, 2_661.60), abs=0.5)


def test_the_first_year_scales_payouts_like_the_income_they_stack_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A July start: the payouts so far count double, as the salary so far does."""
    seen: list[tuple[float, float]] = []
    payouts: list[float] = []
    real_relief = NLTaxRegime.contribution_relief
    real_tax = NLTaxRegime.withdrawal_tax

    def relief(self: NLTaxRegime, contributed: np.ndarray, **kw: object) -> object:
        if kw["year"] == 2026:
            seen.append((float(kw["withdrawn"][0]), float(kw["owner_income"][0])))  # ty: ignore[not-subscriptable]
        return real_relief(self, contributed, **kw)  # ty: ignore[invalid-argument-type]

    def tax(self: NLTaxRegime, amount: np.ndarray, **kw: object) -> np.ndarray:
        if kw["year"] == 2026:
            payouts.append(float(amount[0]))
        return real_tax(self, amount, **kw)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(NLTaxRegime, "contribution_relief", relief)
    monkeypatch.setattr(NLTaxRegime, "withdrawal_tax", tax)
    plan = _lijfrente_plan(500.0)
    lijfrente = plan.accounts[2].model_copy(
        update={"manual_value": Decimal(400_000), "liquid_from": date(2020, 1, 1)}
    )
    spending = CashFlow(
        id=3,
        household_id=1,
        label="living",
        amount_monthly=Decimal(9000),
        kind=CashFlowKind.EXPENSE,
        inflation_linked=False,
    )
    plan = replace(
        plan,
        start=date(2026, 7, 1),
        accounts=[*plan.accounts[:2], lijfrente],
        cash_flows=[*plan.cash_flows, spending],
        assumptions=Assumptions(pension_draw="first"),
    )
    project(plan)
    withdrawn, income = seen[-1]
    assert payouts[-1] > 0.0
    assert withdrawn == pytest.approx(2 * payouts[-1], rel=1e-9)
    assert income == pytest.approx(2 * 6 * 4000.0, rel=1e-9)


def test_a_move_prices_a_premium_on_the_income_so_far_in_any_year() -> None:
    """A March move deducts three premiums against three months' salary, year 1 or 2.

    The first year's income is scaled to a whole year for its room only: pricing the
    relief on it once made a first-year premium save three times what it would a year on.
    """
    for on, yi, cfg in ((date(2026, 3, 1), 0, CFG_2026), (date(2027, 3, 1), 1, CFG_2027)):
        plan = replace(_lijfrente_plan(500.0), milestones=_moves((on, "AT")))
        relief = project(plan).tax_paid["contribution_relief"][0, yi]
        expected, _ = NLTaxRegime().contribution_relief(
            np.array([1_500.0]),
            treatment="nl.box1_pension",
            owner_person_id=1,
            room=np.array([20_000.0]),
            withdrawn=np.zeros(1),
            owner_income=np.array([12_000.0]),
            owner_state_pension_date=AOW,
            year=on.year,
            cfg=cfg,
        )
        assert relief == pytest.approx(float(expected[0]), abs=0.05), on


def _flows_plan(salary: Decimal, premiums: list[CashFlow], **plan: object) -> PlanInput:
    """`_lijfrente_plan` with its salary and premiums replaced."""
    base = _lijfrente_plan(0.0)
    pay = base.cash_flows[0].model_copy(update={"amount_monthly": salary})
    return replace(base, cash_flows=[pay, *premiums], **plan)


def _premium(i: int, monthly: float, start: date, end: date | None = None) -> CashFlow:
    return CashFlow(
        id=10 + i,
        household_id=1,
        label=f"lijfrente {i}",
        amount_monthly=Decimal(str(monthly)),
        kind=CashFlowKind.CONTRIBUTION,
        target_account_id=3,
        inflation_linked=False,
        start_date=start,
        end_date=end,
    )


def _relief_with_and_without(plan: PlanInput, moves: list[Milestone], yi: int) -> tuple:
    moved = project(replace(plan, milestones=moves))
    stayed = project(plan)
    return (
        (moved.tax_paid["contribution_relief"][0, yi], moved.contribution_room[1][0, yi]),
        (stayed.tax_paid["contribution_relief"][0, yi], stayed.contribution_room[1][0, yi]),
    )


def test_december_reprices_a_pool_with_no_new_premiums() -> None:
    """Premiums only before an April move abroad, back in September: still one price."""
    salary = Decimal(str(round(_net_of(80_000.0, CFG_2026) / 12, 2)))
    plan = _flows_plan(salary, [_premium(1, 4000.0, date(2027, 1, 1), date(2027, 3, 31))])
    moves = _moves((date(2027, 4, 1), "AT"), (date(2027, 9, 1), "NL"))
    moved, stayed = _relief_with_and_without(plan, moves, 1)
    assert moved == pytest.approx(stayed, abs=0.005)


@pytest.mark.parametrize(
    "premiums",
    [
        [_premium(1, 10_000.0, date(2026, 3, 1), date(2026, 3, 31))],
        [_premium(1, 1_500.0, date(2026, 3, 1))],
    ],
    ids=["one-premium", "monthly"],
)
def test_a_later_settlement_trues_up_an_earlier_one(premiums: list[CashFlow]) -> None:
    """A March start whose only income lands in March: a July move must not change it.

    Scaling to January lowers the income basis between settlements, so the year's relief
    has to be the last settlement's price, charging back what an earlier one over-granted,
    and its room the last one's.
    """
    plan = _flows_plan(Decimal(0), premiums, start=date(2026, 3, 1))
    bonus = CashFlow(
        id=9,
        household_id=1,
        owner_person_id=1,
        label="one-off",
        amount_monthly=Decimal(41_667),
        kind=CashFlowKind.INCOME,
        inflation_linked=False,
        start_date=date(2026, 3, 1),
        end_date=date(2026, 3, 31),
    )
    plan = replace(plan, cash_flows=[*plan.cash_flows, bonus])
    moved, stayed = _relief_with_and_without(plan, _moves((date(2026, 7, 1), "NL")), 0)
    assert moved == pytest.approx(stayed, abs=0.005)
