"""The § 6013(g) election: a joint return with a non-US spouse, against filing separately.

Expected amounts are worked out by hand from the 2026 figures of Rev. Proc. 2025-32 (joint:
standard deduction 32,200; 10 % to 24,800, 12 % to 100,800, 22 % to 211,400, 24 % to
403,550; long-term gains 0 % to 98,900, then 15 %; § 911 limit 132,900) and the § 1411(b)
threshold for a separate return, 125,000.
"""

from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np
import pytest
from hypothesis import given, strategies as st

from golden_plan import US_HOUSEHOLD, build_seeded_plan
from vuurtoren.domain import FilingStatus, Person, PlanInput, Scenario, ScenarioOverrides
from vuurtoren.engine import project
from vuurtoren.scenarios import apply_scenario
from vuurtoren.tax.config import defaults_for
from vuurtoren.tax.household import HouseholdTax
from vuurtoren.tax.nl.regime import NLTaxRegime
from vuurtoren.tax.overlay import PersonSlice, TreatmentMaps
from vuurtoren.tax.regime import YearState
from vuurtoren.tax.registry import overlays_for
from vuurtoren.tax.us.config import USTaxConfig
from vuurtoren.tax.us.federal import ftc, income, investment, pfic
from vuurtoren.tax.us.overlay import (
    _JOINT_SHARE,
    NON_PFIC,
    USCarry,
    USCitizenshipOverlay,
    _combined,
)
from vuurtoren.tax.us.residence import REGISTRY

if TYPE_CHECKING:
    from pathlib import Path

CFG = defaults_for("US", 2026, expect=USTaxConfig)

Amounts = dict[str | None, float]

SAM = Person(
    id=1,
    household_id=1,
    name="Sam",
    us_person=True,
    us_filing_status="married_filing_separately",
)
ALEX = Person(id=2, household_id=1, name="Alex")


def _one(x: float) -> np.ndarray:
    return np.array([x])


def _maps(
    income: Amounts | None = None, growth: Amounts | None = None, sold: Amounts | None = None
) -> TreatmentMaps:
    return TreatmentMaps(
        income={k: _one(v) for k, v in (income or {}).items()},
        value_growth={k: _one(v) for k, v in (growth or {}).items()},
        realized_gains={k: _one(v) for k, v in (sold or {}).items()},
    )


def _couple(
    sam: TreatmentMaps | None = None,
    alex: TreatmentMaps | None = None,
    joint: TreatmentMaps | None = None,
    *,
    earned: tuple[float, float] = (0.0, 0.0),
) -> PersonSlice:
    joint = joint or _maps()
    spouse = PersonSlice(2, alex or _maps(), joint, _one(earned[1]))
    return PersonSlice(1, sam or _maps(), joint, _one(earned[0]), spouse=spouse)


def _joint(residence: str = "XX") -> USCitizenshipOverlay:
    """The elected return. "XX" has no treaty, so no relief touches the arithmetic."""
    return USCitizenshipOverlay(person=SAM, residence=residence, spouse=ALEX)


def _charge(overlay: USCitizenshipOverlay, s: PersonSlice, residence_tax: float = 0.0) -> float:
    return float(overlay.annual_tax(s, CFG, residence_tax=_one(residence_tax), carry=None)[0][0])


def test_the_joint_return_taxes_both_spouses_income_and_a_joint_account_once() -> None:
    """Interest of 50,000, 30,000 and 20,000 jointly, beside Alex's excluded 100,000 wage.

    Taxable: 100,000 - 32,200 = 67,800. § 911(f): the tax on 167,800 less that on the
    excluded 100,000. On 167,800: 2,480 + 9,120 + 22 % of 67,000 = 26,340. On 100,000:
    2,480 + 12 % of 75,200 = 11,504. Due: 14,836.
    """
    s = _couple(
        _maps({None: 50_000.0}),
        _maps({None: 30_000.0}),
        _maps({None: 20_000.0}),
        earned=(0.0, 100_000.0),
    )
    assert _charge(_joint(), s) == pytest.approx(14_836.0)


def test_each_spouse_has_their_own_exclusion_limit() -> None:
    """Two wages of 150,000: 265,800 is excluded, not 132,900.

    Taxable: 300,000 - 265,800 - 32,200 = 2,000, stacked above 265,800 and so at 24 %.
    """
    assert _charge(_joint(), _couple(earned=(150_000.0, 150_000.0))) == pytest.approx(480.0)


def test_the_niit_stays_on_the_us_spouse_alone() -> None:
    """Reg. § 1.1411-2(a)(2)(iii)(A): separate threshold, own income, spouse not charged.

    Interest of 140,000 (Sam) and 200,000 (Alex). Income tax on 340,000 - 32,200 = 307,800:
    2,480 + 9,120 + 24,332 + 24 % of 96,400 = 59,068. NIIT: 3.8 % of 140,000 - 125,000 = 570.
    """
    s = _couple(_maps({None: 140_000.0}), _maps({None: 200_000.0}))
    assert _charge(_joint(), s) == pytest.approx(59_638.0)


