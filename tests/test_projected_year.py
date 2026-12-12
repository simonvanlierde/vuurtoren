"""One projected year of a fictional household, every tax line worked out outside the engine.

Alex (born 1968-03-10, no fiscal partner, no home) in calendar year 2026. The expected
figures were worked out by hand, in `Decimal`, from the published 2026 tables, without
importing the engine; each test carries its derivation.

Sources, read 2026-11-30:
- Box 3 rates, debt threshold, heffingsvrij vermogen, 36%, and the share rounded to three
  decimals: https://www.belastingdienst.nl/wps/wcm/connect/nl/box-3/content/berekening-box-3-inkomen-2026
- Box 1 brackets: https://www.belastingdienst.nl/wps/wcm/connect/bldcontentnl/belastingdienst/prive/inkomstenbelasting/heffingskortingen_boxen_tarieven/boxen_en_tarieven/box_1/box_1
- Algemene heffingskorting and arbeidskorting: https://www.belastingdienst.nl/wps/wcm/connect/fisin/fisin2026/heffingskortingen

The engine assesses Box 3 on the 31 December balances rather than the 1 January peildatum
(documented in `engine.tax_year._close_tax_year`), so the hand calculation uses the same balances;
the 1 January figure is in the first test's comment.
"""

from datetime import date
from decimal import Decimal

import pytest

from test_engine import simple_plan
from vuurtoren.domain import Account, AccountKind, Assumptions, CashFlow, CashFlowKind, Person
from vuurtoren.engine import project

ALEX = Person(id=1, household_id=1, name="Alex", birth_date=date(1968, 3, 10))
START = date(2026, 1, 1)


def _account(
    id_: int, name: str, kind: AccountKind, treatment: str, value: int, **kw: object
) -> Account:
    return Account(
        id=id_,
        household_id=1,
        owner_person_id=1,
        name=name,
        kind=kind,
        tax_treatment=treatment,
        manual_value=Decimal(value),
        return_assumption=kw.pop("return_assumption", 0.0),  # ty: ignore[invalid-argument-type]
        **kw,  # ty: ignore[invalid-argument-type]
    )


def test_box3_for_savings_investments_and_a_loan() -> None:
    """Box 3 on 80.000 savings, 120.000 of shares growing at 10% and a 20.000 loan.

    Shares: 120.000 x (1 + 0.10/12)^12 = 132.565,57 on 31 December (the 10% is nominal,
    compounded monthly: CONTRIBUTING "two kinds of rate"). Then, per the Belastingdienst:
      rendement  = 80.000 x 1,28% + 132.565,57 x 6,00% - (20.000 - 3.800) x 2,70%
                 = 1.024,00 + 7.953,93 - 437,40 = 8.540,53
      grondslag  = 80.000 + 132.565,57 - 16.200 = 196.365,57   (rendementsgrondslag)
      share      = (196.365,57 - 59.357) / 196.365,57 = 69,772% (rounded to 3 decimals)
      voordeel   = 8.540,53 x 0,69772 = 5.958,90
    Tegenbewijs cannot lower it: the actual return is the 12.565,57 gain on the shares.
      tax        = 5.958,90 x 36% = 2.145,20
    (On the 1 January peildatum the statute names: 1.897,92.)
    """
    plan = simple_plan(
        start=START,
        assumptions=Assumptions(cash_buffer_mode="off"),
        people=[ALEX],
        accounts=[
            _account(1, "Savings", AccountKind.CASH, "nl.box3_bank", 80000),
            _account(
                2,
                "Shares",
                AccountKind.EQUITY,
                "nl.box3_investment",
                120000,
                cost_basis=Decimal(120000),
                return_assumption=0.10,
            ),
            _account(3, "Loan", AccountKind.DEBT, "nl.box3_debt", -20000),
        ],
    )
    run = project(plan)
    assert float(run.components["liquid_investments"][0, 12]) == pytest.approx(132565.57, abs=0.01)
    assert float(run.tax_paid["investment_tax"][0, 0]) == pytest.approx(2145.20, abs=1.0)
    assert float(run.tax_paid["withdrawal_tax"][0, 0]) == 0.0
    assert float(run.tax_paid["housing_adjustment"][0, 0]) == 0.0


