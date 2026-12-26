"""`USCitizenshipOverlay` — the five federal pieces composed behind the seam.

`HouseholdTax` computes the residence tax first and hands it here as the foreign-tax-credit
input; this module turns one person's year into a US charge on top of it. Nothing under
`tax/us/federal/` knows about the Netherlands, and nothing here reads an `nl.*` key.

**The only cross-year state in the design is this overlay's `USCarry`** — the § 904(c)
credit bank and the § 1296 loss pool, both per run. `annual_tax` takes last year's carry
and returns the next one rather than holding it, so asking about the same year twice is
harmless and the caller decides which answer is the charged one. The carry is opaque to
everyone outside `tax/us/`: `HouseholdTax` stores it and hands it back, nothing reads it.
The federal modules stay pure functions of (year, state).

**The order is PFIC, ordinary, preferential, NIIT, then the credit.** Each step feeds the
next: the mark-to-market inclusion is ordinary income, ordinary taxable income is where
the preferential thresholds are read from, and the credit relieves everything except the
NIIT.

**Sourcing lives here, relief lives in `residence/`.** Which income is US-source is § 861
and § 865 — federal law, the same wherever the person lives — so this module decides it:
`us.non_pfic` is the retained US brokerage account and is US-source, everything else is
foreign-source already. What a treaty then does to that US-source income is the residence
layer's answer, looked up by the household's tax country. A residence with no treaty
module gets no relief and its US-source income is limited out of the credit, which is the
statute's own answer.

**The figures are USD and the engine's arrays are EUR, and this is where they meet.** The
whole config is translated once, at the top of `annual_tax`, so every federal module below
works in euros without knowing a rate exists. One boundary rather than five, and it is the
config that moves rather than the amounts — translating the thresholds is the same
arithmetic as translating the income and leaves far less to get backwards.

The rate is the *yearly average*, which is what § 986(a)(1)(A) requires for creditable
foreign taxes and what Publication 54 allows for income received evenly through the year.
A projection's income is annual with no dates inside it, so the average is both the
mandated rule and the only one it can honestly apply — the spot-rate-on-the-day rule for a
realization has no date to read. `Assumptions.usd_to_eur` carries the value and the
reasoning for holding it flat.

Two simplifications, each stated with its direction:

- **Income on `us.non_pfic` is treated as qualified dividends**, everything else as
  ordinary. That is right for a US-domiciled fund or individual stocks, which is what the
  key means; a non-qualified dividend classified this way would be undertaxed.
- **Every non-PFIC realized gain is treated as long-term**, so it meets the preferential
  ladder. A holding the cash sweep sells in a FIRE projection has almost always been held
  over a year; where it has not, a short-term gain is ordinary and this understates it.
"""

from dataclasses import dataclass, field, fields
from decimal import Decimal
from typing import TYPE_CHECKING

import numpy as np

from vuurtoren.domain import AccountKind
from vuurtoren.tax.regime import Limitation
from vuurtoren.tax.us.federal import ftc, income, investment, pfic
from vuurtoren.tax.us.residence import REGISTRY

if TYPE_CHECKING:
    from collections.abc import Sequence

    from vuurtoren.domain import Account, FilingStatus, Person
    from vuurtoren.tax.overlay import PersonSlice
    from vuurtoren.tax.us.config import USTaxConfig

