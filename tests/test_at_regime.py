"""Austrian regime: figures, the realization tax, and a live NL -> AT residence change.

The point of AT in this repo is that it is shaped nothing like NL — a realization tax
with no wealth tax — so these tests lean on the differences rather than mirroring
`test_regime.py`.
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np
import pytest
from hypothesis import example, given, settings, strategies as st

import vuurtoren.engine.milestones
import vuurtoren.engine.run
from test_regime import state as _state
from vuurtoren.domain import (
    OWNER_TAXED_TREATMENTS,
    Account,
    AccountKind,
    Assumptions,
    CashFlow,
    CashFlowKind,
    ChangeTaxResidence,
    Household,
    LumpSumOut,
    Milestone,
    Person,
    PlanInput,
    Rebalance,
    Sex,
)
from vuurtoren.engine import project
from vuurtoren.engine.run import _open_run, _with_pension_unlocks
from vuurtoren.engine.state import _Run, _TaxYear
from vuurtoren.engine.tax_year import _apply_basis_move, _step_up_basis
from vuurtoren.tax.at.config import ATTaxConfig
from vuurtoren.tax.at.income import (
    income_tax,
    income_tax_array,
    pension_tax_array,
    sonderzahlung_tax,
)
from vuurtoren.tax.at.regime import (
    ANNUITY,
    BANK,
    INVESTMENT,
    NONREPORTING,
    PENSION,
    PENSION_OWN,
    ATTaxRegime,
)
from vuurtoren.tax.config import defaults_for
from vuurtoren.tax.household import HouseholdTax
from vuurtoren.tax.nl.regime import NLTaxRegime
from vuurtoren.tax.overlay import TreatmentMaps
from vuurtoren.tax.regime import TaxRegime, YearState

if TYPE_CHECKING:
    from vuurtoren.tax.nl.config import NLTaxConfig

CFG = defaults_for("AT", 2026, expect=ATTaxConfig)
TODAY = date(2026, 1, 1)


def _zeros(n: int = 1) -> np.ndarray:
    return np.zeros(n)


# --- the figures ---


def test_2026_figures_match_the_published_rates() -> None:
    """The shipped Austrian figures match what BMF and BMJ publish."""
    assert CFG.kest_rate == Decimal("0.275")
    assert CFG.grunderwerbsteuer_rate == Decimal("0.035")
    assert CFG.land_register_fee_rate == Decimal("0.011")


def test_the_austrian_regime_satisfies_the_protocol() -> None:
    """A second country drops into the seam without the protocol changing."""
    assert isinstance(ATTaxRegime(), TaxRegime)
    assert ATTaxRegime().country == "AT"


# --- what makes AT a realization tax ---


def test_there_is_no_annual_tax_on_holding_investments() -> None:
    """Austria abolished the Vermoegensteuer in 1994 — holding is not a taxable event.

    This is the single biggest difference from Box 3, and the reason the milestone is
    worth modelling at all.
    """
    s = _state(balances_by_treatment={INVESTMENT: np.array([1_000_000.0])})
    np.testing.assert_array_equal(ATTaxRegime().annual_investment_tax(s, CFG), _zeros())


def test_kest_is_charged_on_the_gain_not_on_the_gross_withdrawal() -> None:
    """27.5% of the profit. Taxing the gross would tax the return of capital."""
    charge = ATTaxRegime().withdrawal_tax(
        np.array([40_000.0]),
        treatment=INVESTMENT,
        realized_gain=np.array([10_000.0]),
        owner_person_id=None,
        owner_income=np.zeros(1),
        owner_state_pension_date=None,
        year=2026,
        cfg=CFG,
    )
    assert charge[0] == pytest.approx(2_750.0)


def test_a_sale_at_or_below_cost_is_not_taxed() -> None:
    """No gain, no KESt — and a loss is floored at zero, never credited.

    Austrian capital losses offset gains within the same year only and are never carried
    forward, so the engine's per-sale charge must not go negative and quietly refund tax.
    """
    charge = ATTaxRegime().withdrawal_tax(
        np.array([40_000.0, 40_000.0]),
        treatment=INVESTMENT,
        realized_gain=np.array([0.0, -5_000.0]),
        owner_person_id=None,
        owner_income=np.zeros(1),
        owner_state_pension_date=None,
        year=2026,
        cfg=CFG,
    )
    np.testing.assert_array_equal(charge, np.zeros(2))


def _payout_tax(
    amount: float,
    treatment: str,
    *,
    gain: float = 0.0,
    income: float = 0.0,
    cfg: ATTaxConfig = CFG,
) -> float:
    """One owner's payout tax for the year, as `withdrawal_tax` charges it."""
    return float(
        ATTaxRegime().withdrawal_tax(
            np.array([amount]),
            treatment=treatment,
            realized_gain=np.array([gain]),
            owner_person_id=1,
            owner_income=np.array([income]),
            owner_state_pension_date=None,
            year=cfg.year,
            cfg=cfg,
        )[0]
    )


# Take-home 20,000 grosses up inside the 20 % band (§ 33 Abs 1, 2026):
# 0.8 g + 0.2 x 13,539 = 20,000, so g = 21,615.25, taxed 0.2 x 8,076.25 = 1,615.25.
_OTHER_NET = 20_000.0
_OTHER_TAX = 1_615.25


def test_a_pensionskasse_payout_is_taxed_at_the_tariff_and_the_sechstel_at_six_percent() -> None:
    """§ 25 Abs 1 Z 2 lit a EStG, paid 14 times: 12/14 at the tariff, 2/14 under § 67 Abs 1.

    28,000 a year: 24,000 stacked on 21,615.25 reaches 45,615.25, taxed
    0.2 x 8,453 + 0.3 x 14,466 + 0.4 x 9,157.25 = 9,693.30, so the pension adds 8,078.05.
    The 13th and 14th payments, 4,000, clear the 2,615 Freigrenze: (4,000 - 620) x 6 % = 202.80.
    """
    assert _payout_tax(28_000.0, PENSION, income=_OTHER_NET) == pytest.approx(8_280.85, abs=0.01)


def test_own_contributions_are_a_quarter_taxable_until_2027_and_free_from_2028() -> None:
    """§ 25 Abs 1 Z 2 lit a: 25 % until 2027; from 2028 tax-free (§ 124b Z 501 EStG).

    25 % of 28,000 is 7,000: 6,000 on top of 21,615.25 is 27,615.25, taxed
    1,690.60 + 0.3 x 5,623.25 = 3,377.575, so 1,762.325 more. The 1,000 Sechstel part is under
    the Freigrenze.
    """
    assert _payout_tax(28_000.0, PENSION_OWN, income=_OTHER_NET) == pytest.approx(
        1_762.33, abs=0.01
    )
    cfg_2028 = defaults_for("AT", 2028, expect=ATTaxConfig)
    assert _payout_tax(28_000.0, PENSION_OWN, income=_OTHER_NET, cfg=cfg_2028) == 0.0


def test_an_annuity_is_taxed_on_what_exceeds_the_capital_at_the_tariff_alone() -> None:
    """§ 29 Z 1 EStG: only the excess over the capital paid in, assessed with no Sechstel.

    A 20,000 excess with no other income: 0.2 x (20,000 - 13,539) = 1,292.20.
    """
    assert _payout_tax(30_000.0, ANNUITY, gain=20_000.0) == pytest.approx(1_292.20, abs=0.01)
    assert _payout_tax(30_000.0, ANNUITY, gain=0.0) == 0.0
    # A loss is no income, so it never refunds tax.
    assert _payout_tax(30_000.0, ANNUITY, gain=-20_000.0, income=_OTHER_NET) == 0.0


def test_pension_payouts_are_taxed_on_the_way_out_and_never_swept_into() -> None:
    """Every pension treatment is charged on withdrawal and none receives surplus cash."""
    r = ATTaxRegime()
    for treatment in (PENSION, PENSION_OWN, ANNUITY):
        assert treatment in r.withdrawal_taxed_treatments()
        assert treatment in r.sweep_excluded_treatments()
    assert r.capital_first_treatments() == {ANNUITY}


def test_an_annuity_returns_the_capital_paid_in_before_any_gain() -> None:
    """§ 29 Z 1: nothing is taxable until the payouts add up to the capital paid in.

    Premiums 200,000, value 300,000, 120,000 a year paid out: the first year returns
    capital only; the second crosses 200,000 and realizes 40,000. The moving average
    would realize a third of every payout from the first month.
    """
    basis = {1: np.array([200_000.0])}
    balances = {1: np.array([180_000.0])}
    gain = _apply_basis_move(basis, balances, 1, np.array([-120_000.0]), capital_first=True)
    assert float(gain[0]) == 0.0
    assert float(basis[1][0]) == pytest.approx(80_000.0)
    balances[1] = np.array([60_000.0])
    gain = _apply_basis_move(basis, balances, 1, np.array([-120_000.0]), capital_first=True)
    assert float(gain[0]) == pytest.approx(40_000.0)
    assert float(basis[1][0]) == 0.0


def _annuitant_plan(treatment: str) -> PlanInput:
    """An Austrian retiree living off a 300,000 annuity bought for 200,000."""
    return PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1960, 1, 1))],
        accounts=[
            Account(
                id=1,
                household_id=1,
                name="Cash",
                kind=AccountKind.CASH,
                tax_treatment="at.none",
                manual_value=Decimal(1_000),
            ),
            Account(
                id=2,
                household_id=1,
                owner_person_id=1,
                name="Annuity",
                kind=AccountKind.PENSION,
                tax_treatment=treatment,
                manual_value=Decimal(300_000),
                cost_basis=Decimal(200_000),
                liquid_from=TODAY,
            ),
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                label="spending",
                amount_monthly=Decimal(10_000),
                kind=CashFlowKind.EXPENSE,
                inflation_linked=False,
            )
        ],
        milestones=[],
        start=TODAY,
        assumptions=Assumptions(inflation=0.0),
    )


