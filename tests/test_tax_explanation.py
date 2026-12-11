"""The explanation observes real engine assessments without changing their amounts."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import numpy as np
import pytest

from test_engine import NO_SWEEP, simple_plan
from vuurtoren.domain import Account, AccountKind, CashFlow, CashFlowKind, Person, ScenarioOverrides
from vuurtoren.engine import project
from vuurtoren.tax.config import Unit, resolve_tax_config
from vuurtoren.tax.explanation import TaxCalculation, TaxParameterUsed
from vuurtoren.tax.nl.box1 import box1_steps, box1_tax_array, net_housing_tax_effect_array
from vuurtoren.tax.nl.box3 import box3_tax_array
from vuurtoren.tax.nl.config import NLTaxConfig, defaults_for
from vuurtoren.tax.nl.explanation import NLTaxExplanation
from vuurtoren.tax.nl.regime import BANK, DEBT, INVESTMENT
from vuurtoren.tax.overlay import TreatmentMaps
from vuurtoren.tax.regime import YearState


@pytest.mark.parametrize("partners", [False, True])
@pytest.mark.parametrize("year", [2026, 2028])
def test_recording_keeps_engine_results_and_each_taxpayer(*, partners: bool, year: int) -> None:
    """Actual assessments survive the following hypothetical investment-drag calls."""
    plan = simple_plan(start=date(year, 7, 1), assumptions=NO_SWEEP)
    plan = replace(
        plan,
        household=plan.household.model_copy(update={"fiscal_partners": partners}),
        people=[*plan.people, Person(id=2, household_id=1, name="B", birth_date=date(1991, 1, 1))],
    )
    recorder = NLTaxExplanation(year)
    recorded, baseline = project(plan, regime=recorder), project(plan)
    np.testing.assert_array_equal(recorded.net_worth, baseline.net_worth)
    for key in baseline.tax_paid:
        np.testing.assert_array_equal(recorded.tax_paid[key], baseline.tax_paid[key])
    assert len(recorder.box3) == (1 if partners else 2)
    amount = sum(
        Decimal(step.value)
        for c in recorder.box3
        for step in c.steps
        if step.rule == "Box 3-belasting"
    )
    assert amount == Decimal(str(baseline.tax_paid["investment_tax"][0, 0]))
    for calculation in recorder.calculations:
        for step in calculation.steps:
            assert step.parameters
            assert all(
                p.source.startswith("https://") and p.verified_on for p in step.parameters.values()
            )


def test_pension_explanation_keeps_december_true_up() -> None:
    """An end-year salary and December sale appear in the owner's final payout tax."""
    plan = simple_plan(
        assumptions=replace(NO_SWEEP, cash_buffer_mode="fixed", cash_buffer_fixed=Decimal(5000))
    )
    pension = Account(
        id=3,
        household_id=1,
        owner_person_id=1,
        name="Pension",
        kind=AccountKind.PENSION,
        tax_treatment="nl.box1_pension",
        manual_value=Decimal(100000),
        liquid_from=date(2026, 1, 1),
    )
    plan = replace(
        plan,
        accounts=[plan.accounts[0], pension],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                owner_person_id=1,
                label="Expenses",
                kind=CashFlowKind.EXPENSE,
                amount_monthly=Decimal(4000),
            ),
            CashFlow(
                id=2,
                household_id=1,
                owner_person_id=1,
                label="December income",
                inflation_linked=False,
                kind=CashFlowKind.INCOME,
                amount_monthly=Decimal(20000),
                start_date=date(2026, 12, 1),
                end_date=date(2026, 12, 31),
            ),
        ],
    )
    recorder = NLTaxExplanation(2026)
    recorded = project(plan, regime=recorder)
    assert recorder.payouts
    final = recorder.payouts[1][-1].steps[0]
    assert Decimal(final.value) == Decimal(str(recorded.tax_paid["withdrawal_tax"][0, 0]))
    assert Decimal(recorder.payouts[1][0].steps[0].value) == Decimal(20000)
    baseline = project(plan)
    np.testing.assert_array_equal(recorded.net_worth, baseline.net_worth)


