"""ATTaxRegime — the Austrian implementation of the country seam.

Comparison-grade for "what changes after a move to Austria", and now reasonably complete on
the things that dominate that answer: no wealth tax, KESt on what a holding throws off
each year and on the gain when it is sold, the punitive treatment of a non-reporting
fund, Austria's higher purchase costs, and the Regelpensionsalter.

**What is still approximate, and which way each one bends the answer.**

1. Foreign withholding tax on non-Austrian dividends. Deliberately *not* modelled here,
   because for an Austrian resident it usually nets out: the source country takes ~15%
   under the treaty and Austria credits it against the 27.5%, so the total is 27.5%
   either way. What genuinely leaks is unrecoverable withholding suffered *inside* an
   accumulating fund. That belongs in `Account.return_assumption`, not in a tax regime —
   it is suffered wherever the holder lives — and a net-return index already embeds it.
   Model it by quoting a net return.
2. The Regelbesteuerungsoption (§ 27a Abs 5 EStG) is modelled: each adult pays the
   tariff instead of KESt on all their special-rate capital income when that is cheaper
   (`ATTaxRegime.annual_refund`). Which way each gap bends the answer:

   - The tariff has no Absetzbetraege, and take-home income is grossed up through it
     without them, which reads the other income too high. Both make the option win too
     rarely: **overstates**.
   - The capital income is not stacked on Pensionskasse payouts, so a retiree's option
     reads too cheap: **understates**. Nor is the refund limited where the person passes
     on an Alleinverdiener- or Kinderabsetzbetrag: **understates**.
   - A child's own account keeps the flat rate, though a child could elect: **overstates**.
   - The refund is worked out once, in December after the year's last sale, by the
     regime of the day, and split over the annual and the sale KESt (`annual_refund`).
     A household that leaves Austria mid-year loses the refund of the KESt on the
     Austrian months' sales: **overstates**. (Their annual KESt is never charged: see 8.)
   - The December sweep that pays the year's tax sells before the refund comes back, so
     it sells up to the refund too much and holds the rest as cash into January:
     **overstates**, and small.
   - The US foreign tax credit and the plan's tax-drag figure read the annual KESt
     before the refund. The credit is then too large, which **understates** a US
     person's tax; the drag **overstates**.
   - In a move year the whole year's other income is compared with the fund income and
     interest since the move plus the year's sales on Austrian treatments: **either**.
   - Losses are netted inside the option; outside it see 9.

3. Depot transfers where the acquisition cost is not transmitted, and the grandfathering
   cutoffs for pre-2011 holdings. Dead weight for a forward-looking projection.
4. Einkommensteuer on wages. Income is entered as take-home pay, so the regime charges
   no wage tax and has nothing to bend. Pension payouts are taxed: see 6.
5. A move to Austria keeps each account's running cost basis from before the move. A
   step-up to market value on arrival, where Austrian law grants one, is not modelled,
   so KESt on gains that built up before the move **overstates** the tax.
6. Pension payouts are Einkommensteuer at the § 33 tariff, stacked on the owner's other
   income (`withdrawal_tax`). A Pensionskasse pension (§ 25 Abs 1 Z 2 EStG) is taxed in
   full, and is paid 14 times a year, so 2/14 of it falls under the Jahressechstel (§ 67
   Abs 1). The part bought with the employee's own taxed contributions is taxed at 25%
   until 2027 and is tax-free from 2028 (§ 25 as amended by BGBl. I Nr. 88/2026, § 124b
   Z 501). A private annuity (§ 29 Z 1) is taxed only once the payouts exceed the capital
   paid in, which is the premiums (VwGH 21.04.2005, 2004/15/0155). What is left out:

   - The tariff alone: no Pensionistenabsetzbetrag (§ 33 Abs 6) or other credits, which
     **overstates** a small pension's tax. The owner's take-home income is grossed up
     through the tariff alone, without social insurance, credits or a wage's own
     Sechstel, which bends it **either** way.
   - From 2028 the own-contribution share is zero, but contributions paid before 2021 stay
     25% taxable (**understates**); until then a contribution that drew the § 108a premium
     is tax-free (**overstates**).
   - Payouts from two pension treatments in one year are each stacked on the owner's other
     income, not on each other, and `PENSION` and `PENSION_OWN` each get their own 620
     Freibetrag and 2,615 Freigrenze. Both **understate**.
   - Every Pensionskasse is taken to pay 14 times; one paying 12 times has no Sechstel. And
     the Sechstel's 6% stops after 25,000 a year (§ 67 Abs 1 Z 3). Both **understate**.
   - The Veranlagungsfreibetrag (§ 39 Abs 5; up to 730, gone at 1,460 of other income) is
     not taken off a small annuity gain: **overstates**, by at most 730 of income.
   - The annuity's capital is its cost basis, read as the premiums (VwGH 2004/15/0155,
     BFG RV/3100010/2017). EStR 2000 Rz 7018 takes the value at the start of payout,
     usually higher; under that reading the premiums **overstate** the tax. An annuity
     with no stored basis takes today's balance as its capital, which **understates** it.
   - A Dutch lijfrente after a move is filed under one of these treatments by hand. How
     Austrian law and the Netherlands-Austria treaty classify it is not modelled: **either**.
7. Bank interest is floored at zero per owner and treatment, not per account, so a
   deposit with negative growth offsets another's interest. § 27 Abs 8 EStG excludes
   bank interest from loss offsetting, so this **understates** the tax.
8. The annual KESt is charged in December by whichever country the household lives in
   then. In a year the household leaves Austria, the Austrian months' bank interest and
   deemed fund income are charged by nobody, which **understates** the tax. KESt on a
   sale is charged when it happens, so sales are not affected.

9. A depot bank offsets a sale loss against the same year's dividends and fund income at
   27.5% (§ 93 Abs 6 EStG). The model offsets them only inside the Regelbesteuerungsoption
   (2), so where the option does not pay, the loss offsets nothing: **overstates**.

Figures: `parameters.yaml`. Sources are BMF, BMJ, WKO, AK, sozialversicherung.at and PV;
verified 2026-07-28; the pension payout figures 2026-12-11.
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

import numpy as np

from vuurtoren.tax.at.income import gross_from_net_array, income_tax_array, pension_tax_array
from vuurtoren.tax.at.pension import pension_date
from vuurtoren.tax.regime import Limitation

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date

    from vuurtoren.domain import Sex
    from vuurtoren.tax.at.config import ATTaxConfig
    from vuurtoren.tax.overlay import TreatmentMaps
    from vuurtoren.tax.regime import StepUpKey, YearState

_LIMITATIONS = (
    Limitation(
        direction="either",
        nl=(
            "De Regelbesteuerungsoption (§ 27a Abs 5 EStG) kiest het tarief als dat "
            "goedkoper is dan KESt. Het tarief rekent zonder Absetzbetraege (te hoog). "
            "Uitkeringen uit een Pensionskasse tellen niet mee en de grens bij een "
            "Alleinverdiener- of Kinderabsetzbetrag ontbreekt (te laag). Wie halverwege het "
            "jaar uit Oostenrijk vertrekt, krijgt de KESt op verkopen niet terug (te "
            "hoog). De verkoop in december die de belasting betaalt, verkoopt tot de "
            "teruggave te veel (te hoog, klein). In het jaar van een verhuizing kan het "
            "beide kanten op."
        ),
        en=(
            "The Regelbesteuerungsoption (§ 27a Abs 5 EStG) takes the tariff when it beats "
            "KESt. The tariff leaves out the Absetzbetraege (too high). Pensionskasse "
            "payouts are not counted and the Alleinverdiener- or Kinderabsetzbetrag limit is "
            "missing (too low). Leaving Austria mid-year loses the refund of KESt on sales "
            "(too high). The December sale that pays the tax sells up to the refund too "
            "much (too high, small). In a move year it can go either way."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Een Oostenrijkse bank verrekent een verlies bij verkoop in hetzelfde jaar met "
            "dividend tegen 27,5% (§ 93 Abs 6 EStG). Hier gebeurt dat alleen binnen de "
            "Regelbesteuerungsoption, dus de KESt valt te hoog uit."
        ),
        en=(
            "An Austrian bank offsets a sale loss against the same year's dividends at "
            "27.5% (§ 93 Abs 6 EStG). Here that happens only inside the "
            "Regelbesteuerungsoption, so KESt reads too high."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Pensioenuitkeringen worden belast met alleen het tarief van § 33 EStG: zonder "
            "Pensionistenabsetzbetrag of andere Absetzbetraege (te hoog voor een klein "
            "pensioen). Je overige netto-inkomen wordt alleen via dat tarief naar bruto "
            "teruggerekend, zonder sociale premies, Absetzbetraege of het Sechstel van een "
            "loon, dus het kan beide kanten op."
        ),
        en=(
            "Pension payouts are taxed with the § 33 EStG tariff alone: no "
            "Pensionistenabsetzbetrag or other Absetzbetraege (too high for a small "
            "pension). Your other take-home income is grossed up through that tariff alone, "
            "without social insurance, Absetzbetraege or a wage's own Sechstel, so it can "
            "go either way."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Het deel van een Pensionskasse-pensioen uit eigen bijdragen is tot en met 2027 "
            "voor 25% belast en vanaf 2028 vrij. Bijdragen van voor 2021 blijven ook daarna "
            "voor 25% belast (te laag), en een bijdrage met § 108a-premie was al vrij (te hoog)."
        ),
        en=(
            "The part of a Pensionskasse pension from your own contributions is 25% taxed "
            "through 2027 and free from 2028. Contributions from before 2021 stay 25% taxed "
            "after that (too low), and one that drew the § 108a premium was already free "
            "(too high)."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Uitkeringen uit twee soorten pensioen in hetzelfde jaar worden elk op je "
            "overige inkomen gestapeld, niet op elkaar, en at.pension en at.pension_own "
            "krijgen elk een eigen Freibetrag van 620 en Freigrenze van 2.615. De "
            "belasting valt dus te laag uit."
        ),
        en=(
            "Payouts from two kinds of pension in one year are each stacked on your other "
            "income, not on each other, and at.pension and at.pension_own each get their "
            "own 620 Freibetrag and 2,615 Freigrenze. So tax reads too low."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "De Veranlagungsfreibetrag (§ 39 Abs 5 EStG, tot 730 en weg bij 1.460 aan "
            "overige inkomsten) gaat niet af van een kleine winst op een particuliere rente. "
            "Te hoog, met hooguit 730 aan inkomen."
        ),
        en=(
            "The Veranlagungsfreibetrag (§ 39 Abs 5 EStG, up to 730 and gone at 1,460 of "
            "other income) is not taken off a small annuity gain. Too high, by at most 730 "
            "of income."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Een particuliere rente is belast zodra de uitkeringen de kostprijs van de "
            "rekening passeren, hier de betaalde premies (VwGH 2004/15/0155). EStR 2000 "
            "Rz 7018 rekent met de waarde bij de start van de uitkering, meestal hoger; "
            "volgt het Finanzamt dat, dan valt de belasting hier te hoog uit."
        ),
        en=(
            "An annuity is taxed once its payouts pass the account's cost basis, read as "
            "the premiums paid (VwGH 2004/15/0155). EStR 2000 Rz 7018 uses the value at "
            "the start of payout, usually higher; where the Finanzamt follows it, tax "
            "reads too high here."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Een particuliere rente zonder opgeslagen kostprijs neemt het huidige saldo als "
            "betaalde premies, dus de belasting valt te laag uit."
        ),
        en=(
            "An annuity with no stored cost basis takes today's balance as the premiums "
            "paid, so tax reads too low."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Een Nederlandse lijfrente kies je na een verhuizing zelf als at.annuity of "
            "at.pension. Hoe het Oostenrijkse recht en het belastingverdrag tussen Nederland "
            "en Oostenrijk haar indelen, zit niet in het model."
        ),
        en=(
            "After a move you file a Dutch lijfrente as at.annuity or at.pension yourself. "
            "How Austrian law and the Netherlands-Austria tax treaty classify it is not "
            "modelled."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Elke Pensionskasse betaalt hier 14 keer per jaar, dus 2/14 valt onder het "
            "Jahressechstel van 6%. Een pensioen in 12 termijnen heeft dat niet, en boven "
            "25.000 per jaar is het Sechstel-tarief hoger dan 6%."
        ),
        en=(
            "Every Pensionskasse pays 14 times a year here, so 2/14 falls under the 6% "
            "Jahressechstel. A pension paid in 12 instalments has none, and above 25,000 a "
            "year the Sechstel rate rises past 6%."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Er wordt geen Einkommensteuer op loon berekend: voer inkomen in als "
            "netto. Absetzbetraege, de Familienbonus en de SV-Rueckerstattung "
            "zitten dus alleen in je projectie als ze in dat netto-bedrag zitten."
        ),
        en=(
            "No Einkommensteuer is worked out on wages: enter income as take-home pay. "
            "Absetzbetraege, the Familienbonus and the SV-Rueckerstattung count only "
            "as far as that take-home figure includes them."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Buitenlandse bronbelasting op dividenden zit niet in het regime: onder het "
            "verdrag valt die meestal weg tegen de 27,5%. Wat wel lekt is niet-"
            "verrekenbare bronbelasting binnen een fonds — zet die in het "
            "rendementspercentage van de rekening."
        ),
        en=(
            "Foreign withholding tax on dividends is not modelled here — under the "
            "treaty it usually nets out against the 27.5%. What does leak is "
            "unrecoverable withholding suffered inside a fund; quote it in the account's "
            "return assumption instead."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Na een verhuizing naar Oostenrijk houdt elke rekening haar aankoopwaarde "
            "van voor de verhuizing. Een opwaardering naar de marktwaarde bij aankomst, "
            "waar de Oostenrijkse wet die geeft, ontbreekt, dus de KESt op winst van voor "
            "de verhuizing valt te hoog uit."
        ),
        en=(
            "After a move to Austria each account keeps its cost basis from before the "
            "move. A step-up to market value on arrival, where Austrian law grants one, "
            "is not modelled, so KESt on gains from before the move reads too high."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Rente op spaarrekeningen wordt per soort rekening opgeteld voordat negatieve "
            "bedragen op nul worden gezet. Een rekening die in waarde daalt, verlaagt zo "
            "de KESt op de rente van een andere, wat § 27 Abs 8 EStG niet toestaat."
        ),
        en=(
            "Bank interest is summed across deposits before negatives are set to zero, so "
            "a deposit that loses value lowers the KESt on another's interest, which "
            "§ 27 Abs 8 EStG does not allow."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "In het jaar dat je Oostenrijk verlaat, wordt over de Oostenrijkse maanden "
            "geen jaarlijkse KESt berekend op rente en het fictieve inkomen van fondsen. "
            "KESt bij verkoop telt wel mee."
        ),
        en=(
            "In the year you leave Austria, no annual KESt is charged for the Austrian "
            "months on bank interest or a fund's deemed income. KESt on a sale still "
            "counts."
        ),
    ),
)
"""What this regime does not model. See `ATTaxRegime.limitations`.