def test_an_annuity_drawdown_is_untaxed_until_the_premiums_are_paid_back() -> None:
    """The engine end to end: no tax in 2026, then the tariff on what passed 200,000.

    The pot earns nothing, so what has been paid out by the end of 2027 is 300,000 less
    the balance, and the 2027 gain is that less the 200,000 premiums. The owner has no
    other income, so the scalar tariff on that gain is the whole year's tax.
    """
    p = project(_annuitant_plan(ANNUITY))
    tax = p.tax_paid["withdrawal_tax"][0]
    paid_out = 300_000.0 - p.account_balances[2][0]
    assert float(paid_out[12]) < 200_000.0  # 2026 returned capital only
    gain = Decimal(str(round(float(paid_out[24]) - 200_000.0, 2)))
    assert float(tax[0]) == 0.0
    assert float(tax[1]) == pytest.approx(float(income_tax(gain, cfg=CFG)), abs=0.01)


def test_a_pensionskasse_drawdown_is_taxed_from_the_first_payout() -> None:
    """The same pot as an employer pension: the whole payout is income from the start."""
    tax = project(_annuitant_plan(PENSION)).tax_paid["withdrawal_tax"][0]
    assert float(tax[0]) > 0.0
    assert float(tax[1]) > 0.0


def test_own_contributions_stop_being_taxed_in_2028_in_the_projection() -> None:
    """The dated share reaches the engine: a quarter taxed in 2026 and 2027, none in 2028."""
    tax = project(_annuitant_plan(PENSION_OWN)).tax_paid["withdrawal_tax"][0]
    assert float(tax[0]) > 0.0
    assert float(tax[1]) > 0.0
    assert float(tax[2]) == 0.0


@pytest.mark.parametrize(
    ("year", "share", "source_year"),
    [(2026, Decimal("0.25"), 2026), (2027, Decimal("0.25"), 2026), (2028, Decimal(0), 2028)],
)
def test_the_own_contribution_share_is_dated(year: int, share: Decimal, source_year: int) -> None:
    """2027 still reads the 2026 figure; 2028 reads its own (§ 124b Z 501 EStG)."""
    cfg = defaults_for("AT", year, expect=ATTaxConfig)
    assert cfg.pension_own_contribution_taxable_share == share
    assert cfg.source_years["pension_own_contribution_taxable_share"] == source_year
    sources = cfg.provenance["pension_own_contribution_taxable_share"].sources
    assert ("https://www.ris.bka.gv.at/eli/bgbl/I/2026/88" in sources) == (year >= 2028)


_EDGES = [0.0, 13_539.0, 13_539.01, 21_992.0, 36_458.0, 70_365.0, 104_859.0, 1e6, 1_000_001.0]


@pytest.mark.parametrize("taxable", _EDGES)
def test_the_array_tariff_matches_the_scalar_one_at_every_band_edge(taxable: float) -> None:
    """`income_tax_array` is `income_tax` per run (the Rust core checks the scalar one)."""
    expected = income_tax(Decimal(str(taxable)), cfg=CFG)
    assert float(income_tax_array(np.array([taxable]), cfg=CFG)[0]) == pytest.approx(
        float(expected), abs=1e-6
    )


@pytest.mark.parametrize("payout", [*_EDGES, 2_615.0 * 7, 2_615.01 * 7, 620.0 * 7, 30_000.0])
def test_the_array_pension_tax_matches_the_scalar_tariff_and_sechstel(payout: float) -> None:
    """12/14 through `income_tax`, 2/14 through `sonderzahlung_tax`, as the scalar code does.

    The 2,615 cases sit on the Freigrenze: at it the Sechstel is free, a cent above it is not.
    """
    amount = Decimal(str(payout))
    sonstige = amount * CFG.sonderzahlung_share
    expected = income_tax(amount - sonstige, cfg=CFG) + sonderzahlung_tax(sonstige, cfg=CFG)
    got = pension_tax_array(np.array([payout]), other_net=np.zeros(1), sechstel=True, cfg=CFG)
    assert float(got[0]) == pytest.approx(float(expected), abs=0.01)


def test_a_taxed_investment_wrapper_is_still_a_sweep_destination() -> None:
    """The two treatment sets must differ for AT, which is why they were split apart."""
    r = ATTaxRegime()
    assert INVESTMENT in r.withdrawal_taxed_treatments()
    assert INVESTMENT not in r.sweep_excluded_treatments()
    assert PENSION in r.sweep_excluded_treatments()


# --- housing and pension ---


def test_owning_a_home_has_no_annual_tax_effect() -> None:
    """No mortgage-interest deduction and no imputed rent, so the adjustment is zero."""
    s = _state(home_value=np.array([600_000.0]), mortgage_interest_paid=np.array([12_000.0]))
    np.testing.assert_array_equal(ATTaxRegime().annual_housing_adjustment(s, CFG), _zeros())


def test_purchase_costs_are_grunderwerbsteuer_plus_the_registration_fee() -> None:
    """3.5% + 1.1% = 4.6%, with no starter relief to consume."""
    duty, consumed = ATTaxRegime().purchase_costs(
        Decimal(500_000),
        buyer_age=28,
        starter_exemption_used=False,
        mortgage_amount=Decimal(0),
        cfg=CFG,
    )
    assert duty == Decimal("23000.00")
    assert consumed is False


def test_a_young_first_time_buyer_gets_no_relief_in_austria() -> None:
    """There is no startersvrijstelling equivalent — age must not change the answer."""
    young, _ = ATTaxRegime().purchase_costs(
        Decimal(300_000),
        buyer_age=25,
        starter_exemption_used=False,
        mortgage_amount=Decimal(0),
        cfg=CFG,
    )
    older, _ = ATTaxRegime().purchase_costs(
        Decimal(300_000),
        buyer_age=55,
        starter_exemption_used=True,
        mortgage_amount=Decimal(0),
        cfg=CFG,
    )
    assert young == older


def test_the_pension_age_is_a_flat_65_and_ignores_the_aow_drift() -> None:
    """Austria's 65 is statutory and unindexed, unlike the AOW."""
    r = ATTaxRegime()
    assert r.state_pension_date(date(1990, 6, 15), sex=None, growth=0) == date(2055, 6, 15)
    # The household's AOW-drift assumption must not reach Austria's flat age.
    assert r.state_pension_date(date(1990, 6, 15), sex=None, growth=3) == date(2055, 6, 15)


def test_a_gift_is_entirely_tax_free() -> None:
    """Austria abolished Schenkungssteuer in 2008, so nothing is above the exemption."""
    assert ATTaxRegime().gift_tax_free_amount(
        Decimal(500_000),
        recipient_birth_date=date(1990, 1, 1),
        gift_date=date(2026, 6, 1),
        onetime_used=True,
        cfg=CFG,
    ) == Decimal(500_000)


# --- the milestone this all exists for ---


def _vienna_plan() -> PlanInput:
    """A household that moves NL -> AT after two years, holding a gain-rich portfolio."""
    return PlanInput(
        household=Household(id=1, name="Test", tax_country="NL", fiscal_partners=False),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))],
        accounts=[
            Account(
                id=1,
                household_id=1,
                name="Cash",
                kind=AccountKind.CASH,
                tax_treatment="nl.box3_bank",
                manual_value=Decimal(20_000),
            ),
            Account(
                id=2,
                household_id=1,
                name="Equity",
                kind=AccountKind.EQUITY,
                tax_treatment="nl.box3_investment",
                manual_value=Decimal(400_000),
                cost_basis=Decimal(200_000),
                # A growing portfolio on purpose: with a flat one the Dutch actual
                # return is zero, the tegenbewijs elects, and Box 3 comes out at zero —
                # which would make "the wealth tax stopped" pass for the wrong reason.
                return_assumption=0.06,
            ),
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                label="salary",
                amount_monthly=Decimal(5_000),
                kind=CashFlowKind.INCOME,
                inflation_linked=False,
            ),
            CashFlow(
                id=2,
                household_id=1,
                label="spending",
                amount_monthly=Decimal(3_000),
                kind=CashFlowKind.EXPENSE,
                inflation_linked=False,
            ),
        ],
        milestones=[
            Milestone(
                id=1,
                household_id=1,
                label="Vienna",
                on_date=date(2028, 1, 1),
                params=ChangeTaxResidence(country="AT", retag=_TO_AT),
            )
        ],
        start=TODAY,
        assumptions=Assumptions(inflation=0.0),
    )


def test_moving_to_vienna_switches_regime_and_stops_the_wealth_tax() -> None:
    """The end-to-end milestone: NL Box 3 while here, nothing annual once in Austria.

    The accounts are retagged to `at.*` at the move. With no distribution yield on the
    portfolio, Austria has nothing annual to charge, so what this pins is that the
    *regime* switched, which is what `ChangeTaxResidence` promises.
    """
    p = project(_vienna_plan())
    per_year = p.tax_paid["investment_tax"][0]
    # 2026 and 2027 are Dutch years; from 2028 the household is Austrian.
    assert per_year[0] > 0.0, "the Dutch wealth tax should be charged before the move"
    assert per_year[1] > 0.0
    np.testing.assert_allclose(per_year[2:], 0.0, atol=1e-9)


_TO_AT = {1: "at.bank", 2: "at.investment"}
_TO_NL = {1: "nl.box3_bank", 2: "nl.box3_investment"}