def test_housing_steps_preserve_inputs_and_the_calculated_adjustment() -> None:
    """The report exposes every housing input and the unrounded Hillen share."""
    cfg = defaults_for("NL", 2026, expect=NLTaxConfig)
    woz, interest = np.array([500000.0]), np.array([10000.0])
    steps: dict[str, np.ndarray] = {}
    adjustment = net_housing_tax_effect_array(interest, woz, year=2026, cfg=cfg, steps=steps)
    assert set(steps) == {"woz", "interest", "ewf", "hillen", "housing_adjustment"}
    np.testing.assert_array_equal(steps["woz"], woz)
    np.testing.assert_array_equal(steps["interest"], interest)
    # The sourced 2026 EWF is 0.35%; HRA is 37.56%. These are cent-exact outputs.
    np.testing.assert_array_equal(steps["ewf"], [1750.0])
    np.testing.assert_array_equal(steps["hillen"], [float(cfg.hillen_rate)])
    np.testing.assert_array_equal(steps["housing_adjustment"], adjustment)
    np.testing.assert_array_equal(adjustment, [3098.70])


def test_forfait_explanation_keeps_every_input_and_intermediate() -> None:
    """A report must retain the amounts and each separate forfaitair return."""
    cfg = defaults_for("NL", 2026, expect=NLTaxConfig)
    steps: dict[str, np.ndarray] = {}
    tax = box3_tax_array(
        np.array([100000.0]),
        np.array([200000.0]),
        np.array([20000.0]),
        None,
        year=2026,
        fiscal_partners=False,
        cfg=cfg,
        steps=steps,
    )
    # 2026 sourced rates: 1.28%, 6%, 2.7%; debt threshold 3,800; allowance 59,357.
    income = float(
        (Decimal("12842.6") * Decimal(224443) / Decimal(283800)).quantize(Decimal("0.01"))
    )
    expected = {
        "bank": 100000.0,
        "investments": 200000.0,
        "debt": 20000.0,
        "eligible_debt": 16200.0,
        "grondslag": 283800.0,
        "allowance": 59357.0,
        "bank_return": 1280.0,
        "investment_return": 12000.0,
        "debt_return": 437.4,
        "rendement": 12842.6,
        "aandeel": 224443 / 283800,
        "forfaitair_income": income,
        "taxable": income,
        "tax": round(income * 0.36, 2),
    }
    assert set(steps) == set(expected)
    for key, value in expected.items():
        # Float64 multiplication can differ below one millionth of a cent.
        np.testing.assert_allclose(
            steps[key], np.array([value]), rtol=1e-13, atol=1e-8, strict=True
        )
    np.testing.assert_array_equal(tax, steps["tax"])


@pytest.mark.parametrize(
    ("gain", "income", "used", "taxable", "due", "carry", "partners"),
    [
        (15000.0, 13200.0, 4000.0, 9200.0, 3312.0, 0.0, False),
        (-3000.0, -3000.0, 0.0, 0.0, 0.0, 6500.0, False),
        (5000.0, 1400.0, 1400.0, 0.0, 0.0, 2600.0, True),
    ],
)
def test_wwr_explanation_keeps_losses_and_each_intermediate(
    gain: float,
    income: float,
    used: float,
    taxable: float,
    due: float,
    carry: float,
    *,
    partners: bool,
) -> None:
    """Loss use and loss carry are separate outputs, including in a losing year."""
    cfg = defaults_for("NL", 2028, expect=NLTaxConfig)
    steps: dict[str, np.ndarray] = {}
    tax = box3_tax_array(
        np.zeros(1),
        np.zeros(1),
        np.zeros(1),
        np.array([gain]),
        year=2028,
        fiscal_partners=partners,
        cfg=cfg,
        loss_carry=np.array([4000.0]),
        steps=steps,
    )
    expected = {
        "actual_return": gain,
        "wwr_income": income,
        "loss_carry": 4000.0,
        "loss_used": used,
        "taxable": taxable,
        "tax": due,
        "next_carry": carry,
    }
    assert set(steps) == set(expected)
    for key, value in expected.items():
        np.testing.assert_array_equal(steps[key], [value])
    np.testing.assert_array_equal(tax, steps["tax"])