def test_the_treaty_relieves_only_the_us_persons_us_source_gains() -> None:
    """Article 25(6) is for a US citizen abroad, so Alex's US-source gain earns no credit.

    Gains of 100,000 each: 200,000 - 32,200 = 167,800, of which 68,900 above the 0 % band
    at 15 % = 10,335. Half the income is re-sourced as foreign, so with ample Dutch tax the
    credit is half: 5,167.50 stays due.
    """
    s = _couple(_maps(sold={NON_PFIC: 100_000.0}), _maps(sold={NON_PFIC: 100_000.0}))
    assert _charge(_joint("NL"), s, residence_tax=1_000_000.0) == pytest.approx(5_167.5)


def test_one_spouses_fund_loss_does_not_use_the_others_inclusions() -> None:
    """§ 1296(a)(2) caps a loss at that stock's own inclusions, so the pools stay apart.

    Sam's fund rose 60,000 the year before; Alex's falls 60,000 now with none of its own.
    The year's 100,000 of interest is taxed whole: 67,800 is 2,480 + 12 % of 43,000 = 7,640.
    """
    overlay = _joint()
    rise = _couple(_maps(growth={pfic.MTM: 60_000.0}))
    _, carry = overlay.annual_tax(rise, CFG, residence_tax=_one(0.0), carry=None)
    fall = _couple(_maps({None: 100_000.0}), _maps(growth={pfic.MTM: -60_000.0}))

    due, after = overlay.annual_tax(fall, CFG, residence_tax=_one(0.0), carry=carry)

    assert float(due[0]) == pytest.approx(7_640.0)
    assert after.pfic_pool == pytest.approx(60_000.0)
    assert after.spouse_pfic_pool == pytest.approx(0.0)


def test_the_couple_shares_one_credit_bank() -> None:
    """Foreign tax unused on a joint return is the couple's, whoever's income comes next."""
    overlay = _joint()
    _, carry = overlay.annual_tax(_couple(), CFG, residence_tax=_one(10_000.0), carry=None)

    due, after = overlay.annual_tax(
        _couple(alex=_maps({None: 100_000.0})), CFG, residence_tax=_one(0.0), carry=carry
    )

    # 7,640 due, as above, all of it foreign-source and so all credited from the bank.
    assert float(due[0]) == pytest.approx(0.0)
    assert float(np.sum(after.credit_bank)) == pytest.approx(2_360.0)


def test_the_household_hands_the_joint_return_both_shares_of_the_residence_tax() -> None:
    """The composite gives the return the spouse's slice and the couple's whole Box 3."""
    sam, alex, joint = (
        TreatmentMaps(balances={"nl.box3_investment": _one(v)}) for v in (400e3, 200e3, 0.0)
    )
    state = YearState(
        year=2026,
        home_value=np.zeros(1),
        mortgage_interest_paid=np.zeros(1),
        fiscal_partners=True,
        by_owner={1: sam, 2: alex, None: joint},
        by_person={
            1: PersonSlice(1, _maps(), _maps(), _one(0.0)),
            2: PersonSlice(2, _maps(), _maps(), _one(0.0)),
        },
    )
    bare = HouseholdTax(residence=NLTaxRegime()).annual_investment_tax(state)
    overlays = overlays_for([SAM, ALEX], residence="NL", us_joint_return=True)

    _, closed = HouseholdTax(residence=NLTaxRegime(), overlays=overlays).close_year(state)

    assert float(bare[0]) > 0.0
    # No income, so no US tax: the whole credit input lands in the bank.
    assert closed.carries[0].credit_bank[-1] == pytest.approx(bare)


@pytest.mark.parametrize(
    "people",
    [
        [ALEX],
        [SAM],
        [SAM, ALEX, ALEX.model_copy(update={"id": 3})],
        [SAM, SAM.model_copy(update={"id": 2})],
        [SAM.model_copy(update={"us_filing_status": "single"}), ALEX],
        [SAM.model_copy(update={"us_filing_status": None}), ALEX],
    ],
)
def test_a_household_that_cannot_elect_is_refused(people: list[Person]) -> None:
    """Otherwise the scenario would show the unelected answer under the election's name."""
    with pytest.raises(ValueError, match=r"6013\(g\)"):
        overlays_for(people, residence="NL", us_joint_return=True)


def test_a_recorded_joint_status_says_the_spouse_is_left_out() -> None:
    """Without the election a joint status has no spouse income to tax; the panel says so."""
    recorded = SAM.model_copy(update={"us_filing_status": "married_filing_jointly"})
    plain = USCitizenshipOverlay(person=recorded, residence="NL")

    assert any("spouse's own income" in lim.en for lim in plain.limitations)
    assert not any("spouse's own income" in lim.en for lim in _joint("NL").limitations)


def _elect(plan: PlanInput) -> PlanInput:
    overrides = ScenarioOverrides(assumptions={"us_joint_return": True})
    scenario = Scenario(id=1, household_id=plan.household.id, name="Joint", overrides=overrides)
    return apply_scenario(plan, scenario)[0]