def _drawdown(plan: PlanInput, country: str, treatments: dict[int, str]) -> PlanInput:
    """`plan` as a spending-only household of `country`, so its portfolio must be sold."""
    return replace(
        plan,
        household=plan.household.model_copy(update={"tax_country": country}),
        accounts=[a.model_copy(update={"tax_treatment": treatments[a.id]}) for a in plan.accounts],
        cash_flows=[f for f in plan.cash_flows if f.kind is CashFlowKind.EXPENSE],
    )


def _move(country: str, retag: dict[int, str] | None = None) -> Milestone:
    return Milestone(
        id=1,
        household_id=1,
        label=f"Move to {country}",
        on_date=TODAY,
        params=ChangeTaxResidence(country=country, retag=retag or {}),
    )


def test_a_retagged_move_to_vienna_charges_kest_on_the_drawdown() -> None:
    """After the move the Austrian regime taxes the accounts, retagged at the move month.

    Before `retag` existed the accounts kept their `nl.*` keys, which Austria does not
    know, so a household selling to live paid no KESt at all after moving.
    """
    plan = _drawdown(_vienna_plan(), "NL", _TO_NL)
    moved = project(replace(plan, milestones=[_move("AT", _TO_AT)]))
    native = project(_drawdown(plan, "AT", _TO_AT))
    assert float(moved.tax_paid["withdrawal_tax"][0].sum()) > 0.0
    np.testing.assert_allclose(
        moved.tax_paid["withdrawal_tax"][0], native.tax_paid["withdrawal_tax"][0], rtol=1e-9
    )


def test_a_retagged_move_back_to_the_netherlands_charges_box_3() -> None:
    """The reverse direction: `at.*` accounts retagged to `nl.*` pay Box 3 after AT -> NL."""
    plan = _drawdown(_vienna_plan(), "AT", _TO_AT)
    moved = project(replace(plan, milestones=[_move("NL", _TO_NL)]))
    assert float(moved.tax_paid["investment_tax"][0].sum()) > 0.0


def test_a_move_that_leaves_an_account_untagged_for_the_new_country_is_refused() -> None:
    """A treatment the target regime does not know would be taxed as nothing, silently.

    A milestone that is not a move fires first, so the move behind it is still checked.
    """
    plan = _drawdown(_vienna_plan(), "NL", _TO_NL)
    spend = Milestone(
        id=2, household_id=1, label="Spend", on_date=TODAY, params=LumpSumOut(amount=Decimal(1))
    )
    with pytest.raises(ValueError, match=r"Move to AT.*Equity"):
        project(replace(plan, milestones=[spend, _move("AT", {1: "at.bank"})]))


@pytest.mark.parametrize("treatment", sorted(OWNER_TAXED_TREATMENTS))
def test_a_move_cannot_retag_an_ownerless_account_onto_a_pension(treatment: str) -> None:
    """A payout is taxed on its owner's income, so a retag needs an owner like a save does."""
    country = treatment.split(".", 1)[0].upper()
    start, start_tags, bank = (
        ("AT", _TO_AT, _TO_NL[1]) if country == "NL" else ("NL", _TO_NL, _TO_AT[1])
    )
    plan = _drawdown(_vienna_plan(), start, start_tags)
    with pytest.raises(ValueError, match=r"Move to .*'Equity'.*no owner"):
        project(replace(plan, milestones=[_move(country, {1: bank, 2: treatment})]))


def test_a_move_cannot_retag_an_account_the_plan_does_not_hold() -> None:
    """A retag aimed at an unknown account id fails rather than being ignored."""
    plan = _drawdown(_vienna_plan(), "NL", _TO_NL)
    with pytest.raises(ValueError, match="unknown account"):
        project(replace(plan, milestones=[_move("AT", {**_TO_AT, 99: "at.bank"})]))


def test_a_projection_that_starts_in_austria_never_charges_a_wealth_tax() -> None:
    """A wholly Austrian household pays nothing on merely holding its portfolio."""
    plan = _vienna_plan()
    # Spending only, so the household must sell to live and KESt actually fires. The
    # Vienna plan is a net saver, which would prove nothing about the withdrawal side.
    drawdown = [f for f in plan.cash_flows if f.kind is CashFlowKind.EXPENSE]
    austrian = PlanInput(
        household=Household(id=1, name="Test", tax_country="AT", fiscal_partners=False),
        people=plan.people,
        accounts=[
            a.model_copy(update={"tax_treatment": t})
            for a, t in zip(plan.accounts, ["at.bank", "at.investment"], strict=True)
        ],
        cash_flows=drawdown,
        milestones=[],
        start=plan.start,
        assumptions=plan.assumptions,
    )
    p = project(austrian)
    # Never a charge. With no other income the Regelbesteuerungsoption gives back the
    # year's annual KESt in December, after the year's last sale.
    assert np.all(p.tax_paid["investment_tax"][0] <= 1e-9)
    # But funding the spending by selling does trigger KESt on the gain.
    assert p.tax_paid["withdrawal_tax"][0].sum() > 0.0


# --- income taxed while still holding (ausschuettungsgleiche Ertraege) ---


def test_income_earned_while_holding_is_taxed_even_though_nothing_was_sold() -> None:
    """A reporting fund's deemed distribution falls due annually, accumulating or not.

    This is the half of Austrian tax that is *not* realization-based, and the reason
    `annual_investment_tax` exists for AT at all.
    """
    s = _state(income_by_treatment={INVESTMENT: np.array([10_000.0])})
    charge = ATTaxRegime().annual_investment_tax(s, CFG)
    assert charge[0] == pytest.approx(2_750.0)


def test_bank_interest_is_taxed_at_25_not_275() -> None:
    """Deposits with a credit institution keep the lower legacy rate.

    A declared distribution_yield is part of the growth, so it is not counted twice.
    """
    s = _state(
        value_growth_by_treatment={BANK: np.array([1_000.0])},
        income_by_treatment={BANK: np.array([1_000.0])},
    )
    charge = ATTaxRegime().annual_investment_tax(s, CFG)
    assert charge[0] == pytest.approx(250.0)


def test_the_two_buckets_are_charged_at_their_own_rates_together() -> None:
    """A household with both pays 27.5% on securities and 25% on the deposit."""
    s = _state(
        income_by_treatment={INVESTMENT: np.array([10_000.0])},
        value_growth_by_treatment={BANK: np.array([1_000.0])},
    )
    assert ATTaxRegime().annual_investment_tax(s, CFG)[0] == pytest.approx(3_000.0)


def test_taxed_income_raises_the_basis_so_it_is_not_taxed_again_on_sale() -> None:
    """The anti-double-taxation rule, § 186 Abs 3 InvFG.

    Deemed-distributed income was already taxed while held; without the step-up the same
    euro is taxed a second time as a capital gain when the fund is finally sold.
    """
    s = _state(income_by_treatment={INVESTMENT: np.array([10_000.0]), BANK: np.array([1_000.0])})
    step_up = ATTaxRegime().annual_basis_step_up(s, CFG)
    # The securities income steps up basis; the deposit's interest does not.
    assert set(step_up) == {(INVESTMENT, None)}
    assert step_up[INVESTMENT, None][0] == pytest.approx(10_000.0)


def test_holding_alone_is_still_never_taxed() -> None:
    """A portfolio that throws off no income owes nothing, however large."""
    s = _state(balances_by_treatment={INVESTMENT: np.array([5_000_000.0])})
    np.testing.assert_array_equal(ATTaxRegime().annual_investment_tax(s, CFG), _zeros())


# --- purchase costs on two bases ---


def test_the_mortgage_registration_fee_is_charged_on_the_debt_not_the_price() -> None:
    """GrESt and the Eintragungsgebuehr follow the price; the Pfandrecht follows the loan."""
    cash_buy, _ = ATTaxRegime().purchase_costs(
        Decimal(500_000),
        buyer_age=40,
        starter_exemption_used=False,
        mortgage_amount=Decimal(0),
        cfg=CFG,
    )
    financed, _ = ATTaxRegime().purchase_costs(
        Decimal(500_000),
        buyer_age=40,
        starter_exemption_used=False,
        mortgage_amount=Decimal(400_000),
        cfg=CFG,
    )
    assert cash_buy == Decimal("23000.00")  # 4.6% of the price only
    assert financed - cash_buy == Decimal("4800.00")  # 1.2% of the 400k registered


# --- the women's Regelpensionsalter transition ---


@pytest.mark.parametrize(
    ("birth", "expected"),
    [
        (date(1963, 12, 31), date(2023, 12, 31)),  # before the transition: 60
        (date(1964, 3, 15), date(2024, 9, 15)),  # 60.5
        (date(1964, 7, 1), date(2025, 7, 1)),  # 61
        (date(1966, 3, 1), date(2028, 9, 1)),  # 62.5
        (date(1968, 6, 30), date(2032, 12, 30)),  # 64.5, the last step
        (date(1968, 7, 1), date(2033, 7, 1)),  # 65, the men's age
    ],
)
def test_a_woman_gets_her_cohorts_pension_age(birth: date, expected: date) -> None:
    """APG § 16 Abs. 6: six-month steps by birth half-year, 60 -> 65."""
    assert ATTaxRegime().state_pension_date(birth, sex="female", growth=0) == expected


@pytest.mark.parametrize("sex", ["male", None])
def test_a_man_or_an_unrecorded_person_gets_65(sex: Sex | None) -> None:
    """Not recording sex falls back to 65: late for a pre-1968 woman, never early."""
    r = ATTaxRegime()
    assert r.state_pension_date(date(1964, 3, 15), sex=sex, growth=0) == date(2029, 3, 15)