@pytest.mark.parametrize("bank", [0.0, 59357.0])
def test_explanation_shows_zero_share_below_or_at_the_wealth_allowance(bank: float) -> None:
    """A zero or exactly exempt base has no taxable share or return."""
    cfg = defaults_for("NL", 2026, expect=NLTaxConfig)
    steps: dict[str, np.ndarray] = {}
    tax = box3_tax_array(
        np.array([bank]),
        np.zeros(1),
        np.zeros(1),
        None,
        year=2026,
        fiscal_partners=False,
        cfg=cfg,
        steps=steps,
    )
    np.testing.assert_array_equal(steps["aandeel"], [0.0])
    np.testing.assert_array_equal(steps["forfaitair_income"], [0.0])
    np.testing.assert_array_equal(tax, [0.0])


@pytest.mark.parametrize("share", [0.0, 0.5, 1.0])
def test_income_steps_keep_exact_terms_with_reversed_thresholds(share: float) -> None:
    """Accepted overrides retain the engine's inverted clip bounds in each term."""
    cfg = defaults_for("NL", 2026, expect=NLTaxConfig)
    cfg = NLTaxConfig.model_validate({**cfg.model_dump(), "box1_bracket_1_to": Decimal(100000)})
    income = np.array([0.0, 50000.0, 120000.0])
    labour = np.zeros_like(income)
    steps = box1_steps(income, labour_income=labour, aow_share=share, cfg=cfg)
    total = np.zeros_like(income)
    for prefix, weight, rate in (
        ("below", 1 - share, cfg.box1_rate_1),
        ("aow", share, cfg.box1_rate_1 - cfg.aow_premium_rate),
    ):
        if weight == 0:
            continue
        expected = (
            np.minimum(income, 100000.0) * float(rate),
            np.full_like(income, float(cfg.box1_bracket_2_to) - 100000.0) * float(cfg.box1_rate_2),
            np.maximum(income - float(cfg.box1_bracket_2_to), 0.0) * float(cfg.box1_rate_3),
        )
        for number, value in enumerate(expected, 1):
            np.testing.assert_array_equal(steps[f"{prefix}_bracket_{number}"], value)
        subtotal = sum(expected) - sum(
            steps[f"{prefix}_{credit}"] for credit in ("general", "labour", "elderly")
        )
        total += weight * np.maximum(subtotal, 0.0)
    np.testing.assert_allclose(total, steps["tax"], rtol=1e-13, atol=1e-8)


@pytest.mark.parametrize("share", [0.0, 0.5, 1.0])
def test_income_steps_reconstruct_the_shared_schedule(share: float) -> None:
    """Weighted age schedules preserve each floor and all three credit types."""
    cfg = defaults_for("NL", 2026, expect=NLTaxConfig)
    income = np.array([0.0, 10000.0, 50000.0, 100000.0])
    labour = income / 2
    steps = box1_steps(income, labour_income=labour, aow_share=share, cfg=cfg)
    np.testing.assert_array_equal(steps["income"], income)
    np.testing.assert_array_equal(steps["labour_income"], labour)
    total = np.zeros_like(income)
    for prefix, weight in (("below", 1 - share), ("aow", share)):
        if weight == 0:
            continue
        np.testing.assert_array_equal(steps[f"{prefix}_share"], np.full_like(income, weight))
        subtotal = sum(steps[f"{prefix}_bracket_{i}"] for i in (1, 2, 3))
        subtotal -= sum(steps[f"{prefix}_{credit}"] for credit in ("general", "labour", "elderly"))
        total += weight * np.maximum(subtotal, 0)
    # Reassociating the float64 additions may differ below one millionth of a cent.
    np.testing.assert_allclose(total, steps["tax"], rtol=1e-13, atol=1e-8, strict=True)
    np.testing.assert_array_equal(
        steps["tax"], box1_tax_array(income, labour_income=labour, aow_share=share, cfg=cfg)
    )