_LIMITATIONS = (
    Limitation(
        direction="overstates",
        nl=(
            "De NIIT (3,8%) wordt zonder foreign tax credit berekend. Twee rechtszaken "
            "over het verdrag met Nederland lopen nog; winnen de belastingplichtigen, dan "
            "is de Amerikaanse belasting hier te hoog."
        ),
        en=(
            "The 3.8% NIIT is charged without a foreign tax credit. Two court cases on the "
            "Netherlands treaty are still open; if the taxpayers win, US tax here is too high."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Ongebruikte foreign tax credit schuift alleen door naar latere jaren, niet een "
            "jaar terug. Wat een carryback zou hebben teruggegeven, wacht hier of vervalt."
        ),
        en=(
            "Unused foreign tax credit only carries forward, not one year back. What a "
            "carryback would have refunded waits here, or expires."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Een vermogensverlies wordt niet doorgeschoven, en de aftrek van $3.000 van "
            "gewoon inkomen ontbreekt. Na een verliesjaar is de Amerikaanse belasting te hoog."
        ),
        en=(
            "A capital loss is not carried forward, and the $3,000 offset against ordinary "
            "income is missing. After a loss year, US tax is too high."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Altijd de standard deduction, nooit itemized deductions. Wie met itemized "
            "deductions meer kan aftrekken, betaalt hier te veel."
        ),
        en=(
            "Always the standard deduction, never itemised deductions. Anyone who could "
            "itemise more pays too much here."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Het verdrag laat de VS een minimum heffen. Dat minimum komt hier na de foreign "
            "tax credit terug, maar de credit-bank wordt verbruikt alsof het er niet was. Er "
            "blijft minder credit over voor latere jaren."
        ),
        en=(
            "The treaty's minimum US tax puts tax back, but the credit bank is drawn down as "
            "if it did not. Less credit is left for later years."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Het verdrag behandelt inkomen dat daarvoor in aanmerking komt helemaal als "
            "buitenlands, zonder de grens 'nodig om dubbele belasting te voorkomen'. Dat jaar "
            "is de belasting te laag, latere jaren te hoog."
        ),
        en=(
            "The treaty re-sources qualifying income in full, without the 'necessary to "
            "avoid double taxation' cap. That year's tax is too low, later years' too high."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "De foreign tax credit kent hier één basket, passive. Blijft er na de FEIE een "
            "groot salaris over, dan is de credit hier te ruim."
        ),
        en=(
            "One foreign tax credit basket, the passive one. Where a large salary remains "
            "after the FEIE, the credit here is too generous."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Dividend op een Amerikaanse rekening telt als qualified dividend, en elke "
            "verkoopwinst buiten een PFIC als long-term. Een short-term gain of een gewoon "
            "dividend is hier te laag belast."
        ),
        en=(
            "Dividends on a US account count as qualified, and every non-PFIC sale gain as "
            "long-term. A short-term gain or an ordinary dividend is taxed too low here."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "PFIC-verliezen en eerdere mark-to-market-inclusies tellen per soort rekening, "
            "niet per fonds, en een gedeeltelijke verkoop verkleint de pool niet. Met "
            "meerdere PFIC's is de belasting hier te laag."
        ),
        en=(
            "PFIC losses and earlier mark-to-market inclusions are pooled per account type, "
            "not per fund, and a partial sale does not shrink the pool. With several PFICs, "
            "tax here is too low."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Zonder ingevulde filing status wordt 'single' gebruikt. Voor wie married filing "
            "separately aangeeft, is de belasting dan te laag."
        ),
        en=(
            "With no filing status recorded, single is used. For someone married filing "
            "separately, tax is then too low."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Elke inkomstenstroom telt als verdiend inkomen voor de foreign earned income "
            "exclusion (§ 911), ook een pensioen, AOW of huur, en het netto bedrag geldt "
            "als bruto. Een pensioen valt niet onder die vrijstelling, dus de belasting "
            "is hier te laag."
        ),
        en=(
            "Every income flow counts as earned income for the foreign earned income "
            "exclusion (§ 911), including a pension, AOW or rent, and its take-home amount "
            "stands in for gross pay. A pension does not qualify for the exclusion, so tax "
            "here is too low."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "De foreign earned income exclusion (§ 911) wordt altijd toegepast, en "
            "loonbelasting in je woonland levert geen foreign tax credit op. Een salaris boven "
            "de vrijstelling is te hoog belast, en de keuze tussen vrijstelling en credit "
            "kun je hier niet doorrekenen."
        ),
        en=(
            "The foreign earned income exclusion (§ 911) is always taken, and wage tax in your "
            "country of residence earns no foreign tax credit. A salary above the exclusion is "
            "taxed too high, and the plan cannot compare the exclusion with the credit."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Inkomen zonder eigenaar telt niet mee voor de Amerikaanse belasting. Kies bij de "
            "kasstroom wie het verdient."
        ),
        en=("Income with no owner is left out of US tax. Set who earns it on the cash flow."),
    ),
)
"""What the US overlay does not model. Each module's docstring holds the reasoning."""