def test_the_pension_unlock_reads_the_owners_sex() -> None:
    """The engine passes the owner's sex through the seam without naming a country."""
    woman = Person(id=1, household_id=1, name="A", birth_date=date(1966, 3, 1), sex="female")
    pension = Account(
        id=1,
        household_id=1,
        owner_person_id=1,
        name="Pension",
        kind=AccountKind.PENSION,
        tax_treatment=PENSION,
        manual_value=Decimal(1000),
    )
    plan = PlanInput(
        household=Household(id=1, name="H", tax_country="AT"),
        people=[woman],
        accounts=[pension],
        cash_flows=[],
        milestones=[],
        start=TODAY,
    )
    (unlocked,) = _with_pension_unlocks(plan, HouseholdTax(residence=ATTaxRegime())).accounts
    assert unlocked.liquid_from == date(2028, 9, 1)


# --- the second limb: gains the fund realises for itself ---


def test_a_funds_own_realized_gains_are_taxed_at_sixty_percent() -> None:
    """§ 186 Abs 2 InvFG deems 60% of a fund's realised gains distributed, not all of it.

    The holder sold nothing; the fund traded its own book. Income is passed through in
    full, gains only at 60%, so the two cannot share one input.
    """
    s = _state(fund_realized_gains_by_treatment={INVESTMENT: np.array([10_000.0])})
    charge = ATTaxRegime().annual_investment_tax(s, CFG)
    assert charge[0] == pytest.approx(10_000.0 * 0.60 * 0.275)


def test_income_and_fund_gains_are_taxed_on_their_own_fractions() -> None:
    """100% of income plus 60% of realised gains, both at 27.5%."""
    s = _state(
        income_by_treatment={INVESTMENT: np.array([4_000.0])},
        fund_realized_gains_by_treatment={INVESTMENT: np.array([10_000.0])},
    )
    expected = (4_000.0 + 10_000.0 * 0.60) * 0.275
    assert ATTaxRegime().annual_investment_tax(s, CFG)[0] == pytest.approx(expected)


def test_both_limbs_step_up_the_basis() -> None:
    """Everything deemed distributed was taxed, so all of it raises the cost basis."""
    s = _state(
        income_by_treatment={INVESTMENT: np.array([4_000.0])},
        fund_realized_gains_by_treatment={INVESTMENT: np.array([10_000.0])},
    )
    step_up = ATTaxRegime().annual_basis_step_up(s, CFG)
    assert step_up[INVESTMENT, None][0] == pytest.approx(4_000.0 + 10_000.0 * 0.60)


# --- non-reporting funds ---


def test_a_non_reporting_fund_is_taxed_on_ninety_percent_of_its_rise() -> None:
    """The lump-sum estimate replaces what the fund actually earned."""
    s = _state(
        balances_by_treatment={NONREPORTING: np.array([100_000.0])},
        value_growth_by_treatment={NONREPORTING: np.array([20_000.0])},
    )
    # 90% of 20,000 beats the 10%-of-100,000 floor.
    assert ATTaxRegime().annual_investment_tax(s, CFG)[0] == pytest.approx(20_000.0 * 0.90 * 0.275)


def test_a_non_reporting_fund_pays_the_floor_even_in_a_losing_year() -> None:
    """The 10% minimum is unconditional — this is what makes the treatment punitive."""
    s = _state(
        balances_by_treatment={NONREPORTING: np.array([100_000.0])},
        value_growth_by_treatment={NONREPORTING: np.array([-30_000.0])},
    )
    assert ATTaxRegime().annual_investment_tax(s, CFG)[0] == pytest.approx(100_000.0 * 0.10 * 0.275)


def test_a_non_reporting_fund_is_estimated_instead_of_measured_not_as_well_as() -> None:
    """Its reported income must not be charged on top of the lump-sum estimate."""
    estimated_only = _state(
        balances_by_treatment={NONREPORTING: np.array([100_000.0])},
        value_growth_by_treatment={NONREPORTING: np.array([20_000.0])},
    )
    also_reporting = _state(
        balances_by_treatment={NONREPORTING: np.array([100_000.0])},
        value_growth_by_treatment={NONREPORTING: np.array([20_000.0])},
        income_by_treatment={NONREPORTING: np.array([2_000.0])},
    )
    r = ATTaxRegime()
    assert r.annual_investment_tax(estimated_only, CFG)[0] == pytest.approx(
        r.annual_investment_tax(also_reporting, CFG)[0]
    )


def test_a_non_reporting_fund_is_still_taxed_on_the_gain_when_sold() -> None:
    """The lump-sum estimate is an annual charge, not a substitute for KESt at sale."""
    charge = ATTaxRegime().withdrawal_tax(
        np.array([40_000.0]),
        treatment=NONREPORTING,
        realized_gain=np.array([10_000.0]),
        owner_person_id=None,
        owner_income=np.zeros(1),
        owner_state_pension_date=None,
        year=2026,
        cfg=CFG,
    )
    assert charge[0] == pytest.approx(2_750.0)


def test_a_reporting_fund_is_unaffected_by_the_lump_sum_rule() -> None:
    """An ordinary UCITS holder must not be swept into the punitive treatment."""
    s = _state(
        balances_by_treatment={INVESTMENT: np.array([100_000.0])},
        value_growth_by_treatment={INVESTMENT: np.array([20_000.0])},
    )
    np.testing.assert_array_equal(ATTaxRegime().annual_investment_tax(s, CFG), _zeros())


def test_the_lump_sum_estimate_is_what_raises_the_basis() -> None:
    """A non-reporting fund's basis steps up by the estimate it was actually taxed on.

    Charging the punitive lump sum and then stepping the basis up by the fund's raw
    reported income taxes the difference a second time at sale.
    """
    s = _state(
        balances_by_treatment={NONREPORTING: np.array([100_000.0])},
        value_growth_by_treatment={NONREPORTING: np.array([20_000.0])},
    )
    r = ATTaxRegime()
    step_up = r.annual_basis_step_up(s, CFG)[NONREPORTING, None]
    assert step_up[0] == pytest.approx(18_000.0)
    # The base the annual charge was computed on, recovered from the charge itself.
    assert r.annual_investment_tax(s, CFG)[0] == pytest.approx(step_up[0] * float(CFG.kest_rate))


def test_each_fund_s_step_up_lands_on_that_fund() -> None:
    """A non-reporting fund's lump-sum estimate raises its own basis, not its neighbour's.

    A reporting fund (2,000 of income) beside a non-reporting one (18,000 estimated from
    its 20,000 rise): the step-up was one household figure, split by reported income, so
    all 20,000 landed on the reporting fund. Selling both then taxed the non-reporting
    fund's 20,000 rise in full a second time.
    """
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))],
        accounts=[
            Account(
                id=1,
                household_id=1,
                name="Cash",
                kind=AccountKind.CASH,
                tax_treatment=BANK,
                manual_value=Decimal(1_000),
            ),
            Account(
                id=2,
                household_id=1,
                name="UCITS",
                kind=AccountKind.EQUITY,
                tax_treatment=INVESTMENT,
                manual_value=Decimal(100_000),
            ),
            Account(
                id=3,
                household_id=1,
                name="US ETF",
                kind=AccountKind.EQUITY,
                tax_treatment=NONREPORTING,
                manual_value=Decimal(100_000),
            ),
        ],
        cash_flows=[],
        milestones=[],
        start=TODAY,
    )
    run = _open_run(plan, n_runs=1, tax_overrides=None, regime=None)
    run.tax_year.income[2] = np.array([2_000.0])
    run.tax_year.growth[2] = np.array([8_000.0])
    run.tax_year.growth[3] = np.array([20_000.0])
    s = _state(
        balances_by_treatment={
            INVESTMENT: np.array([100_000.0]),
            NONREPORTING: np.array([100_000.0]),
        },
        income_by_treatment={INVESTMENT: np.array([2_000.0])},
        value_growth_by_treatment={
            INVESTMENT: np.array([8_000.0]),
            NONREPORTING: np.array([20_000.0]),
        },
    )
    _step_up_basis(run, run.regime.annual_basis_step_up(s))
    assert float(run.basis[2][0]) == pytest.approx(102_000.0)
    assert float(run.basis[3][0]) == pytest.approx(118_000.0)


def test_a_falling_year_still_steps_up_a_non_reporting_fund_s_basis() -> None:
    """KESt on the 10% floor is charged in a down year, so the basis rises by that base.

    With no income and no positive growth the step-up had no share to split on, so the
    charged base never reached the basis and the same euros were taxed again at sale.
    """
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))],
        accounts=[
            Account(
                id=1,
                household_id=1,
                name="Cash",
                kind=AccountKind.CASH,
                tax_treatment=BANK,
                manual_value=Decimal(1_000),
            ),
            Account(
                id=2,
                household_id=1,
                name="US ETF",
                kind=AccountKind.EQUITY,
                tax_treatment=NONREPORTING,
                manual_value=Decimal(100_000),
                cost_basis=Decimal(100_000),
            ),
        ],
        cash_flows=[],
        milestones=[],
        start=TODAY,
    )
    run = _open_run(plan, n_runs=1, tax_overrides=None, regime=None)
    run.tax_year.growth[2] = np.array([-5_000.0])
    s = _state(
        balances_by_treatment={NONREPORTING: np.array([95_000.0])},
        value_growth_by_treatment={NONREPORTING: np.array([-5_000.0])},
    )
    step_up = run.regime.annual_basis_step_up(s)[NONREPORTING, None]
    assert step_up[0] == pytest.approx(9_500.0)
    _step_up_basis(run, {(NONREPORTING, None): step_up})
    assert float(run.basis[2][0]) == pytest.approx(109_500.0)