The module docstring above is the engineering record and goes further — why each is not
modelled, and which sibling module owns it. This is the same list for a reader of the
*result*, so the two are kept in step by hand: adding a numbered paragraph up there means
adding a line here.
"""

# Austria taxes by realization, so the treatments describe *what a thing is* rather than
# which annual box it falls in — there is no Austrian equivalent of Box 1 vs Box 3.
BANK = "at.bank"
INVESTMENT = "at.investment"
NONREPORTING = "at.investment_nonreporting"
"""A fund not on the OeKB reporting list — a US-domiciled ETF, typically.

Its own treatment rather than a flag on the account, because that is exactly what a
tax_treatment is: a country-scoped classification only the regime interprets. Austria
taxes it on a punitive lump-sum estimate instead of on what it actually earned, which is
a different calculation, not a different rate.
"""
DEBT = "at.debt"
HOME = "at.home"
PENSION = "at.pension"
"""A Pensionskasse or betriebliche Kollektivversicherung pension (§ 25 Abs 1 Z 2 EStG), or
the part of one that the employer paid for: taxed in full."""
PENSION_OWN = "at.pension_own"
"""The part of a Pensionskasse pension bought with the employee's own contributions from
taxed income. A Pensionskasse statement splits the balance this way; enter each part as
its own account."""
ANNUITY = "at.annuity"
"""A private annuity, such as a Rentenversicherung (§ 29 Z 1 EStG): taxed only once the
payouts exceed the capital paid in, which is the account's cost basis (module docstring,
6, on which figure that is)."""
NONE = "at.none"

_TREATMENTS = frozenset(
    {BANK, INVESTMENT, NONREPORTING, DEBT, HOME, PENSION, PENSION_OWN, ANNUITY, NONE}
)
_PENSIONS = frozenset({PENSION, PENSION_OWN, ANNUITY})
# Securities treatments, as opposed to deposits — the 27.5% bucket.
_SECURITIES = frozenset({INVESTMENT, NONREPORTING})
# KESt falls due when an investment is sold, and Einkommensteuer when a pension pays out.
# Bank interest is taxed too (at 25%), but annually on the deposit's value growth, never
# on a withdrawal, which is principal.
_WITHDRAWAL_TAXED = _SECURITIES | _PENSIONS
# Nothing about Austrian tax makes a brokerage account a bad place for surplus cash —
# this is exactly the case that forced `sweep_excluded_treatments` apart from
# `withdrawal_taxed_treatments`. Only the locked pension wrappers are off-limits.
_SWEEP_EXCLUDED = _PENSIONS
# § 29 Z 1: an annuity pays back the capital paid in before anything is taxable.
_CAPITAL_FIRST = frozenset({ANNUITY})
# No annual tax is charged on holdings (see the module docstring on AgE), so nothing
# needs an actual-return base — that concept is the Dutch tegenbewijs, not an Austrian one.
_ACTUAL_RETURN_TREATMENTS: frozenset[str] = frozenset()

_CENTS = Decimal("0.01")


# Keyed by treatment: str for the household sums, str | None in one owner's TreatmentMaps.
type _Maps = Mapping[Any, np.ndarray]


def _securities_base(
    income: _Maps,
    fund_gains: _Maps,
    growth: _Maps,
    balances: _Maps,
    cfg: ATTaxConfig,
) -> dict[str, np.ndarray]:
    """The 27.5% base per securities treatment, on one owner's maps.

    A reporting fund's income in full plus its own realised gains at
    `fund_deemed_gain_share`; a non-reporting fund's lump-sum estimate instead of both.
    """
    base = {
        k: np.maximum(0.0, income.get(k, 0.0))
        + np.maximum(0.0, fund_gains.get(k, 0.0)) * float(cfg.fund_deemed_gain_share)
        for k in _SECURITIES
        if k in income or k in fund_gains
    }
    # A non-reporting fund is estimated instead of measured, so whatever income and
    # gains it reported are replaced rather than added to.
    nonreporting = balances.get(NONREPORTING)
    if nonreporting is not None:
        base[NONREPORTING] = np.maximum(
            np.maximum(0.0, growth.get(NONREPORTING, 0.0)) * float(cfg.nonreporting_gain_share),
            np.maximum(0.0, nonreporting) * float(cfg.nonreporting_minimum_share),
        )
    return base


def _owner_bases(maps: TreatmentMaps, cfg: ATTaxConfig) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """One owner's 27.5% bases per securities treatment, and their bank interest base.

    A deposit's whole return is interest, so its value growth is the base: a
    distribution_yield on a bank account is part of that growth, not extra to it.
    """
    securities = _securities_base(
        maps.income, maps.fund_realized_gains, maps.value_growth, maps.balances, cfg
    )
    return securities, np.maximum(0.0, maps.value_growth.get(BANK, 0.0))


def _kest(securities: dict[str, np.ndarray], bank: np.ndarray, cfg: ATTaxConfig) -> np.ndarray:
    """KESt on one owner's annual bases: 27.5% on securities, 25% on bank interest."""
    return sum(securities.values(), start=0.0) * float(cfg.kest_rate) + bank * float(
        cfg.kest_bank_interest_rate
    )