_NO_TREATY = Limitation(
    direction="overstates",
    nl=(
        "Voor je woonland is geen belastingverdrag met de VS gemodelleerd, alleen dat met "
        "Nederland. Zonder verdragsvoordeel is de Amerikaanse belasting hier te hoog."
    ),
    en=(
        "No US tax treaty is modelled for your country of residence, only the Netherlands "
        "one. Without treaty relief, US tax here is too high."
    ),
)
"""Listed only where `REGISTRY` has no treaty for the residence country."""

_SPOUSE_LEFT_OUT = Limitation(
    direction="understates",
    nl=(
        "Bij married filing jointly telt het eigen inkomen en vermogen van de niet-Amerikaanse "
        "partner hier niet mee. Het scenario 'Amerikaanse gezamenlijke aangifte' rekent dat "
        "wel mee."
    ),
    en=(
        "Married filing jointly leaves out the non-US spouse's own income and holdings here. "
        "The 'US joint return' scenario counts them."
    ),
)
"""Listed only for a recorded joint status without the election."""

NON_PFIC = "us.non_pfic"
"""A US-domiciled fund or individual stocks — the retained-brokerage case."""

RETIREMENT = "us.retirement"
"""Reserved for a foreign pension wrapper. Recognised so an account can carry it, but not
modelled: what a treaty does to a Dutch pension is phase 4's question at the earliest."""

_JOINT_SHARE: dict[FilingStatus, float] = {
    "single": 1.0,
    "married_filing_separately": 0.5,
    "married_filing_jointly": 1.0,
}
"""How much of a jointly held account falls inside the US net, by filing status.

The attribution table. It lives here and not in the engine because it is a US tax rule:
`PersonSlice` states plain ownership and this applies the fraction, which is what lets a
second citizenship overlay — were one ever to exist — disagree about the share.
"""


def check_filing_statuses(us_people: Sequence[Person]) -> None:
    """Refuse a joint return the overlays cannot compute.

    Each US person's overlay is its own return. Married filing jointly is one return for
    the couple, so it is modelled only for a lone US person (with a non-US spouse, under
    a § 6013(g) election). With two US people, each overlay would charge the joint
    return's tax on the joint income and the household would pay it twice.
    """
    joint = [p.name for p in us_people if p.us_filing_status == "married_filing_jointly"]
    if joint and len(us_people) != 1:
        msg = (
            f"married_filing_jointly is modelled only for a household with one US person; "
            f"{', '.join(joint)} file jointly alongside another US person. Record each as "
            "married_filing_separately instead"
        )
        raise ValueError(msg)


def joint_election_spouse(people: Sequence[Person]) -> Person:
    """The non-US spouse a § 6013(g) election would bring onto the US person's return.

    Raises:
        ValueError: the household does not show one married US person and one other person.
    """
    us = [p for p in people if p.us_person]
    others = [p for p in people if not p.us_person]
    # shortcut: marriage is not recorded, so the one other person is taken to be the spouse;
    # a household with children recorded needs a stored spouse before it can elect.
    if len(us) != 1 or len(others) != 1 or us[0].us_filing_status in (None, "single"):
        msg = (
            "a joint return under § 6013(g) needs one US person recorded as married and one "
            "other person in the household, the non-US spouse"
        )
        raise ValueError(msg)
    return others[0]


def _combined(
    owned: dict[str | None, np.ndarray], joint: dict[str | None, np.ndarray], share: float
) -> dict[str | None, np.ndarray]:
    """`owned + share * joint`, per overlay treatment."""
    out = dict(owned)
    for key, value in joint.items():
        out[key] = out[key] + value * share if key in out else value * share
    return out


@dataclass(frozen=True)
class USCarry:
    """What one US person's year leaves for the next, per run.

    `credit_bank` is the § 904(c) carryforward, newest year last; `pfic_pool` is the
    § 1296 unreversed inclusions, None before the first year. On an elected joint return
    the bank is the couple's, and `spouse_pfic_pool` is the spouse's own pool, so a loss on
    one spouse's fund is not deducted against the other's inclusions.
    """

    credit_bank: tuple[np.ndarray, ...] = ()
    pfic_pool: np.ndarray | None = None
    spouse_pfic_pool: np.ndarray | None = None