def _austrian_plan(*, cash_yield: float = 0.0) -> PlanInput:
    """A wholly Austrian household that must sell to live, so KESt actually fires."""
    plan = _vienna_plan()
    return PlanInput(
        household=Household(id=1, name="Test", tax_country="AT", fiscal_partners=False),
        people=plan.people,
        accounts=[
            plan.accounts[0].model_copy(
                update={"tax_treatment": "at.none", "distribution_yield": cash_yield}
            ),
            plan.accounts[1].model_copy(
                # A reporting fund with a deemed distribution, so there is a step-up to
                # misallocate in the first place.
                update={"tax_treatment": "at.investment", "distribution_yield": 0.02}
            ),
        ],
        cash_flows=[f for f in plan.cash_flows if f.kind is CashFlowKind.EXPENSE],
        milestones=[],
        start=plan.start,
        assumptions=plan.assumptions,
    )


def test_an_untaxed_yielding_account_does_not_absorb_the_basis_step_up() -> None:
    """The step-up belongs to the accounts whose withdrawal the regime taxes.

    An `at.none` account earns income the Austrian regime never charges, so it creates no
    acquisition cost. Spreading part of the step-up onto it starves the investment
    account's basis and overstates the KESt due at sale.
    """
    quiet = project(_austrian_plan())
    yielding = project(_austrian_plan(cash_yield=0.03))
    assert float(quiet.tax_paid["withdrawal_tax"][0].sum()) > 0.0
    assert float(yielding.tax_paid["withdrawal_tax"][0].sum()) == pytest.approx(
        float(quiet.tax_paid["withdrawal_tax"][0].sum())
    )


def _non_reporting_plan(fund_yield: float) -> PlanInput:
    plan = _austrian_plan()
    fund = plan.accounts[1].model_copy(
        update={"tax_treatment": NONREPORTING, "distribution_yield": fund_yield}
    )
    return replace(plan, accounts=[plan.accounts[0], fund])


def test_a_non_reporting_fund_without_reported_yields_still_steps_up_its_basis() -> None:
    """The lump-sum estimate is charged whatever the fund reports, so it must raise the basis.

    The step-up used to be split only across accounts with a declared yield, so a
    non-reporting fund reporting nothing had its estimate charged every year and then the
    same euros charged again as gain at sale. A vanishing yield must not change the answer.
    """
    silent = project(_non_reporting_plan(0.0))
    trace = project(_non_reporting_plan(1e-9))
    assert float(silent.tax_paid["withdrawal_tax"][0].sum()) > 0.0
    assert float(silent.tax_paid["withdrawal_tax"][0].sum()) == pytest.approx(
        float(trace.tax_paid["withdrawal_tax"][0].sum()), abs=0.01
    )


def test_a_return_trip_reopens_the_dutch_actual_return_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NL -> AT -> NL: the first Dutch year back is taxed on that year's gain only.

    Austria counts no actual-return base, so the base carried out of the Austrian years
    was zero and the first December back taxed the whole portfolio as one year's gain.
    The gain the Dutch regime is handed must be exactly the investment account's growth
    that year: it only receives deposits, so nothing else moves its value.
    """
    plan = _vienna_plan()
    back = Milestone(
        id=2,
        household_id=1,
        label="back home",
        on_date=date(2029, 1, 1),
        params=ChangeTaxResidence(country="NL", retag=_TO_NL),
    )
    seen: dict[int, YearState] = {}

    class _Watching(NLTaxRegime):
        def annual_investment_tax(self, s: YearState, cfg: NLTaxConfig) -> np.ndarray:
            seen.setdefault(s.year, s)
            return super().annual_investment_tax(s, cfg)

    real_regime_for = vuurtoren.engine.run.regime_for

    def watching_regime_for(c: str) -> TaxRegime:
        return _Watching() if c == "NL" else real_regime_for(c)

    # The opening regime and the move's both resolve through `regime_for`.
    monkeypatch.setattr(vuurtoren.engine.run, "regime_for", watching_regime_for)
    monkeypatch.setattr(vuurtoren.engine.milestones, "regime_for", watching_regime_for)
    project(replace(plan, milestones=[*plan.milestones, back]))
    first_year_back = seen[2029]
    growth = sum(
        (
            m.value_growth.get("nl.box3_investment", np.zeros(1))
            for m in first_year_back.by_owner.values()
        ),
        start=np.zeros(1),
    )
    assert first_year_back.investment_gain is not None
    assert float(growth[0]) > 0.0
    # rel=1e-12: the same float sums taken in two orders, far below a euro.
    assert float(first_year_back.investment_gain[0]) == pytest.approx(float(growth[0]), rel=1e-12)


def test_bank_interest_is_taxed_without_a_distribution_yield() -> None:
    """A deposit's interest is its growth: KESt at 25 % falls due on it every year.

    The bank base was read from the distribution-yield income map, which a cash account
    never fills, so 200,000 at 3 % paid no tax at all.
    """
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))],
        accounts=[
            Account(
                id=1,
                household_id=1,
                name="Cash",
                kind=AccountKind.CASH,
                tax_treatment=BANK,
                manual_value=Decimal(200_000),
                return_assumption=0.03,
            )
        ],
        # On a high income, so the Regelbesteuerungsoption does not refund the 25%.
        cash_flows=_salary_spent(owner=None),
        milestones=[],
        start=TODAY,
        assumptions=Assumptions(inflation=0.0),
    )
    first_year = float(project(plan).tax_paid["investment_tax"][0][0])
    # A return_assumption compounds monthly at r/12 (CONTRIBUTING, the two rates).
    interest = 200_000 * ((1 + 0.03 / 12) ** 12 - 1)
    assert first_year == pytest.approx(0.25 * interest, rel=1e-6)


# --- the Regelbesteuerungsoption, § 27a Abs 5 EStG ---


def _salary_spent(owner: int | None, monthly: int = 8_000) -> list[CashFlow]:
    """A salary, by default high enough that 25% beats the tariff, spent in full."""
    return [
        CashFlow(
            id=i,
            household_id=1,
            owner_person_id=owner if kind is CashFlowKind.INCOME else None,
            label=kind.value,
            amount_monthly=Decimal(monthly),
            kind=kind,
            inflation_linked=False,
        )
        for i, kind in enumerate((CashFlowKind.INCOME, CashFlowKind.EXPENSE), start=1)
    ]


def _net(regime: ATTaxRegime, s: YearState, cfg: ATTaxConfig) -> np.ndarray:
    """The year's KESt after the option: the annual charge less what the option refunds."""
    return regime.annual_investment_tax(s, cfg) - sum(regime.annual_refund(s, cfg))


def _person_state(
    *,
    other_net: float,
    owned: TreatmentMaps | None = None,
    joint: TreatmentMaps | None = None,
    partner_net: float | None = None,
) -> YearState:
    """Person 1 owns `owned` and earns `other_net`; a partner exists if `partner_net` is set."""
    by_owner = {1: owned or TreatmentMaps(), None: joint or TreatmentMaps()}
    income = {1: np.array([other_net])}
    if partner_net is not None:
        by_owner[2] = TreatmentMaps()
        income[2] = np.array([partner_net])
    return _state(by_owner=by_owner, income_by_person=income)


def _tariff_on(capital: float, *, other_gross: float = 0.0) -> float:
    other = np.array([other_gross])
    return float((income_tax_array(other + capital, cfg=CFG) - income_tax_array(other, cfg=CFG))[0])


def _breakeven() -> float:
    """The capital income, with nothing else, at which the tariff costs exactly 27.5%."""
    low, high = 30_000.0, 200_000.0
    for _ in range(60):
        mid = (low + high) / 2
        low, high = (mid, high) if _tariff_on(mid) < 0.275 * mid else (low, mid)
    return low


@pytest.mark.parametrize(
    ("other_net", "capital", "expected"),
    [
        # No other income: 10,000 sits in the 0% band, so the option refunds all KESt.
        pytest.param(0.0, 10_000.0, 0.0, id="low-income-option-wins"),
        # 18,000 reaches into the 20% band: 20% of what passes 13,539, well under 27.5%.
        pytest.param(0.0, 18_000.0, 0.20 * (18_000.0 - 13_539.0), id="low-income-20pct-band"),
        # On top of 80,000 take-home every euro is taxed at 48% or more: KESt stays.
        pytest.param(80_000.0, 10_000.0, 2_750.0, id="high-income-kest-stays"),
    ],
)
def test_the_tariff_replaces_kest_only_when_it_is_cheaper(
    other_net: float, capital: float, expected: float
) -> None:
    """Each person pays the lower of 27.5% and the tariff on their capital income."""
    s = _person_state(
        other_net=other_net, owned=TreatmentMaps(income={INVESTMENT: np.array([capital])})
    )
    assert _net(ATTaxRegime(), s, CFG)[0] == pytest.approx(expected)


@pytest.mark.parametrize(("offset", "option_wins"), [(-500.0, True), (0.0, False), (500.0, False)])
def test_the_option_stops_paying_at_the_breakeven(offset: float, option_wins: bool) -> None:  # noqa: FBT001
    """Below the breakeven the tariff is cheaper; at and above it, 27.5% is."""
    capital = _breakeven() + offset
    s = _person_state(other_net=0.0, owned=TreatmentMaps(income={INVESTMENT: np.array([capital])}))
    charge = _net(ATTaxRegime(), s, CFG)[0]
    if option_wins:
        assert charge == pytest.approx(_tariff_on(capital))
        assert charge < 0.275 * capital
    else:
        assert charge == pytest.approx(0.275 * capital, abs=0.01)