@pytest.mark.parametrize("aow_date", [None, date(2026, 7, 1), date(2025, 1, 1)])
def test_bracket_sources_include_both_overridden_boundaries(aow_date: date | None) -> None:
    """Each bracket exposes the thresholds that determine its taxable slice."""
    cfg = resolve_tax_config(
        "NL",
        2026,
        ScenarioOverrides(
            tax={
                "NL": {
                    2026: {"box1_bracket_1_to": Decimal(50000), "box1_bracket_2_to": Decimal(90000)}
                }
            }
        ),
        expect=NLTaxConfig,
    )
    recorder = NLTaxExplanation(2026)
    recorder.withdrawal_tax(
        np.array([120000.0]),
        treatment="nl.box1_pension",
        realized_gain=np.array([0.0]),
        owner_person_id=1,
        owner_income=np.array([0.0]),
        owner_state_pension_date=aow_date,
        year=2026,
        cfg=cfg,
    )
    brackets = [
        step
        for calc in recorder.calculations
        for step in calc.steps
        if step.rule.startswith("Schijf ")
    ]
    assert brackets
    for step in brackets:
        number = step.rule.split()[1]
        expected = {
            "1": {"box1_rate_1", "box1_bracket_1_to"},
            "2": {"box1_rate_2", "box1_bracket_1_to", "box1_bracket_2_to"},
            "3": {"box1_rate_3", "box1_bracket_2_to"},
        }[number]
        if number == "1" and "(AOW-leeftijd)" in step.rule:
            expected = expected | {"aow_premium_rate"}
        assert set(step.parameters) == expected
        for name in expected & {"box1_bracket_1_to", "box1_bracket_2_to"}:
            assert Decimal(step.parameters[name].value) == getattr(cfg, name)
            assert step.parameters[name].status == "user"


# What the tax-year panel shows: each step's Dutch rule, its value as displayed, its unit
# and the parameters it cites. Figures are the 2026 Belastingdienst values in
# tax/nl/parameters.yaml; every amount below is derived by hand from them.
CFG_2026 = defaults_for("NL", 2026, expect=NLTaxConfig)
_BOX1_RATES = {"box1_rate_1", "box1_rate_2", "box1_rate_3"}
_LABOUR = {
    "labour_credit_rate_1",
    "labour_credit_knot_1",
    "labour_credit_base_2",
    "labour_credit_rate_2",
    "labour_credit_knot_2",
    "labour_credit_base_3",
    "labour_credit_rate_3",
    "labour_credit_knot_3",
    "labour_credit_max",
    "labour_credit_phaseout_rate",
}


def _shown(calculation: TaxCalculation) -> list[tuple[str, str, str, set[str]]]:
    return [(s.rule, s.value, s.unit, set(s.parameters)) for s in calculation.steps]


def _state(
    year: int = 2026,
    *,
    by_owner: dict[int | None, TreatmentMaps] | None = None,
    home: float = 0.0,
    interest: float = 0.0,
    gain: float | None = None,
    carry: dict[int | None, np.ndarray] | None = None,
) -> YearState:
    return YearState(
        year=year,
        home_value=np.array([home]),
        mortgage_interest_paid=np.array([interest]),
        fiscal_partners=False,
        by_owner=by_owner or {},
        investment_gain=None if gain is None else np.array([gain]),
        residence_carry=carry,
    )