@dataclass(frozen=True)
class _PersonYear:
    """One person's part of a return, per run."""

    earned: np.ndarray
    excluded: np.ndarray
    """The § 911 exclusion, which has a limit per person even on a joint return."""
    qualified: np.ndarray
    long_term: np.ndarray
    us_source_gains: np.ndarray
    """The part of `long_term` that is US-source."""
    ordinary_base: np.ndarray
    net_investment_income: np.ndarray

    def plus(self, other: _PersonYear) -> _PersonYear:
        """Both spouses' amounts together, as a joint return adds them."""
        return _PersonYear(
            **{f.name: getattr(self, f.name) + getattr(other, f.name) for f in fields(self)}
        )


def _person_year(
    s: PersonSlice, *, share: float, pool: np.ndarray | None, cfg: USTaxConfig
) -> tuple[_PersonYear, np.ndarray]:
    """What `s` brings to a return, `share` of joint holdings included, and the PFIC pool."""
    zero = np.zeros_like(s.earned_income)
    by_treatment = _combined(s.owned.income, s.joint.income, share)
    growth = _combined(s.owned.value_growth, s.joint.value_growth, share)
    sold = _combined(s.owned.realized_gains, s.joint.realized_gains, share)

    inclusion, pool = pfic.mark_to_market_inclusion(
        growth.get(pfic.MTM, zero), unreversed_inclusions=zero if pool is None else pool
    )
    # Selling a marked-to-market holding realizes only what the yearly marks have not
    # already taxed, and that residue is ordinary (§ 1296(c)(1)(A)), never
    # preferential. The pool is left standing: the holding usually survives a partial
    # sale, and not drawing it down over-shelters a later one — understating tax in
    # the uncommon case where a PFIC is sold down in stages.
    pfic_sold = pfic.sale_gain_after_step_up(sold.get(pfic.MTM, zero), unreversed_inclusions=pool)

    qualified = by_treatment.get(NON_PFIC, zero)
    other_investment = sum((v for k, v in by_treatment.items() if k != NON_PFIC), start=zero.copy())
    # Every non-PFIC gain is treated as long-term. A holding sold by the cash sweep in
    # a FIRE projection has almost always been held over a year; where it has not, a
    # short-term gain is ordinary income and this understates the tax.
    long_term = sum((v for k, v in sold.items() if k != pfic.MTM), start=zero.copy())
    year = _PersonYear(
        earned=s.earned_income,
        excluded=income.excluded_earned_income(s.earned_income, cfg=cfg),
        qualified=qualified,
        long_term=long_term,
        us_source_gains=sold.get(NON_PFIC, zero),
        ordinary_base=other_investment + inclusion + pfic_sold,
        net_investment_income=qualified + long_term + other_investment + inclusion + pfic_sold,
    )
    return year, pool