def test_the_option_covers_bank_interest_and_sale_gains_all_or_nothing() -> None:
    """One election over everything at a special rate: 25% interest, 27.5% income, sales.

    The sale's KESt was charged when it happened, so its share of the saving comes back
    as a refund of that sale tax.
    """
    owned = TreatmentMaps(
        value_growth={BANK: np.array([2_000.0])},
        income={INVESTMENT: np.array([3_000.0])},
        realized_gains={INVESTMENT: np.array([5_000.0])},
    )
    s = _person_state(other_net=0.0, owned=owned)
    annual_kest = 0.25 * 2_000.0 + 0.275 * 3_000.0
    sale_kest = 0.275 * 5_000.0
    assert _net(ATTaxRegime(), s, CFG)[0] == pytest.approx(_tariff_on(10_000.0) - sale_kest)
    assert _tariff_on(10_000.0) == 0.0
    assert annual_kest > 0.0


def test_the_option_is_per_person_and_a_joint_account_is_split_equally() -> None:
    """Austria assesses each person; the high earner's capital cannot use the other's band.

    A jointly held account's income is split equally, as the model records no shares.
    """
    high_earner_owns = _person_state(
        other_net=80_000.0,
        owned=TreatmentMaps(income={INVESTMENT: np.array([10_000.0])}),
        partner_net=0.0,
    )
    assert _net(ATTaxRegime(), high_earner_owns, CFG)[0] == pytest.approx(2_750.0)

    joint = _person_state(
        other_net=80_000.0,
        joint=TreatmentMaps(income={INVESTMENT: np.array([10_000.0])}),
        partner_net=0.0,
    )
    # The high earner's half keeps KESt; the partner's half falls in the 0% band.
    assert _net(ATTaxRegime(), joint, CFG)[0] == pytest.approx(1_375.0)


def test_a_household_with_no_known_people_keeps_kest() -> None:
    """With no person to assess, there is no tariff to compare with: 27.5% stands."""
    s = _state(income_by_treatment={INVESTMENT: np.array([10_000.0])})
    assert _net(ATTaxRegime(), s, CFG)[0] == pytest.approx(2_750.0)


def test_a_projection_refunds_kest_to_a_person_with_no_other_income() -> None:
    """The engine hands each person's income to the regime, so the option reaches a plan.

    The same deposit with a salary on top keeps its 25%.
    """
    cash = Account(
        id=1,
        household_id=1,
        name="Cash",
        kind=AccountKind.CASH,
        tax_treatment=BANK,
        owner_person_id=1,
        manual_value=Decimal(200_000),
        return_assumption=0.03,
    )
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))],
        accounts=[cash],
        cash_flows=[],
        milestones=[],
        start=TODAY,
        assumptions=Assumptions(inflation=0.0),
    )
    interest = 200_000 * ((1 + 0.03 / 12) ** 12 - 1)
    alone = float(project(plan).tax_paid["investment_tax"][0][0])
    earning = float(
        project(replace(plan, cash_flows=_salary_spent(owner=1))).tax_paid["investment_tax"][0][0]
    )
    assert alone == pytest.approx(0.0, abs=1e-6)
    assert earning == pytest.approx(0.25 * interest, rel=1e-6)


def test_the_option_refunds_only_kest_charged_after_a_move_to_austria() -> None:
    """Sales made while still Dutch paid no KESt, so the option has nothing to refund on them.

    A spending-only household sells all year and moves in July. Its comparison counts
    only the Austrian months' sale gains, so the refund never exceeds the KESt charged.
    """
    dutch = _drawdown(_vienna_plan(), "NL", _TO_NL)
    move = _move("AT", _TO_AT).model_copy(update={"on_date": date(2026, 7, 1)})
    p = project(replace(dutch, milestones=[move]))
    # Refunded in full, and no more: the year's sale tax nets to zero, not below.
    assert p.tax_paid["withdrawal_tax"][0][0] == pytest.approx(0.0, abs=0.01)
    earning = replace(dutch, milestones=[move], cash_flows=[*dutch.cash_flows, *_salary_spent(1)])
    assert project(earning).tax_paid["withdrawal_tax"][0][0] > 0.0


def test_the_option_never_refunds_a_non_reporting_charge_that_was_not_made() -> None:
    """Each holder's lump-sum estimate is their own, and the option compares against it.

    One fund rose 10,000 and the other fell 5,000. Estimating on the household's sum hid
    the falling fund's 10% floor, so the option refunded more than was charged.
    """
    s = _state(
        by_owner={
            1: TreatmentMaps(
                balances={NONREPORTING: np.array([50_000.0])},
                value_growth={NONREPORTING: np.array([10_000.0])},
            ),
            2: TreatmentMaps(
                balances={NONREPORTING: np.array([50_000.0])},
                value_growth={NONREPORTING: np.array([-5_000.0])},
            ),
        },
    )
    regime = ATTaxRegime()
    # 90% of 10,000 for one, the 10% floor of 50,000 for the other.
    assert _net(regime, s, CFG)[0] == pytest.approx(0.275 * 14_000.0)
    with_people = replace(s, income_by_person={1: _zeros(), 2: _zeros()})
    assert _net(regime, with_people, CFG)[0] == pytest.approx(0.0)


_AMOUNT = st.floats(-60_000.0, 60_000.0, allow_nan=False)
_INCOME = st.floats(0.0, 150_000.0, allow_nan=False)
_TREATED = st.sampled_from([BANK, INVESTMENT, NONREPORTING])


def _maps(draw: st.DrawFn) -> TreatmentMaps:
    keys = draw(st.sets(_TREATED, max_size=3))
    return TreatmentMaps(
        balances={k: np.array([abs(draw(_AMOUNT))]) for k in keys},
        income={k: np.array([draw(_AMOUNT)]) for k in keys},
        fund_realized_gains={k: np.array([draw(_AMOUNT)]) for k in keys},
        value_growth={k: np.array([draw(_AMOUNT)]) for k in keys},
        realized_gains={k: np.array([draw(_AMOUNT)]) for k in keys if k != BANK},
    )


@st.composite
def _households(draw: st.DrawFn) -> YearState:
    owners = {1: _maps(draw), 2: _maps(draw), None: _maps(draw)}
    people = draw(st.sets(st.sampled_from([1, 2])))
    return _state(
        by_owner=owners,
        income_by_person={p: np.array([draw(_INCOME)]) for p in people},
        months=draw(st.integers(1, 12)),
    )


_SPLIT_FUNDS = _state(
    by_owner={
        1: TreatmentMaps(
            balances={NONREPORTING: np.array([50_000.0])},
            value_growth={NONREPORTING: np.array([10_000.0])},
        ),
        2: TreatmentMaps(
            balances={NONREPORTING: np.array([50_000.0])},
            value_growth={NONREPORTING: np.array([-5_000.0])},
        ),
    },
    income_by_person={1: _zeros(), 2: _zeros()},
)


@given(_households())
@example(_SPLIT_FUNDS)
@settings(max_examples=300, deadline=None)
def test_the_option_never_refunds_more_kest_than_the_year_charged(s: YearState) -> None:
    """The saving lies between zero and the KESt charged: annual, plus every sale pool."""
    regime = ATTaxRegime()
    charged = _net(regime, replace(s, income_by_person={}), CFG)[0]
    for maps in s.by_owner.values():
        for k in (INVESTMENT, NONREPORTING):
            charged += max(0.0, maps.realized_gains.get(k, _zeros())[0]) * float(CFG.kest_rate)
    saving = _net(regime, replace(s, income_by_person={}), CFG)[0] - _net(regime, s, CFG)[0]
    assert -1e-6 <= saving <= charged + 1e-6


def test_a_sale_loss_offsets_the_years_dividends_inside_the_option() -> None:
    """§ 27 Abs 8 EStG nets 27.5% income within the year, so a loss shrinks the tariff base.

    Dividends of 5,000 and a sale loss of 5,000 leave nothing to tax at the tariff, even on
    top of an income in the 40% band; the 1,375 KESt on the dividends comes back.
    """
    owned = TreatmentMaps(
        income={INVESTMENT: np.array([5_000.0])},
        realized_gains={INVESTMENT: np.array([-5_000.0])},
    )
    s = _person_state(other_net=40_000.0, owned=owned)
    assert _net(ATTaxRegime(), s, CFG)[0] == pytest.approx(0.0)


def test_a_child_does_not_take_a_share_of_a_joint_account() -> None:
    """A joint account is split over the adults; a child's empty band is not theirs to use."""
    adults = [
        Person(id=i, household_id=1, name=n, birth_date=date(1980, 1, 1))
        for i, n in ((1, "A"), (2, "B"))
    ]
    child = Person(id=3, household_id=1, name="C", birth_date=date(2020, 1, 1))
    cash = Account(
        id=1,
        household_id=1,
        name="Cash",
        kind=AccountKind.CASH,
        tax_treatment=BANK,
        manual_value=Decimal(2_000_000),
        return_assumption=0.03,
    )
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=adults,
        accounts=[cash],
        cash_flows=[],
        milestones=[],
        start=TODAY,
        assumptions=Assumptions(inflation=0.0),
    )
    two = project(plan).tax_paid["investment_tax"][0][0]
    with_child = project(replace(plan, people=[*adults, child])).tax_paid["investment_tax"][0][0]
    assert with_child == pytest.approx(two)
    alone = project(replace(plan, people=[child])).tax_paid["investment_tax"][0][0]
    interest = 2_000_000 * ((1 + 0.03 / 12) ** 12 - 1)
    assert alone == pytest.approx(0.25 * interest, rel=1e-6)