def _box1_schedule(
    when: str, share: str, b1: str, general: str, elderly: str, *, aow: bool
) -> list[tuple[str, str, str, set[str]]]:
    general_fields = (
        {
            "general_credit_max_aow",
            "general_credit_phaseout_from",
            "general_credit_phaseout_rate_aow",
        }
        if aow
        else {"general_credit_max", "general_credit_phaseout_from", "general_credit_phaseout_rate"}
    )
    return [
        (f"Aandeel van het jaar {when}", share, "rate", {"aow_premium_rate"}),
        (
            f"Schijf 1 {when}",
            b1,
            "currency",
            {"box1_rate_1", "box1_bracket_1_to"} | ({"aow_premium_rate"} if aow else set()),
        ),
        (
            f"Schijf 2 {when}",
            "0.00",
            "currency",
            {"box1_rate_2", "box1_bracket_1_to", "box1_bracket_2_to"},
        ),
        (f"Schijf 3 {when}", "0.00", "currency", {"box1_rate_3", "box1_bracket_2_to"}),
        (f"Algemene heffingskorting {when}", general, "currency", general_fields),
        (f"Arbeidskorting {when}", "0.00", "currency", _LABOUR),
        (
            f"Ouderenkorting {when}",
            elderly,
            "currency",
            {"elderly_credit_max", "elderly_credit_phaseout_from", "elderly_credit_phaseout_rate"},
        ),
    ]


def _payout_income(income: str, tax: str, b1_below: str, b1_aow: str) -> list:
    """Half a year below and half at AOW age, no labour income, a 10,000 payout."""
    return [
        ("Ingevoerd netto jaarinkomen", "0.00", "currency", _BOX1_RATES),
        ("Lijfrente-uitkering (bruto)", "10000.00", "currency", {"box1_rate_1"}),
        ("Belastbaar Box 1-inkomen (bruto terugberekend)", income, "currency", _BOX1_RATES),
        ("Arbeidsinkomen (bruto terugberekend)", "0.00", "currency", _BOX1_RATES),
        # General credit 3,115 and 1,556 below the 29,736 phase-out; elderly 2,067.
        *_box1_schedule("(vóór AOW-leeftijd)", "0.5", b1_below, "3115.00", "0.00", aow=False),
        *_box1_schedule("(AOW-leeftijd)", "0.5", b1_aow, "1556.00", "2067.00", aow=True),
        (
            "Box 1 na kortingen, per AOW-deel begrensd op nul en gewogen",
            tax,
            "currency",
            _BOX1_RATES,
        ),
    ]


def test_payout_explanation_shows_each_rule_value_and_owner() -> None:
    """AOW age reached in July 2026: both schedules, each with its own rules and credits.

    10,000 x 35.75% = 3,575 less the 3,115 general credit leaves 460 below AOW age;
    10,000 x 17.85% = 1,785 is covered by 1,556 + 2,067 at AOW age. Half of each: 230.
    """
    recorder = NLTaxExplanation(2026)
    due = recorder.withdrawal_tax(
        np.array([10000.0]),
        treatment="nl.box1_pension",
        realized_gain=np.zeros(1),
        owner_person_id=2,
        owner_income=np.zeros(1),
        owner_state_pension_date=date(2026, 7, 1),
        year=2026,
        cfg=CFG_2026,
    )
    np.testing.assert_allclose(due, [230.0], atol=1e-9)
    before, including, payout = recorder.payouts[2]
    assert [c.label for c in recorder.payouts[2]] == [
        "Box 1 — vóór lijfrente-uitkering",
        "Box 1 — inclusief lijfrente-uitkering",
        "Box 1 — belasting op lijfrente-uitkering",
    ]
    assert {c.person_id for c in recorder.payouts[2]} == {2}
    assert _shown(before) == _payout_income("0.00", "0.00", "0.00", "0.00")
    assert _shown(including) == _payout_income("10000.00", "230.00", "3575.00", "1785.00")
    assert _shown(payout) == [
        (
            "Belasting inclusief uitkering - belasting vóór uitkering",
            "230.00",
            "currency",
            _BOX1_RATES,
        )
    ]
    assert recorder.calculations == [before, including, payout]