@dataclass(frozen=True)
class USCitizenshipOverlay:
    """One US person's federal charge, on top of whatever they already paid at home.

    Holds no year: the cross-year state travels as a `USCarry` in and out of `annual_tax`.
    """

    person: Person
    residence: str
    """The household's tax country, which is what picks the treaty rules.

    Taken from the residence regime the projection starts under, like the pension unlock
    date: a mid-horizon `ChangeTaxResidence` does not re-pick the treaty. Somebody who
    moves country mid-projection has a filing problem this app is not the place to solve.
    """

    usd_to_eur: Decimal = Decimal(1)
    """Euros per dollar. Defaults to 1 — an explicit "no translation", for the unit tests
    that check a federal figure against the statute in its own currency. Every projection
    passes the household's assumption; see `Assumptions.usd_to_eur` for the rule and why
    it is a yearly average."""

    citizenship: str = "US"

    spouse: Person | None = None
    """The non-US spouse a § 6013(g) election brings onto this return, else None."""

    _treatments: frozenset[str] = field(
        default_factory=lambda: frozenset({NON_PFIC, pfic.MTM, pfic.UNELECTED, RETIREMENT})
    )

    @property
    def joint_with(self) -> int | None:
        """The electing spouse's id: their whole income is on this return."""
        return None if self.spouse is None else self.spouse.id

    @property
    def limitations(self) -> tuple[Limitation, ...]:
        """See `_LIMITATIONS`, plus the two that depend on the residence and the status."""
        listed = _LIMITATIONS if self.residence in REGISTRY else (*_LIMITATIONS, _NO_TREATY)
        if self.spouse is None and self.filing_status == "married_filing_jointly":
            return (*listed, _SPOUSE_LEFT_OUT)
        return listed

    @property
    def filing_status(self) -> FilingStatus:
        """Jointly under the election, else the recorded status, else single.

        Single rather than MFS, because an unrecorded status most often means an
        unmarried filer; where it does not, single is the *less* punitive schedule at the
        top band and so understates the tax for a married-filing-separately expatriate.
        The frontend asks for it explicitly (phase 5) rather than leaning on this.
        """
        if self.spouse is not None:
            return "married_filing_jointly"
        return self.person.us_filing_status or "single"

    def annual_tax(
        self,
        s: PersonSlice,
        cfg: USTaxConfig,
        *,
        residence_tax: np.ndarray,
        carry: USCarry | None,
    ) -> tuple[np.ndarray, USCarry]:
        """The year's US charge for this person, per run, net of the foreign tax credit.

        `carry` is what last year's call returned, None for the first year. Returns the
        charge and the carry for next year; `carry` itself is never changed.
        """
        if carry is None:
            carry = USCarry()
        # The one place dollars become euros. Everything below — the ladders, the
        # thresholds, the treaty floor — is euro arithmetic against euro arrays.
        cfg = cfg.in_currency(self.usd_to_eur)
        status = self.filing_status
        zero = np.zeros_like(s.earned_income)
        # On an elected joint return each spouse holds half of a joint account, so the
        # return counts it whole once.
        share = _JOINT_SHARE[status] if self.spouse is None else 0.5

        own, pfic_pool = _person_year(s, share=share, pool=carry.pfic_pool, cfg=cfg)
        filed, spouse_pool = own, None
        if s.spouse is not None:
            other, spouse_pool = _person_year(
                s.spouse, share=share, pool=carry.spouse_pfic_pool, cfg=cfg
            )
            filed = own.plus(other)

        earned, excluded = filed.earned, filed.excluded
        ordinary_base = filed.ordinary_base
        preferential_base = filed.qualified + filed.long_term
        taxable = income.taxable_income(
            earned, ordinary_base, status=status, cfg=cfg, excluded=excluded
        )
        ordinary = income.ordinary_tax(taxable, excluded=excluded, status=status, cfg=cfg)
        # Whatever the deduction did not absorb comes off the preferential base instead —
        # otherwise a retiree living on qualified dividends alone would lose it entirely.
        spare = income.unused_deduction(
            earned, ordinary_base, status=status, cfg=cfg, excluded=excluded
        )
        # § 911(f)(2): the preferential slice starts above the excluded wages too, as on
        # the Foreign Earned Income Tax Worksheet. Stacked on `taxable` alone, dividends
        # beside an excluded salary would land in the 0 % band.
        preferential = investment.preferential_tax(
            np.maximum(0.0, preferential_base - spare),
            ordinary_taxable=taxable + excluded,
            status=status,
            cfg=cfg,
        )

        # § 1411(d): modified AGI adds the § 911 exclusion back, so the NIIT threshold is
        # read against gross earnings. Netting the exclusion off first would let a high
        # earner abroad slip under a threshold Congress fixed in nominal dollars.
        # Reg. § 1.1411-2(a)(2)(iii)(A): a § 6013(g) election does not reach the NIIT. The
        # US spouse stays on the separate threshold with their own income, and the
        # non-US spouse owes none.
        niit = investment.net_investment_income_tax(
            own.net_investment_income,
            modified_agi=own.earned + own.net_investment_income,
            status=status if self.spouse is None else "married_filing_separately",
            cfg=cfg,
        )

        net_investment_income = filed.net_investment_income
        total_income = earned + net_investment_income
        # § 861/§ 865: the retained US brokerage account's dividends and gains arise in the
        # United States. A Dutch salary, Dutch bank interest and a UCITS holding do not.
        us_source = filed.qualified + filed.us_source_gains
        # Only the US person's own: Article 25(6) relieves a US *citizen* abroad, and Reg.
        # § 1.6013-6(a)(2)(v) bars the electing spouse from claiming treaty non-residence.
        treaty = REGISTRY.get(self.residence)
        relief = (
            treaty.relief(
                us_source_dividends=own.qualified,
                us_source_gains=own.us_source_gains,
                year=cfg.year,
            )
            if treaty is not None
            else None
        )
        resourced = relief.resourced if relief is not None else zero

        gross = ordinary + preferential
        # § 911(d)(6): excluded wages earn no credit, so they leave both sides of the
        # § 904 fraction. Left in, they counted as foreign-source income and let foreign
        # tax on other income shelter US tax on US-source dividends.
        after_credit, credit_bank = ftc.apply_credit(
            gross,
            foreign_tax_paid=residence_tax,
            foreign_source_income=total_income - excluded - us_source + resourced,
            total_income=total_income - excluded,
            carryforward=carry.credit_bank,
        )
        # Article 25(6)(b) and its analogues: the treaty relieves down to the rate it
        # permits the United States to charge, never past it. Clamped to the tax that
        # actually arose — a treaty preserves a portion of a tax, it does not create one.
        # NOTE: the credit spent above is computed before this floor puts tax back, so the
        # bank is drawn down as though the floor were not there. That leaves less
        # carryforward for later years and so overstates US tax, never understates it.
        if relief is not None:
            after_credit = np.maximum(after_credit, np.minimum(relief.preserved_us_tax, gross))
        return after_credit + niit, USCarry(
            credit_bank=credit_bank, pfic_pool=pfic_pool, spouse_pfic_pool=spouse_pool
        )

    def withdrawal_tax(
        self,
        amount: np.ndarray,  # noqa: ARG002  # realization is charged annually, not per sale
        *,
        treatment: str,  # noqa: ARG002  # for the same reason, for every treatment
        realized_gain: np.ndarray,
        cfg: USTaxConfig,  # noqa: ARG002  # the figures are read by `annual_tax` instead
    ) -> np.ndarray:
        """Zero at the moment of sale — the charge lands in `annual_tax` instead.

        Not a gap: a US capital gain meets a *graduated* schedule whose bands are read
        against the year's total taxable income, so a sale in March cannot be priced
        until December. Charging it here would mean guessing that income or picking a
        flat rate, and both are worse than putting the gain where the rest of the year
        already is. The engine hands the year's realized gains to `annual_tax` through
        `PersonSlice.realized_gains`.

        It stays implemented rather than removed because the protocol has it and a future
        residence country might tax a US person's sale at the moment it happens.
        """
        return np.zeros_like(realized_gain)

    def valid_treatments(self) -> frozenset[str]:
        """The `overlay_treatment` keys this overlay understands."""
        return self._treatments

    def validate_accounts(self, accounts: Sequence[Account], *, person: Person) -> None:
        """Refuse an unelected PFIC, and any key this overlay cannot read.

        Under the election, also a spouse's fund with no US classification: a European
        fund is a PFIC, and left unclassified its yearly rise would go untaxed.
        """
        unknown = sorted(
            {
                f"{a.name}={a.overlay_treatment}"
                for a in accounts
                if a.overlay_treatment is not None and a.overlay_treatment not in self._treatments
            }
        )
        if unknown:
            msg = (
                f"account(s) with an overlay_treatment the US overlay does not know: "
                f"{unknown}. Valid: {sorted(self._treatments)}"
            )
            raise ValueError(msg)
        pfic.check_no_unelected_pfic(accounts, person=person)
        if self.spouse is None:
            return
        unclassified = [
            a.name
            for a in accounts
            if a.owner_person_id == self.spouse.id
            and a.kind in (AccountKind.EQUITY, AccountKind.BOND)
            and a.overlay_treatment in (None, pfic.UNELECTED)
        ]
        if unclassified:
            msg = (
                f"a joint return under § 6013(g) taxes {self.spouse.name}'s investments too. "
                f"Set the US classification of {', '.join(unclassified)} in Accounts: "
                f"{pfic.MTM!r} for a non-US fund, {NON_PFIC!r} for a US fund or individual "
                f"stocks, {RETIREMENT!r} for a pension"
            )
            raise ValueError(msg)