def test_a_part_year_compares_annual_figures() -> None:
    """A plan that starts in July compares a year's income with a year's tariff.

    3,000 a month is in the 40% band over a year, so 25% stands. Half a year of it against
    the full year's bands once read as the 20% band, and the tariff won.
    """
    cash = Account(
        id=1,
        household_id=1,
        name="Cash",
        kind=AccountKind.CASH,
        tax_treatment=BANK,
        owner_person_id=1,
        manual_value=Decimal(200_000),
        return_assumption=0.03,
    )
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))],
        accounts=[cash],
        cash_flows=_salary_spent(owner=1, monthly=3_000),
        milestones=[],
        start=date(2026, 7, 1),
        assumptions=Assumptions(inflation=0.0),
    )
    interest = 200_000 * ((1 + 0.03 / 12) ** 6 - 1)
    charged = float(project(plan).tax_paid["investment_tax"][0][0])
    assert charged == pytest.approx(0.25 * interest, rel=1e-6)


def test_the_what_if_without_rebalancing_removes_only_the_rebalance_s_gains() -> None:
    """The year's sale pools, less what the rebalance put in them: the sweep's 3,000 stays."""
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1990, 1, 1))],
        accounts=[
            Account(
                id=1,
                household_id=1,
                name="Equity",
                kind=AccountKind.EQUITY,
                tax_treatment=INVESTMENT,
                owner_person_id=1,
                manual_value=Decimal(100_000),
            )
        ],
        cash_flows=[],
        milestones=[],
        start=TODAY,
        assumptions=Assumptions(inflation=0.0),
    )
    ty = _TaxYear(1, [1], _zeros())
    key = (INVESTMENT, 1)
    ty.add_sale(key, np.array([4_000.0]), np.array([1_000.0]))
    ty.rebalance_pool_gain[key] = np.array([1_000.0])
    ty.add_sale(key, np.array([9_000.0]), np.array([3_000.0]))
    s, _ = ty.year_state(
        plan,
        {1: np.array([100_000.0])},
        _zeros(),
        HouseholdTax(residence=ATTaxRegime()),
        2026,
        without_rebalance=True,
    )
    assert s.by_owner[1].realized_gains[INVESTMENT][0] == pytest.approx(3_000.0)


def _december_rebalance(start: date) -> PlanInput:
    """One adult, no income, whose December rebalance realizes a 10,000 gain."""
    accounts = [
        Account(
            id=1,
            household_id=1,
            name="Equity",
            kind=AccountKind.EQUITY,
            tax_treatment=INVESTMENT,
            owner_person_id=1,
            manual_value=Decimal(100_000),
            cost_basis=Decimal(75_000),
        ),
        Account(
            id=2,
            household_id=1,
            name="Bonds",
            kind=AccountKind.BOND,
            tax_treatment=INVESTMENT,
            owner_person_id=1,
            manual_value=Decimal(0),
        ),
        Account(
            id=3,
            household_id=1,
            name="Cash",
            kind=AccountKind.CASH,
            tax_treatment="at.none",
            owner_person_id=1,
            manual_value=Decimal(0),
        ),
    ]
    rebalance = Milestone(
        id=1,
        household_id=1,
        label="rebalance",
        on_date=date(2026, 12, 1),
        params=Rebalance(equity_share=Decimal("0.6")),
    )
    return PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1980, 1, 1))],
        accounts=accounts,
        cash_flows=[],
        milestones=[rebalance],
        start=start,
        assumptions=Assumptions(inflation=0.0, cash_buffer_mode="off"),
    )


@pytest.mark.parametrize("start", [date(2026, 1, 1), date(2026, 7, 1), date(2026, 12, 1)])
def test_a_one_off_gain_is_refunded_whichever_month_the_plan_starts(start: date) -> None:
    """Only the other income is annualised: a sale happens once, whatever the start.

    Scaling the 10,000 gain up by 12 / months pushed it into the 20% band (July) or the
    top bands (December), and the refund shrank to nothing.
    """
    p = project(_december_rebalance(start))
    # 2,750 KESt at the sale, all of it refunded in December after the year's last sale.
    assert float(p.tax_paid["withdrawal_tax"][0][0]) == pytest.approx(0.0, abs=0.01)
    assert float(p.tax_paid["investment_tax"][0][0]) == pytest.approx(0.0, abs=0.01)
    earning = replace(_december_rebalance(start), cash_flows=_salary_spent(1))
    assert float(project(earning).tax_paid["withdrawal_tax"][0][0]) == pytest.approx(2_750.0)


@given(_households(), st.integers(1, 11))
@settings(max_examples=200, deadline=None)
def test_without_other_income_the_saving_does_not_depend_on_the_months(
    s: YearState, months: int
) -> None:
    """A part year annualises the other income only, so with none the months do not matter."""
    s = replace(s, income_by_person={p: _zeros() for p in s.income_by_person})
    regime = ATTaxRegime()
    full = _net(regime, replace(s, months=12), CFG)[0]
    part = _net(regime, replace(s, months=months), CFG)[0]
    assert part == pytest.approx(full, abs=1e-6)


def test_each_owner_s_non_reporting_fund_steps_up_by_its_own_charged_base() -> None:
    """The base charged to one owner raises that owner's fund, not the other's.

    A's fund fell and was charged on the 10% floor of 50,000; B's rose 10,000 and was
    charged on 90% of it. Spread household-wide by growth, all 14,000 landed on B's fund.
    """
    funds = [
        Account(
            id=i,
            household_id=1,
            name=f"US ETF {i}",
            kind=AccountKind.EQUITY,
            tax_treatment=NONREPORTING,
            owner_person_id=i,
            manual_value=Decimal(50_000),
            cost_basis=Decimal(50_000),
        )
        for i in (1, 2)
    ]
    cash = Account(
        id=3,
        household_id=1,
        name="Cash",
        kind=AccountKind.CASH,
        tax_treatment=BANK,
        manual_value=Decimal(1_000),
    )
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[
            Person(id=i, household_id=1, name=n, birth_date=date(1980, 1, 1))
            for i, n in ((1, "A"), (2, "B"))
        ],
        accounts=[cash, *funds],
        cash_flows=[],
        milestones=[],
        start=TODAY,
    )
    run = _open_run(plan, n_runs=1, tax_overrides=None, regime=None)
    run.tax_year.growth[1] = np.array([-5_000.0])
    run.tax_year.growth[2] = np.array([10_000.0])
    s = _state(
        by_owner={
            1: TreatmentMaps(
                balances={NONREPORTING: np.array([50_000.0])},
                value_growth={NONREPORTING: np.array([-5_000.0])},
            ),
            2: TreatmentMaps(
                balances={NONREPORTING: np.array([50_000.0])},
                value_growth={NONREPORTING: np.array([10_000.0])},
            ),
        },
    )
    _step_up_basis(run, run.regime.annual_basis_step_up(s))
    assert float(run.basis[1][0]) == pytest.approx(55_000.0)
    assert float(run.basis[2][0]) == pytest.approx(59_000.0)


def test_a_sale_after_the_close_is_not_refunded_by_next_year() -> None:
    """The December sweep after the close sells in the closing year's pool.

    That pool already netted it against March's 10,000 loss and charged nothing, so next
    year's option must not see the 5,000 gain and refund 1,375 of KESt nobody paid.
    """
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1980, 1, 1))],
        accounts=[
            Account(
                id=1,
                household_id=1,
                name="Equity",
                kind=AccountKind.EQUITY,
                tax_treatment=INVESTMENT,
                owner_person_id=1,
                manual_value=Decimal(100_000),
            )
        ],
        cash_flows=[],
        milestones=[],
        start=TODAY,
    )
    ty = _TaxYear(1, [1], _zeros())
    ty.record_sale(1, np.array([-10_000.0]))
    ty.add_sale((INVESTMENT, 1), np.array([20_000.0]), np.array([-10_000.0]))
    ty.close(_zeros())
    ty.record_sale(1, np.array([5_000.0]))
    ty.add_sale((INVESTMENT, 1), np.array([15_000.0]), np.array([5_000.0]))
    ty.close_payouts()
    s, _ = ty.year_state(
        plan, {1: np.array([100_000.0])}, _zeros(), HouseholdTax(residence=ATTaxRegime()), 2027
    )
    assert s.by_owner[1].realized_gains.get(INVESTMENT, _zeros())[0] == pytest.approx(0.0)
    # A citizenship overlay still counts it in the year it was recorded.
    assert s.by_person[1].owned.realized_gains[None][0] == pytest.approx(5_000.0)
    assert _net(ATTaxRegime(), s, CFG)[0] == pytest.approx(0.0)


def test_a_child_takes_no_share_of_the_income_a_payout_is_stacked_on() -> None:
    """The income flows nobody owns are shared among the adults for a payout too."""
    adult = Person(id=1, household_id=1, name="A", birth_date=date(1980, 1, 1))
    child = Person(id=2, household_id=1, name="C", birth_date=date(2020, 1, 1))
    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[adult, child],
        accounts=[],
        cash_flows=[],
        milestones=[],
        start=TODAY,
    )
    ty = _TaxYear(1, [], _zeros())
    ty.earn(None, 30_000.0)
    np.testing.assert_allclose(ty.income_of(1, plan, 2026), [30_000.0])
    np.testing.assert_allclose(ty.income_of(2, plan, 2026), [0.0])