def test_a_zero_payout_adds_nothing_to_the_income() -> None:
    """With no uitkering the income before and including it are the same 0.00."""
    recorder = NLTaxExplanation(2026)
    recorder.withdrawal_tax(
        np.zeros(1),
        treatment="nl.box1_pension",
        realized_gain=np.zeros(1),
        owner_person_id=1,
        owner_income=np.zeros(1),
        owner_state_pension_date=None,
        year=2026,
        cfg=CFG_2026,
    )
    rule = "Belastbaar Box 1-inkomen (bruto terugberekend)"
    assert [
        step.value for c in recorder.payouts[1][:2] for step in c.steps if step.rule == rule
    ] == ["0.00", "0.00"]


@pytest.mark.parametrize(
    ("treatment", "year"), [("nl.box3_investment", 2026), ("nl.box1_pension", 2027)]
)
def test_payout_explanation_skips_untaxed_sales_and_other_years(treatment: str, year: int) -> None:
    """Only a taxed payout in the explained year is shown."""
    recorder = NLTaxExplanation(2026)
    recorder.withdrawal_tax(
        np.array([10000.0]),
        treatment=treatment,
        realized_gain=np.zeros(1),
        owner_person_id=1,
        owner_income=np.zeros(1),
        owner_state_pension_date=None,
        year=year,
        cfg=CFG_2026,
    )
    assert recorder.payouts == {}


_FORFAIT_2026 = [
    ("Banktegoeden (modelpeildatum: einde jaar)", "100000.00", "currency", {"box3_forfait_bank"}),
    (
        "Overige bezittingen (modelpeildatum: einde jaar)",
        "200000.00",
        "currency",
        {"box3_forfait_investments"},
    ),
    (
        "Schulden, inclusief roodstand",
        "20000.00",
        "currency",
        {"box3_debt_threshold_per_person"},
    ),
    (
        "Aftrekbare schulden na schuldendrempel",
        "16200.00",
        "currency",
        {"box3_debt_threshold_per_person"},
    ),
    ("Rendementsgrondslag", "283800.00", "currency", {"box3_debt_threshold_per_person"}),
    ("Heffingsvrij vermogen", "59357.00", "currency", {"box3_allowance_per_person"}),
    ("Forfaitair rendement spaargeld", "1280.00", "currency", {"box3_forfait_bank"}),
    (
        "Forfaitair rendement overige bezittingen",
        "12000.00",
        "currency",
        {"box3_forfait_investments"},
    ),
    (
        "Forfaitair rendement aftrekbare schulden",
        "437.40",
        "currency",
        {"box3_forfait_debt"},
    ),
    (
        "Forfaitair rendement spaargeld + beleggingen - schulden",
        "12842.60",
        "currency",
        {"box3_forfait_bank", "box3_forfait_investments", "box3_forfait_debt"},
    ),
    # A share, not euros: 224,443 / 283,800, unrounded.
    (
        "Belastbaar aandeel na heffingsvrij vermogen",
        str(224443 / 283800),
        "rate",
        {"box3_allowance_per_person"},
    ),
    (
        "Voordeel uit sparen en beleggen (forfaitair)",
        "10156.56",
        "currency",
        {"box3_allowance_per_person"},
    ),
    (
        "Belastbaar rendement (na tegenbewijs of verliesverrekening)",
        "10156.56",
        "currency",
        {"box3_rate"},
    ),
    ("Box 3-belasting", "3656.36", "currency", {"box3_rate"}),
]


def test_box3_explanation_shows_each_forfait_step_once() -> None:
    """The 2026 forfait: 12,842.60 x 224,443 / 283,800 = 10,156.56; x 36% = 3,656.36.

    The engine asks again with hypothetical balances; the first assessment stays.
    """
    balances: dict[str | None, np.ndarray] = {
        BANK: np.array([100000.0]),
        INVESTMENT: np.array([200000.0]),
        DEBT: np.array([-20000.0]),
    }
    recorder = NLTaxExplanation(2026)
    s = _state(by_owner={None: TreatmentMaps(balances=balances)})
    np.testing.assert_array_equal(recorder.annual_investment_tax(s, CFG_2026), [3656.36])
    recorder.annual_investment_tax(_state(), CFG_2026)
    recorder.annual_investment_tax(
        _state(2027, by_owner={None: TreatmentMaps(balances=balances)}), CFG_2026
    )
    [box3] = recorder.box3
    assert (box3.label, box3.person_id) == ("Box 3", None)
    assert _shown(box3) == _FORFAIT_2026
    assert recorder.totals == {"investment_tax": "3656.36"}