def test_the_scenario_override_projects_the_election(tmp_path: Path) -> None:
    """End to end: refused while the spouse's fund is unclassified, then a different line."""
    plan = build_seeded_plan(tmp_path, US_HOUSEHOLD, buy_house=False)
    with pytest.raises(ValueError, match="World equity index fund"):
        project(_elect(plan))

    classified = replace(
        plan,
        accounts=[
            a.model_copy(update={"overlay_treatment": pfic.MTM})
            if a.name == "World equity index fund"
            else a
            for a in plan.accounts
        ],
    )
    separate = project(classified).net_worth
    # Classifying the spouse's fund changes nothing on a separate return.
    np.testing.assert_array_equal(separate, project(plan).net_worth)
    assert not np.array_equal(separate, project(_elect(classified)).net_worth)


def _before_the_election_existed(
    s: PersonSlice, status: FilingStatus, residence: str, residence_tax: np.ndarray, carry: USCarry
) -> tuple[np.ndarray, tuple[np.ndarray, ...], np.ndarray]:
    """One person's return as it was computed when no election could be made."""
    share = _JOINT_SHARE[status]
    zero = np.zeros_like(s.earned_income)
    earned = s.earned_income
    paid = _combined(s.owned.income, s.joint.income, share)
    growth = _combined(s.owned.value_growth, s.joint.value_growth, share)
    sold = _combined(s.owned.realized_gains, s.joint.realized_gains, share)
    inclusion, pool = pfic.mark_to_market_inclusion(
        growth.get(pfic.MTM, zero),
        unreversed_inclusions=zero if carry.pfic_pool is None else carry.pfic_pool,
    )
    pfic_sold = pfic.sale_gain_after_step_up(sold.get(pfic.MTM, zero), unreversed_inclusions=pool)
    qualified = paid.get(NON_PFIC, zero)
    other = sum((v for k, v in paid.items() if k != NON_PFIC), start=zero.copy())
    long_term = sum((v for k, v in sold.items() if k != pfic.MTM), start=zero.copy())
    base = other + inclusion + pfic_sold
    taxable = income.taxable_income(earned, base, status=status, cfg=CFG)
    excluded = income.excluded_earned_income(earned, cfg=CFG)
    gross = income.ordinary_tax(taxable, excluded=excluded, status=status, cfg=CFG)
    spare = income.unused_deduction(earned, base, status=status, cfg=CFG)
    gross = gross + investment.preferential_tax(
        np.maximum(0.0, qualified + long_term - spare),
        ordinary_taxable=taxable + excluded,
        status=status,
        cfg=CFG,
    )
    nii = qualified + long_term + other + inclusion + pfic_sold
    niit = investment.net_investment_income_tax(
        nii, modified_agi=earned + nii, status=status, cfg=CFG
    )
    gains = sold.get(NON_PFIC, zero)
    treaty = REGISTRY.get(residence)
    relief = (
        treaty.relief(us_source_dividends=qualified, us_source_gains=gains, year=CFG.year)
        if treaty is not None
        else None
    )
    total = earned + nii
    due, bank = ftc.apply_credit(
        gross,
        foreign_tax_paid=residence_tax,
        foreign_source_income=total
        - excluded
        - (qualified + gains)
        + (relief.resourced if relief is not None else zero),
        total_income=total - excluded,
        carryforward=carry.credit_bank,
    )
    if relief is not None:
        due = np.maximum(due, np.minimum(relief.preserved_us_tax, gross))
    return due + niit, bank, pool


_amount = st.floats(0.0, 500_000.0)
_change = st.floats(-300_000.0, 300_000.0)
_holdings = st.builds(
    _maps,
    st.fixed_dictionaries({None: _amount, NON_PFIC: _amount, pfic.MTM: _amount}),
    st.fixed_dictionaries({pfic.MTM: _change}),
    st.fixed_dictionaries({None: _change, NON_PFIC: _change, pfic.MTM: _change}),
)


@given(
    owned=_holdings,
    joint=_holdings,
    earned=_amount,
    tax=_amount,
    carry=st.builds(lambda bank, pool: USCarry((_one(bank),), _one(pool)), _amount, _amount),
    status=st.sampled_from(["single", "married_filing_separately", "married_filing_jointly"]),
    residence=st.sampled_from(["NL", "XX"]),
)
def test_property_without_the_election_nothing_changed(
    owned: TreatmentMaps,
    joint: TreatmentMaps,
    earned: float,
    tax: float,
    carry: USCarry,
    status: FilingStatus,
    residence: str,
) -> None:
    """The default gives, to the last bit, the charge and carry of the unelected return."""
    s = PersonSlice(1, owned, joint, _one(earned))
    person = SAM.model_copy(update={"us_filing_status": status})
    ((_, overlay),) = overlays_for([person, ALEX], residence=residence, usd_to_eur=Decimal(1))

    due, after = overlay.annual_tax(s, CFG, residence_tax=_one(tax), carry=carry)
    expected, bank, pool = _before_the_election_existed(s, status, residence, _one(tax), carry)

    assert float(due[0]) == float(expected[0])
    assert [float(v[0]) for v in after.credit_bank] == [float(v[0]) for v in bank]
    assert float(after.pfic_pool[0]) == float(pool[0])
    assert after.spouse_pfic_pool is None