def _project_keeping_run(plan: PlanInput, monkeypatch: pytest.MonkeyPatch) -> _Run:
    """Project `plan` and return its engine state, for the per-year rebalance figures."""
    kept: list[_Run] = []
    close = vuurtoren.engine.run._close_tax_year  # noqa: SLF001

    def keep(run: _Run, when: date) -> None:
        kept[:] = [run]
        close(run, when)

    monkeypatch.setattr(vuurtoren.engine.run, "_close_tax_year", keep)
    project(plan)
    return kept[0]


def _loss_then_gain(*, rebalance: bool) -> PlanInput:
    """No income: a January rebalance sells equity at a loss, the sweep bonds at a gain."""

    def held(i: int, name: str, kind: AccountKind, value: int, basis: int) -> Account:
        return Account(
            id=i,
            household_id=1,
            name=name,
            kind=kind,
            tax_treatment=INVESTMENT if kind is not AccountKind.CASH else "at.none",
            owner_person_id=1,
            manual_value=Decimal(value),
            cost_basis=Decimal(basis),
        )

    return PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1980, 1, 1))],
        accounts=[
            held(1, "Cash", AccountKind.CASH, 0, 0),
            held(2, "Equity", AccountKind.EQUITY, 50_000, 70_000),
            held(3, "Bonds", AccountKind.BOND, 100_000, 50_000),
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                owner_person_id=1,
                label="living",
                amount_monthly=Decimal(3_000),
                kind=CashFlowKind.EXPENSE,
                inflation_linked=False,
            )
        ],
        milestones=[
            Milestone(
                id=1,
                household_id=1,
                label="rebalance",
                on_date=date(2026, 1, 1),
                params=Rebalance(equity_share=Decimal(0)),
            )
        ]
        if rebalance
        else [],
        start=TODAY,
        assumptions=Assumptions(
            inflation=0.0,
            cash_buffer_mode="fixed",
            cash_buffer_fixed=Decimal(0),
            cash_sweep_order="safest_first",
        ),
    )


def test_a_rebalance_s_tax_is_what_it_adds_to_the_years_net_sale_tax(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rebalance's loss nets away the sweep's gain, so its share of the tax is nil.

    The pool charge was split by sale order and the refund by a with/without comparison,
    so the rebalance took +3,300 and the sweep's sales -3,300.
    """
    run = _project_keeping_run(_loss_then_gain(rebalance=True), monkeypatch)
    assert run.tax_paid["withdrawal_tax"][0, 0] == pytest.approx(0.0, abs=0.01)
    assert run.rebalance_tax[0, 0] == pytest.approx(0.0, abs=0.01)


def _rebalance_then_maybe_leave(*, leave: bool) -> PlanInput:
    """A March rebalance from 1:4 to 20% equity at a gain, and perhaps a June move to NL."""

    def held(i: int, kind: AccountKind, treatment: str, value: int, basis: int) -> Account:
        return Account(
            id=i,
            household_id=1,
            name=f"a{i}",
            kind=kind,
            tax_treatment=treatment,
            owner_person_id=1,
            manual_value=Decimal(value),
            cost_basis=Decimal(basis),
            return_assumption=0.0,
        )

    milestones = [
        Milestone(
            id=1,
            household_id=1,
            label="glide",
            on_date=date(2026, 3, 1),
            params=Rebalance(equity_share=Decimal("0.2")),
        )
    ]
    if leave:
        retag = {1: "nl.box3_bank", 2: "nl.box3_investment", 3: "nl.box3_investment"}
        milestones.append(
            Milestone(
                id=2,
                household_id=1,
                label="leave",
                on_date=date(2026, 6, 1),
                params=ChangeTaxResidence(country="NL", retag=retag),
            )
        )
    return PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1970, 1, 1))],
        accounts=[
            held(1, AccountKind.CASH, "at.none", 0, 0),
            held(2, AccountKind.EQUITY, INVESTMENT, 200_000, 80_000),
            held(3, AccountKind.BOND, INVESTMENT, 50_000, 50_000),
        ],
        cash_flows=[
            *_salary_spent(1, monthly=6000)[:1],
            CashFlow(
                id=2,
                household_id=1,
                owner_person_id=1,
                label="living",
                amount_monthly=Decimal(3000),
                kind=CashFlowKind.EXPENSE,
                inflation_linked=False,
            ),
        ],
        milestones=milestones,
        start=date(2026, 1, 1),
        assumptions=Assumptions(
            inflation=0.0, cash_buffer_mode="fixed", cash_buffer_fixed=Decimal(0)
        ),
    )


@pytest.mark.parametrize("leave", [False, True], ids=["stays", "leaves in June"])
def test_a_rebalance_keeps_its_kest_when_the_household_leaves_austria(
    leave: bool,  # noqa: FBT001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rebalance's KESt is its own whether or not a move follows it in the year.

    Recharged at December by the Dutch regime, which taxes no sale, the Austrian pool
    kept its whole charge with and without the rebalance: rebalance_tax 0 and the
    sweep's sales priced at 25,451.
    """
    run = _project_keeping_run(_rebalance_then_maybe_leave(leave=leave), monkeypatch)
    rebalance = run.rebalance_tax[0, 0]
    assert rebalance == pytest.approx(24_750.0, abs=0.01)  # 27.5% of 90,000 gain
    assert run.tax_paid["withdrawal_tax"][0, 0] - rebalance < 1_000.0


def test_a_loss_sold_after_the_close_is_not_refunded_twice() -> None:
    """The post-close sweep's loss lowers the pool's charge; the option refunds the rest.

    When the option refunded the year's sale KESt at the close, the post-close sale at a
    loss then had the pool give it back a second time: -893.53 for the year.
    """

    def held(
        i: int, kind: AccountKind, treatment: str, owner: int, value: int, basis: int, unlock: date
    ) -> Account:
        return Account(
            id=i,
            household_id=1,
            name=f"a{i}",
            kind=kind,
            tax_treatment=treatment,
            owner_person_id=owner,
            manual_value=Decimal(value),
            cost_basis=Decimal(basis),
            liquid_from=unlock,
        )

    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="AT"),
        people=[
            Person(id=1, household_id=1, name="A", birth_date=date(1980, 1, 1)),
            Person(id=2, household_id=1, name="C", birth_date=date(2020, 1, 1)),
        ],
        accounts=[
            held(1, AccountKind.CASH, "at.none", 1, 2_000, 2_000, TODAY),
            held(2, AccountKind.EQUITY, INVESTMENT, 1, 100_000, 90_000, TODAY),
            held(3, AccountKind.BOND, INVESTMENT, 1, 0, 0, TODAY),
            held(4, AccountKind.EQUITY, INVESTMENT, 1, 100_000, 200_000, date(2026, 12, 1)),
            # A child's fund whose annual KESt the December close debits from the cash.
            held(5, AccountKind.EQUITY, NONREPORTING, 2, 300_000, 300_000, date(2040, 1, 1)),
        ],
        cash_flows=[],
        milestones=[
            Milestone(
                id=1,
                household_id=1,
                label="rebalance",
                on_date=date(2026, 6, 1),
                params=Rebalance(equity_share=Decimal("0.5")),
            )
        ],
        start=TODAY,
        assumptions=Assumptions(
            inflation=0.0, cash_buffer_mode="fixed", cash_buffer_fixed=Decimal(0)
        ),
    )
    assert project(plan).tax_paid["withdrawal_tax"][0, 0] == pytest.approx(0.0, abs=0.01)


@pytest.mark.parametrize("share", ["0.2", "0.9"])
@pytest.mark.parametrize("basis", [50_000, 150_000])
def test_in_a_move_year_the_sweep_s_sale_tax_is_never_negative(
    share: str, basis: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Dutch rebalance, a move to Austria, an Austrian rebalance: the sweep pays >= 0."""

    def held(i: int, kind: AccountKind, treatment: str, value: int, cost: int) -> Account:
        return Account(
            id=i,
            household_id=1,
            name=f"a{i}",
            kind=kind,
            tax_treatment=treatment,
            owner_person_id=1,
            manual_value=Decimal(value),
            cost_basis=Decimal(cost),
        )

    def step(i: int, on: date, params: Rebalance | ChangeTaxResidence) -> Milestone:
        return Milestone(id=i, household_id=1, label=f"m{i}", on_date=on, params=params)

    plan = PlanInput(
        household=Household(id=1, name="T", tax_country="NL"),
        people=[Person(id=1, household_id=1, name="A", birth_date=date(1980, 1, 1))],
        accounts=[
            held(1, AccountKind.CASH, "nl.box3_bank", 0, 0),
            held(2, AccountKind.EQUITY, "nl.box3_investment", 100_000, basis),
            held(3, AccountKind.BOND, "nl.box3_investment", 100_000, 60_000),
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                owner_person_id=1,
                label="living",
                amount_monthly=Decimal(2_000),
                kind=CashFlowKind.EXPENSE,
                inflation_linked=False,
            )
        ],
        milestones=[
            step(1, date(2026, 2, 1), Rebalance(equity_share=Decimal("0.6"))),
            step(
                2,
                date(2026, 4, 1),
                ChangeTaxResidence(
                    country="AT", retag={1: "at.none", 2: INVESTMENT, 3: INVESTMENT}
                ),
            ),
            step(3, date(2026, 9, 1), Rebalance(equity_share=Decimal(share))),
        ],
        start=TODAY,
        assumptions=Assumptions(
            inflation=0.0, cash_buffer_mode="fixed", cash_buffer_fixed=Decimal(0)
        ),
    )
    run = _project_keeping_run(plan, monkeypatch)
    sweep = run.tax_paid["withdrawal_tax"][0, 0] - run.rebalance_tax[0, 0]
    assert sweep >= -0.01