def test_box3_explanation_names_each_non_partner() -> None:
    """Two non-partners with 100,000 each: 1,280 x 40,643 / 100,000 = 520.23; x 36% = 187.28."""
    owned: dict[int | None, TreatmentMaps] = {
        p: TreatmentMaps(balances={BANK: np.array([100000.0])}) for p in (1, 2)
    }
    recorder = NLTaxExplanation(2026)
    recorder.annual_investment_tax(_state(by_owner=owned), CFG_2026)
    assert [(c.person_id, c.steps[-1].value) for c in recorder.box3] == [
        (1, "187.28"),
        (2, "187.28"),
    ]
    assert recorder.totals == {"investment_tax": "374.56"}


def test_box3_explanation_cites_the_wwr_rate_from_2028() -> None:
    """A 2028 actual return of 15,000 less the 1,800 heffingsvrij inkomen: 13,200 x 36%."""
    cfg = defaults_for("NL", 2028, expect=NLTaxConfig)
    s = _state(
        2028,
        by_owner={None: TreatmentMaps(balances={INVESTMENT: np.array([100000.0])})},
        gain=15000.0,
    )
    recorder = NLTaxExplanation(2028)
    recorder.annual_investment_tax(s, cfg)
    taxed = {step.rule: step for step in recorder.box3[0].steps}
    tax = taxed["Box 3-belasting"]
    assert (tax.value, set(tax.parameters)) == ("4752.00", {"wwr_rate"})
    assert set(taxed["Belastbaar rendement (na tegenbewijs of verliesverrekening)"].parameters) == {
        "wwr_rate"
    }


def test_box3_explanation_offsets_each_non_partners_own_loss() -> None:
    """2028, A carries a 4,000 loss: 15,000 - 1,800 = 13,200, less 4,000 is 9,200 x 36%."""
    owned: dict[int | None, TreatmentMaps] = {
        p: TreatmentMaps(
            balances={INVESTMENT: np.array([100000.0])},
            value_growth={INVESTMENT: np.array([growth])},
        )
        for p, growth in ((1, 15000.0), (2, 0.0))
    }
    s = _state(2028, by_owner=owned, gain=15000.0, carry={1: np.array([4000.0])})
    recorder = NLTaxExplanation(2028)
    recorder.annual_investment_tax(s, defaults_for("NL", 2028, expect=NLTaxConfig))
    shown = [(c.person_id, {step.rule: step.value for step in c.steps}) for c in recorder.box3]
    assert [
        (person, steps["Verrekenbaar verlies uit eerdere jaren"], steps["Box 3-belasting"])
        for person, steps in shown
    ] == [(1, "4000.00", "3312.00"), (2, "0.00", "0.00")]


def test_housing_explanation_shows_each_step_and_the_total() -> None:
    """2026: forfait 500,000 x 0.35% = 1,750; (10,000 - 1,750) x 37.56% = 3,098.70 back."""
    recorder = NLTaxExplanation(2026)
    s = _state(home=500000.0, interest=10000.0)
    np.testing.assert_array_equal(recorder.annual_housing_adjustment(s, CFG_2026), [3098.70])
    recorder.annual_housing_adjustment(replace(s, home_value=np.zeros(1)), CFG_2026)
    recorder.annual_housing_adjustment(replace(s, year=2027), CFG_2026)
    [housing] = recorder.housing
    assert (housing.label, housing.person_id) == ("Box 1 — eigen woning", None)
    assert _shown(housing) == [
        (
            "WOZ in het model (verkochte woning naar maanden gewogen)",
            "500000.00",
            "currency",
            {"ewf_rate"},
        ),
        ("Betaalde hypotheekrente", "10000.00", "currency", {"hra_max_rate"}),
        (
            "Eigenwoningforfait",
            "1750.00",
            "currency",
            {"ewf_rate", "ewf_threshold", "ewf_high_rate"},
        ),
        # The Wet Hillen share is a rate: 71.867% in 2026.
        (
            "Aftrek wegens geen of geringe eigenwoningschuld (Wet Hillen)",
            "0.71867",
            "rate",
            {"hillen_rate", "hillen_phaseout_per_year"},
        ),
        (
            "Netto belastingvoordeel eigen woning (+ is teruggave)",
            "3098.70",
            "currency",
            {"hra_max_rate"},
        ),
    ]
    assert recorder.totals == {"housing_adjustment": "3098.7"}
    assert recorder.calculations == [housing]