def test_box1_and_box3_for_a_lijfrente_year_of_a_saver() -> None:
    """A 58-year-old living on a lijfrente: Box 1 on the payout, and no Box 3 owed.

    Alex has 30.000 in savings (below the 59.357 heffingsvrij vermogen: no Box 3 at all)
    and a 400.000 pension account unlocked from 2026-01-01, spending 2.500 a month. The
    cash buffer is held at 30.000, so the pension funds the spending; the year's gross
    payout is read off the pension balance, 42.851,76. As the payout is not arbeidsinkomen
    there is no arbeidskorting. Per the Belastingdienst, below AOW age:
      35,75% x 38.883                          = 13.900,67
      37,56% x (42.851,76 - 38.883)            =  1.490,67
      algemene heffingskorting 3.115 - 6,398% x (42.851,76 - 29.736) = 2.275,85
      tax = 13.900,67 + 1.490,67 - 2.275,85    = 13.115,49
    """
    plan = simple_plan(
        start=START,
        assumptions=Assumptions(cash_buffer_mode="fixed", cash_buffer_fixed=Decimal(30000)),
        people=[ALEX],
        accounts=[
            _account(1, "Savings", AccountKind.CASH, "nl.box3_bank", 30000),
            _account(
                2,
                "Lijfrente",
                AccountKind.PENSION,
                "nl.box1_pension",
                400000,
                liquid_from=date(2026, 1, 1),
            ),
        ],
        cash_flows=[
            CashFlow(
                id=1,
                household_id=1,
                owner_person_id=1,
                label="Living",
                kind=CashFlowKind.EXPENSE,
                amount_monthly=Decimal(2500),
                inflation_linked=False,
            )
        ],
    )
    run = project(plan)
    payout = 400000 - float(run.components["pension"][0, 12])
    assert payout == pytest.approx(42851.76, abs=0.01)
    assert float(run.tax_paid["withdrawal_tax"][0, 0]) == pytest.approx(13115.49, abs=0.05)
    assert float(run.tax_paid["investment_tax"][0, 0]) == 0.0


def test_a_savings_only_year_is_taxed_like_the_belastingdienst_example() -> None:
    """150.000 of savings paying 1,5% interest: the Belastingdienst's own example, via the engine.

    https://www.belastingdienst.nl/wps/wcm/connect/nl/box-3/content/berekening-box-3-inkomen-2026
    (tests/golden/box3/2026-savings-single.yaml) on the 1 January balance: 150.000 x 1,28%
    = 1.920; share (150.000 - 59.357) / 150.000 = 60,429%; voordeel 1.160; 36% = 417.
    The engine assesses the 31 December balance, 150.000 x (1 + 0,015/12)^12 = 152.265,53:
      rendement  = 152.265,53 x 1,28% = 1.949,00
      share      = (152.265,53 - 59.357) / 152.265,53 = 61,017%
      voordeel   = 1.949,00 x 0,61017 = 1.189,22
    The interest, 2.265,53, is above the voordeel, so the tegenbewijs cannot lower it.
      tax        = 1.189,22 x 36% = 428,12
    """
    plan = simple_plan(
        start=START,
        assumptions=Assumptions(cash_buffer_mode="off"),
        people=[ALEX],
        accounts=[
            _account(
                1, "Savings", AccountKind.CASH, "nl.box3_bank", 150000, return_assumption=0.015
            )
        ],
    )
    run = project(plan)
    assert float(run.tax_paid["investment_tax"][0, 0]) == pytest.approx(428.12, abs=0.05)


def test_savings_that_earn_nothing_owe_nothing_under_the_tegenbewijs() -> None:
    """150.000 of savings at 0% interest: a proven actual return of 0, so no Box 3."""
    plan = simple_plan(
        start=START,
        assumptions=Assumptions(cash_buffer_mode="off"),
        people=[ALEX],
        accounts=[_account(1, "Savings", AccountKind.CASH, "nl.box3_bank", 150000)],
    )
    assert float(project(plan).tax_paid["investment_tax"][0, 0]) == 0.0