class ATTaxRegime:
    """The Austrian `TaxRegime`. See `vuurtoren.tax.regime.TaxRegime` for the contract."""

    country = "AT"

    @property
    def limitations(self) -> tuple[Limitation, ...]:
        """See `_LIMITATIONS`."""
        return _LIMITATIONS

    def annual_investment_tax(self, s: YearState, cfg: ATTaxConfig) -> np.ndarray:
        """KESt on what a holding threw off this year — nothing on the holding itself.

        Austria abolished the Vermoegensteuer in 1994, so wealth is never taxed for being
        wealth. What is taxed annually is a fund's ausschuettungsgleiche Ertraege, which
        fall due even when the fund accumulates and nothing is sold, plus bank interest
        on receipt. Three securities bases, per § 186 InvFG:

        - a reporting fund's ordinary income, in full;
        - a reporting fund's own realised gains, at `fund_deemed_gain_share` (60%);
        - a **non-reporting** fund's lump-sum estimate, which replaces both:
          `max(90% of the year's rise, 10% of the year-end value)`. The floor bites even
          in a year the fund fell, which is what makes it punitive.

        Securities are charged at 27.5% and deposits at 25%, on the deposit's whole
        value growth for the year. Each owner's bases are their own (`_owner_bases`): a
        holder's lump-sum estimate is not reduced by another's falling fund. What the
        Regelbesteuerungsoption gives back is `annual_refund`'s, once the year's last sale
        is in.
        """
        return sum(
            (_kest(*_owner_bases(maps, cfg), cfg) for maps in s.by_owner.values()),
            start=np.zeros_like(s.home_value),
        )

    def annual_refund(self, s: YearState, cfg: ATTaxConfig) -> tuple[np.ndarray, np.ndarray]:
        """What the Regelbesteuerungsoption (§ 27a Abs 5 EStG) saves: (annual, sale) parts.

        Per adult, because each person is assessed on their own: the tariff on all of
        their capital income at a special rate, stacked on their other income, against
        the KESt charged on it. The option covers all such income or none, so the
        comparison is made once over the whole of it: the annual bases, bank interest and
        the year's sale gains. A joint account's figures are split equally over the
        adults, as the model records no shares. The option is an application in the
        annual return, filed once the year's figures are known (the BMF makes no automatic
        comparison), so the regime takes it whenever it is cheaper.

        The KESt side is what the year charged: the annual bases and each sale pool's
        gain, floored per pool as the depot bank does. The tariff side nets the 27.5%
        income first, so a sale loss offsets the year's dividends (§ 27 Abs 8 EStG); bank
        interest is never offset. The saving is at most the KESt charged, and is split
        over the annual and the sale KESt in proportion to each. In a year the projection covers
        only in part, the other income is annualised to place the person in the right
        band; the capital income is the year's own, as a sale happens once whatever the
        months.

        Sources, verified 2026-12-19: § 27a Abs 5 EStG,
        https://www.ris.bka.gv.at/NormDokument.wxe?Abfrage=Bundesnormen&Gesetzesnummer=10004570&Paragraf=27a
        and the BMF's E 2 notes to the 2025 return (footnote 4: all capital income or
        none, no automatic comparison, no Werbungskosten),
        https://formulare.bmf.gv.at/service/formulare/inter-Steuern/pdfd/2025/E2.pdf
        """
        zero = np.zeros_like(s.home_value)
        people = s.income_by_person
        joint = s.by_owner.get(None)
        annual = 12.0 / s.months
        rate = float(cfg.kest_rate)
        saving = sale_saving = zero
        for person_id, other_net in people.items():
            kest = sale_kest = securities = bank = zero
            for maps, share in ((s.by_owner.get(person_id), 1.0), (joint, 1.0 / len(people))):
                if maps is None:
                    continue
                held, interest = _owner_bases(maps, cfg)
                sold = [maps.realized_gains.get(k, zero) for k in _SECURITIES]
                charged_sales = sum((np.maximum(0.0, g) for g in sold), start=zero) * rate
                kest = kest + share * (_kest(held, interest, cfg) + charged_sales)
                sale_kest = sale_kest + share * charged_sales
                securities = securities + share * sum([*held.values(), *sold], start=zero)
                bank = bank + share * interest
            capital = np.maximum(0.0, securities) + bank
            other = gross_from_net_array(other_net * annual, cfg=cfg)
            tariff = income_tax_array(other + capital, cfg=cfg) - income_tax_array(other, cfg=cfg)
            saved = np.clip(kest - tariff, 0.0, kest)
            on_sales = np.divide(
                saved * sale_kest, kest, out=np.zeros_like(saved), where=kest > 0.0
            )
            saving = saving + saved - on_sales
            sale_saving = sale_saving + on_sales
        return saving, sale_saving

    def next_carry(self, s: YearState, cfg: ATTaxConfig) -> None:
        """None: the annual charge carries nothing into the next year."""
        del s, cfg

    def annual_basis_step_up(self, s: YearState, cfg: ATTaxConfig) -> dict[StepUpKey, np.ndarray]:
        """The income just taxed raises the basis, so a later sale cannot tax it again.

        § 186 Abs 3 InvFG states it outright for deemed distributions. Bank interest is
        excluded: a deposit has no acquisition cost to step up, and the engine never
        charges KESt on withdrawing one. Each owner's 27.5% base is returned exactly as
        `annual_investment_tax` charged it (`_owner_bases`), which is the point: the euro
        charged is the euro whose basis rises. A non-reporting fund therefore steps up
        by the lump-sum estimate it was charged on, not by what it reported, and one
        owner's floor never lands on another owner's fund.
        """
        return {
            (treatment, owner): base
            for owner, maps in s.by_owner.items()
            for treatment, base in _owner_bases(maps, cfg)[0].items()
        }

    def annual_housing_adjustment(self, s: YearState, cfg: ATTaxConfig) -> np.ndarray:
        """Zero: no mortgage-interest deduction and no imputed rent on an own home.

        The Topfsonderausgaben deduction for owner-occupied housing was phased out and
        could be claimed for the last time in the 2021 assessment; Austria has never had
        an eigenwoningforfait equivalent. Grundsteuer exists but the Einheitswerte behind
        it have not been revalued since 1973, so a typical house pays about 200 EUR a
        year — around 0.05% of value, below the resolution of a FIRE projection.
        """
        del cfg
        return np.zeros_like(s.home_value)

    def purchase_costs(
        self,
        price: Decimal,
        *,
        buyer_age: int,
        own_occupancy: bool = True,
        starter_exemption_used: bool,
        mortgage_amount: Decimal,
        cfg: ATTaxConfig,
    ) -> tuple[Decimal, bool]:
        """Grunderwerbsteuer and the Grundbuch fees, on two different bases.

        GrESt (3.5%) and the Eintragungsgebuehr (1.1%) are charged on the price; the
        Pfandrechtseintragungsgebuehr (1.2%) is charged on the mortgage registered, so a
        cash purchase avoids it entirely and a fully financed one pays it on close to the
        whole price.

        Austria has no first-time-buyer relief, so `buyer_age`, `own_occupancy` and
        `starter_exemption_used` are ignored and nothing is ever consumed. (The 2024-2026
        Eintragungsgebuehr waiver for a primary residence was a registration-fee relief,
        not a GrESt one, and it expired on 2026-06-30.) The returned flag is always False
        so the caller's exemption state is left untouched.
        """
        del buyer_age, own_occupancy, starter_exemption_used
        duty = (
            price * (cfg.grunderwerbsteuer_rate + cfg.land_register_fee_rate)
            + max(Decimal(0), mortgage_amount) * cfg.mortgage_registration_fee_rate
        )
        return duty.quantize(_CENTS, rounding=ROUND_HALF_UP), False

    def state_pension_date(self, birth_date: date, *, sex: Sex | None, growth: int) -> date:
        """The Regelpensionsalter: 65, or a woman's cohort age (`tax/at/pension.py`).

        `growth` is ignored: it is the household's assumption about the AOW tracking life
        expectancy, which is a Dutch legal mechanism. Austria's 65 has no scheduled rise,
        so applying the drift here would invent one.
        """
        del growth
        return pension_date(birth_date, sex)

    def gift_tax_free_amount(
        self,
        amount: Decimal,
        *,
        recipient_birth_date: date,
        gift_date: date,
        onetime_used: bool,
        cfg: ATTaxConfig,
    ) -> Decimal:
        """The whole gift: Austria abolished Schenkungssteuer in 2008.

        A gift is fully tax-free regardless of size or the recipient's age, so the
        engine's "a gift above its exemption fails loudly" guard can never fire here.
        Gifts above 50,000 EUR between relatives in twelve months must be *reported*
        (Schenkungsmeldepflicht, § 121a BAO), but reporting is not tax and the engine
        does not model it. Gifted real estate is not free — it attracts GrESt on a
        separate scale — but that arrives as a property milestone, not as a gift.
        """
        del recipient_birth_date, gift_date, onetime_used, cfg
        return amount

    def withdrawal_tax(
        self,
        amount: np.ndarray,
        *,
        treatment: str,
        realized_gain: np.ndarray,
        owner_person_id: int | None,  # noqa: ARG002  # country-neutral seam; only an overlay reads it
        owner_income: np.ndarray,
        owner_state_pension_date: date | None,  # noqa: ARG002  # the tariff does not read age
        year: int,  # noqa: ARG002  # cfg is already resolved for it; only an overlay needs the year
        cfg: ATTaxConfig,
    ) -> np.ndarray:
        """KESt on a sold investment; Einkommensteuer on a pension payout.

        An investment pays KESt at 27.5% of the realized gain, not of the gross proceeds:
        taxing `amount` would tax the return of capital. A sale at or below basis is
        charged nothing; losses are floored at zero rather than credited, because Austrian
        capital losses cannot be carried forward.

        A pension payout is Einkommensteuer income stacked on the owner's other income
        (`income.pension_tax_array`):

        - `PENSION`, § 25 Abs 1 Z 2 EStG: the whole payout, paid 14 times a year, so the
          13th and 14th payments fall under the Jahressechstel (§ 67 Abs 1).
        - `PENSION_OWN`: the same, on `pension_own_contribution_taxable_share` of it.
        - `ANNUITY`, § 29 Z 1: only `realized_gain`, which the engine counts from the
          point the payouts exceed the capital paid in (`capital_first_treatments`).
          Sonstige Einkuenfte are assessed at the tariff, with no Sechstel.
        """
        if treatment in _SECURITIES:
            # float() at the last moment: the engine is float64 arrays inside, and the
            # rate reached here as an exact Decimal from parameters.yaml (invariant #4).
            return np.maximum(0.0, realized_gain) * float(cfg.kest_rate)
        if treatment == ANNUITY:
            return pension_tax_array(realized_gain, other_net=owner_income, sechstel=False, cfg=cfg)
        if treatment in _PENSIONS:
            share = (
                1.0 if treatment == PENSION else float(cfg.pension_own_contribution_taxable_share)
            )
            return pension_tax_array(amount * share, other_net=owner_income, sechstel=True, cfg=cfg)
        return np.zeros_like(amount)

    def withdrawal_taxed_treatments(self) -> frozenset[str]:
        """Investments and pensions — see `_WITHDRAWAL_TAXED`."""
        return _WITHDRAWAL_TAXED

    def sweep_excluded_treatments(self) -> frozenset[str]:
        """The pension wrappers — see `_SWEEP_EXCLUDED`."""
        return _SWEEP_EXCLUDED

    def capital_first_treatments(self) -> frozenset[str]:
        """The annuity: § 29 Z 1 taxes only what exceeds the capital paid in."""
        return _CAPITAL_FIRST

    def valid_treatments(self) -> frozenset[str]:
        """The `at.*` tax_treatment keys an Account may carry under this regime."""
        return _TREATMENTS

    def annual_tax_treatments(self) -> frozenset[str]:
        """Deposits and securities: the only holdings that throw off annual KESt."""
        return _SECURITIES | {BANK}

    def actual_return_treatments(self) -> frozenset[str]:
        """Empty: the actual-return base is a Dutch concept — see `_ACTUAL_RETURN_TREATMENTS`."""
        return _ACTUAL_RETURN_TREATMENTS