@pytest.mark.parametrize(
    ("value", "shown"), [(0.125, "0.13"), (2.5, "2.50"), (-0.125, "-0.13"), (1e-3, "0.00")]
)
def test_step_rounds_euros_half_up_to_the_cent(value: float, shown: str) -> None:
    """Belastingdienst rounds half a cent up; half-even would show 0.12 for 0.125."""
    step = NLTaxExplanation._step(CFG_2026, "r", np.array([value]), ())  # noqa: SLF001
    assert (step.value, step.unit) == (shown, "currency")
    rate = NLTaxExplanation._step(CFG_2026, "r", np.array([value]), (), "rate")  # noqa: SLF001
    assert (rate.value, rate.unit) == (str(value), "rate")


def test_step_cites_each_parameter_with_its_source() -> None:
    """The 2026 bank forfait (1.28%, provisional) and bracket bound (38,883, final)."""
    step = NLTaxExplanation._step(  # noqa: SLF001
        CFG_2026, "r", np.zeros(1), ("box3_forfait_bank", "box1_bracket_1_to")
    )
    bank = "https://www.belastingdienst.nl/wps/wcm/connect/nl/box-3/content/berekening-box-3-inkomen-2026"
    box1 = (
        "https://www.belastingdienst.nl/wps/wcm/connect/bldcontentnl/belastingdienst/prive/"
        "inkomstenbelasting/heffingskortingen_boxen_tarieven/boxen_en_tarieven/box_1/box_1"
    )
    assert step.parameters == {
        "box3_forfait_bank": TaxParameterUsed(
            value="0.0128",
            unit=Unit.RATE,
            source_year=2026,
            status="provisional",
            source=bank,
            sources=[bank],
            verified_on="2026-07-23",
        ),
        "box1_bracket_1_to": TaxParameterUsed(
            value="38883",
            unit=Unit.MONEY,
            source_year=2026,
            status="final",
            source=box1,
            sources=[box1],
            verified_on="2026-10-21",
        ),
    }


def test_step_cites_every_source_of_a_parameter() -> None:
    """The 2027 first-bracket rate (35.84%) rests on three parliamentary documents."""
    cfg = defaults_for("NL", 2027, expect=NLTaxConfig)
    step = NLTaxExplanation._step(cfg, "r", np.zeros(1), ("box1_rate_1",))  # noqa: SLF001
    sources = [
        "https://www.eerstekamer.nl/behandeling/20261109/nader_gewijzigd_amendement_van_de/document3/f=/vn2lexd287t9.pdf",
        "https://www.rijksfinancien.nl/sites/default/files/bestanden/belastingplan-2027/pakket-belastingplan-2027/Fiscale-sleuteltabel-2027-incl-correctie-tarieven-energiebelasting-zelfstandigenaftrek.pdf",
        "https://www.eerstekamer.nl/behandeling/20261111/gewijzigd_amendement_van_de_leden/document3/f=/vn2lemt18mh5.pdf",
    ]
    used = step.parameters["box1_rate_1"]
    assert (used.value, used.status, used.source, used.sources) == (
        "0.3584",
        "proposed",
        sources[0],
        sources,
    )
