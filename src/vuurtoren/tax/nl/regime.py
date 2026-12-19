"""The Dutch implementation of TaxRegime.

A thin adapter. Every calculation lives in the sibling modules; this file maps
tax_treatment keys onto them and holds no arithmetic of its own.
"""

from typing import TYPE_CHECKING

import numpy as np

from vuurtoren.tax.nl.aow import aow_date, aow_year_share
from vuurtoren.tax.nl.box1 import (
    gross_from_net_array,
    jaarruimte_array,
    net_housing_tax_effect_array,
    pension_withdrawal_tax_array,
    premium_relief_array,
)
from vuurtoren.tax.nl.box3 import box3_tax_array, wwr_loss_carry
from vuurtoren.tax.nl.oneoff import gift_tax_free_amount, transfer_tax
from vuurtoren.tax.overlay import TreatmentMaps
from vuurtoren.tax.regime import Limitation

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import date
    from decimal import Decimal

    from vuurtoren.domain import Sex
    from vuurtoren.tax.nl.config import NLTaxConfig
    from vuurtoren.tax.regime import YearState

_LIMITATIONS = (
    Limitation(
        direction="overstates",
        nl="AOW wordt niet vanzelf meegeteld. Voer het in als inkomen vanaf je AOW-datum.",
        en="AOW is not added for you. Enter it as an income from your AOW date.",
    ),
    Limitation(
        direction="either",
        nl=(
            "Een lijfrente-uitkering wordt belast via de schijven en heffingskortingen, "
            "bovenop het overige inkomen van de eigenaar in dat jaar. Dat inkomen zijn de "
            "ingevoerde inkomsten, netto teruggerekend naar bruto. Box 3-inkomen bouwt "
            "geen korting af, de "
            "alleenstaandeouderenkorting ontbreekt en vanaf de AOW-leeftijd is er geen "
            "arbeidskorting (in werkelijkheid gehalveerd, maximaal €2.840). In een jaar "
            "waarin je emigreert of de projectie begint of stopt, telt alleen het inkomen "
            "uit het deel van het jaar in Nederland en binnen de projectie mee tegen de "
            "jaarschijven en -kortingen, dus is de uitkering te laag belast."
        ),
        en=(
            "A lijfrente withdrawal is taxed through the brackets and heffingskortingen, "
            "on top of the owner's other income that year. That income is the income you "
            "entered, grossed back up from take-home pay. Box 3 income phases out no "
            "korting, the "
            "alleenstaande-ouderenkorting is absent, and from AOW age there is no "
            "arbeidskorting (really halved, at most €2,840). In a year you move abroad or "
            "the projection starts or ends, only the income from the part of the year in "
            "the Netherlands and inside the projection meets the year's brackets and "
            "kortingen, so the withdrawal is taxed too little."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "De jaarruimte voor een lijfrentepremie telt geen pensioenopbouw bij je "
            "werkgever mee (de factor A of, onder de nieuwe pensioenregels, de "
            "pensioenpremie). Wie pensioen opbouwt, mag hier dus te veel aftrekken. Elke "
            "inleg in een pensioenrekening telt als lijfrentepremie, ook een die voor een "
            "werkgeverspensioen staat."
        ),
        en=(
            "The jaarruimte for a lijfrente premium leaves out pension you build up at "
            "work (the factor A or, under the new pension rules, the pension premium). "
            "If you build one up, the plan lets you deduct too much. Every contribution "
            "into a pension account counts as a lijfrente premium, even one that stands for "
            "a workplace pension."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "Reserveringsruimte (onbenutte jaarruimte uit de tien jaar ervoor) telt niet "
            "mee: een premie boven de jaarruimte van dat jaar wordt niet afgetrokken. Een "
            "eenmalige storting in een lijfrente wordt niet afgetrokken, alleen een "
            "periodieke inleg. Opnames uit een pensioen of lijfrente tellen niet mee in "
            "het inkomen waaruit de jaarruimte volgt. In het eerste jaar van de projectie "
            "telt het inkomen van dat jaar, omgerekend naar twaalf maanden, als het jaar "
            "ervoor."
        ),
        en=(
            "Reserveringsruimte (unused jaarruimte from the ten years before) is not "
            "counted: a premium above the year's jaarruimte is not deducted. A lump sum "
            "paid into a lijfrente is not deducted, only a recurring contribution. "
            "Withdrawals from a pension or lijfrente do not count in the income the "
            "jaarruimte comes from. In the projection's first year, that year's income, "
            "scaled to twelve months, stands in for the year before."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "In het jaar dat je emigreert, wordt de aftrek van een lijfrentepremie "
            "berekend met de volledige algemene heffingskorting, terwijl art. 2.7 lid 2 "
            "Wet IB 2001 die naar tijd verkort. Waar de korting wordt afgebouwd, valt het "
            "belastingvoordeel te hoog uit; bij een laag inkomen over het deel van het "
            "jaar te laag."
        ),
        en=(
            "In the year you emigrate, a lijfrente premium's deduction is priced with the "
            "full algemene heffingskorting, where art. 2.7 lid 2 Wet IB 2001 cuts it by "
            "time. Where the korting phases out, the tax saving reads too high; on a low "
            "income for the part of the year, too low."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "In het jaar dat je naar Nederland verhuist, krijg je de volle jaarruimte uit "
            "het inkomen van het jaar ervoor, ook als je dat in het buitenland verdiende, "
            "en wordt de aftrek berekend over het inkomen van het hele jaar. Het "
            "belastingvoordeel valt daardoor te hoog uit."
        ),
        en=(
            "In the year you move to the Netherlands, you get the full jaarruimte from the "
            "year before's income, even if you earned it abroad, and the deduction is "
            "priced on the whole year's income. The tax saving reads too high."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Schenkbelasting is niet gemodelleerd. Een schenking boven de vrijstelling "
            "wordt daarom geweigerd in plaats van belast, en erfbelasting aan de "
            "ontvangende kant ontbreekt helemaal."
        ),
        en=(
            "Schenkbelasting is not modelled. A gift above its exemption is refused "
            "rather than taxed, and erfbelasting on the receiving side is absent "
            "entirely."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Voor 2027 gebruikt het plan cijfers voor de voorlopige aanslag in Box 1 en "
            "Box 3. Voorgestelde en voorlopige cijfers kunnen nog wijzigen. Als "
            "belastingindexering aan staat, indexeert het plan vrijstellingen en "
            "grenzen vanaf hun bronjaar."
        ),
        en=(
            "The plan uses 2027 provisional assessment figures for Box 1 and Box 3. "
            "Proposed and provisional figures can still change. When tax indexing is "
            "on, the plan indexes allowances and thresholds from their source year."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Box 3 vanaf 2028 volgt het eerdere voorstel om het werkelijk rendement "
            "(WWR) te belasten. Het kabinetsvoorstel van 3 november 2026 voor een "
            "vermogenswinstbelasting vanaf 2029 is niet gemodelleerd."
        ),
        en=(
            "Box 3 from 2028 follows the older proposal to tax werkelijk rendement (WWR). "
            "The government's 3 November 2026 proposal for a realization-based tax from "
            "2029 is not modelled."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "In het jaar dat je Nederland verlaat, wordt over de Nederlandse maanden geen "
            "Box 3 berekend. Het WWR-wetsvoorstel (36748, art. 5.12 lid 2) belast die "
            "maanden wel."
        ),
        en=(
            "In the year you leave the Netherlands, the Dutch months carry no Box 3. The "
            "WWR bill (36748, art. 5.12 lid 2) does tax those months."
        ),
    ),
    Limitation(
        direction="overstates",
        nl=(
            "In het jaar dat je naar Nederland komt, vóór 2028, telt het forfaitaire "
            "rendement voor het hele jaar en niet alleen voor de maanden hier. Alleen het "
            "werkelijk rendement sinds je komst begrenst het."
        ),
        en=(
            "In the year you come to the Netherlands, before 2028, the forfait counts for "
            "the whole year rather than only the months here. Only the actual return since "
            "you arrived caps it."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "In het jaar dat je naar Nederland komt, trekt de hypotheekrenteaftrek in "
            "Box 1 de rente van het hele jaar af, ook die van de maanden vóór je komst."
        ),
        en=(
            "In the year you come to the Netherlands, the Box 1 hypotheekrenteaftrek "
            "deducts the whole year's interest, including the months before you arrived."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Box 3 rekent met de saldi aan het eind van het jaar, niet met de "
            "waarde op 1 januari die de wet gebruikt. Voor wie spaart valt de belasting "
            "iets te hoog uit, voor wie opneemt iets te laag."
        ),
        en=(
            "Box 3 uses year-end balances, not the 1 January value the law uses. For a "
            "saver tax reads slightly too high, for someone drawing down slightly too low."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Je kunt alleen een huis kopen waar je zelf woont. Een tweede huis of een "
            "huis om te verhuren, dat in Box 3 valt, wordt geweigerd."
        ),
        en=(
            "You can only buy a home you live in yourself. A second home or one to let, "
            "which falls in Box 3, is refused."
        ),
    ),
    Limitation(
        direction="understates",
        nl=(
            "Nabestaandenpensioen is niet gemodelleerd. Onder de nieuwe pensioenregels "
            "stopt de dekking meestal drie tot zes maanden nadat je uit dienst gaat "
            "(AFM). Wie vroeg stopt met werken, kan een partner dan onverzekerd achterlaten."
        ),
        en=(
            "Nabestaandenpensioen is not modelled. Under the new pension rules, cover "
            "usually ends three to six months after you leave your job (AFM). Stopping "
            "work early can leave a partner uninsured."
        ),
    ),
    Limitation(
        direction="either",
        nl=(
            "Na het vastgestelde AOW-schema tot en met 2032 gebruikt het model een "
            "eigen groeiaanname. Die is geen SVB-verwachting. Stel zo nodig de "
            "pensioenleeftijd per persoon in."
        ),
        en=(
            "Beyond the fixed AOW schedule through 2032, the model uses its own "
            "growth assumption, which is not an SVB forecast. Set each person's "
            "pension age where needed."
        ),
    ),
)
"""What this regime does not model. See `NLTaxRegime.limitations`.

The same simplifications the sibling modules document in prose — `box1.py` on the
payout tax and its kortingen, `engine/milestones.py` on gifts — said once for a
reader of the *result*. Adding a simplification to a module means adding a line here.
"""

BANK = "nl.box3_bank"
INVESTMENT = "nl.box3_investment"
DEBT = "nl.box3_debt"
HOME = "nl.box1_home"
PENSION = "nl.box1_pension"
NONE = "nl.none"

_TREATMENTS = frozenset({BANK, INVESTMENT, DEBT, HOME, PENSION, NONE})
# The investments, whose actual return the engine derives as value change net of
# deposits and withdrawals. The actual return also counts the interest on BANK and, as a
# negative, on DEBT, read from their value growth instead: those balances carry the
# household's income, spending and repayments, and the engine records growth at the
# growth step, apart from every flow. Debt interest counts in full: the actual return has
# no debt threshold.
_ACTUAL_RETURN_TREATMENTS = frozenset({INVESTMENT})
_BOX3 = frozenset({BANK, INVESTMENT, DEBT})
# Taking money out of a Box 3 investment is not a taxable event; a lijfrente uitkering
# is Box 1 income. Only PENSION is charged on withdrawal.
_WITHDRAWAL_TAXED = frozenset({PENSION})
# The same set, for a different reason: the lijfrente is locked until pension age, so
# surplus cash must never be swept into it. Under NL the two sets coincide; they are
# separate because under a realization tax they do not (see TaxRegime).
_SWEEP_EXCLUDED = frozenset({PENSION})


class NLTaxRegime:
    """The Dutch `TaxRegime`. See `vuurtoren.tax.regime.TaxRegime` for the contract."""

    country = "NL"

    @property
    def limitations(self) -> tuple[Limitation, ...]:
        """See `_LIMITATIONS`."""
        return _LIMITATIONS

    def annual_investment_tax(self, s: YearState, cfg: NLTaxConfig) -> np.ndarray:
        """Box 3. HOME and PENSION are Box 1 and stay out of the wealth base.

        Fiscal partners are taxed together on the household's wealth with a double
        allowance. People who are not partners are taxed one by one on what they own
        plus an equal share of what is held jointly (the model records no ownership
        fractions), each with their own allowance and debt threshold. Under the WWR each
        taxpayer first offsets their own loss from earlier years (`s.residence_carry`).
        """
        pools = s.residence_carry or {}
        total = np.zeros_like(s.home_value)
        for key, balances, gain in self._taxpayers(s):
            total = total + self._box3(balances, gain, s, cfg, pools.get(key))
        return total

    def next_carry(self, s: YearState, cfg: NLTaxConfig) -> dict[int | None, np.ndarray] | None:
        """Each taxpayer's WWR loss still to offset, keyed as `_taxpayers` keys them.

        A regime A year neither makes nor uses a loss, so the pools pass through.
        """
        if s.year < cfg.regime_switch_year or s.investment_gain is None:
            return s.residence_carry
        pools = s.residence_carry or {}
        return {
            key: wwr_loss_carry(
                gain if gain is not None else np.zeros_like(s.home_value),
                pools.get(key),
                fiscal_partners=s.fiscal_partners,
                cfg=cfg,
            )
            for key, _, gain in self._taxpayers(s)
        }

    def _taxpayers(
        self, s: YearState
    ) -> Iterator[tuple[int | None, dict[str, np.ndarray], np.ndarray | None]]:
        """Each Box 3 taxpayer's key, balances and actual return.

        The key is the person id, or None for the household taxed as one (fiscal
        partners, one person, or ownership unknown).
        """
        people = [owner for owner in s.by_owner if owner is not None]
        zero = np.zeros_like(s.home_value)
        if s.fiscal_partners or len(people) < 2:
            gain = None
            if s.investment_gain is not None:
                growth = s.value_growth_by_treatment
                gain = s.investment_gain + growth.get(BANK, zero) + growth.get(DEBT, zero)
            yield None, s.balances_by_treatment, gain
            return
        joint = s.by_owner.get(None, TreatmentMaps())
        share = 1.0 / len(people)
        for person in people:
            owned = s.by_owner[person]
            balances = {
                k: owned.balances.get(k, zero) + share * joint.balances.get(k, zero)
                for k in {*owned.balances, *joint.balances}
                if k is not None
            }
            # Their own value growth on the investments, bank interest and debt interest,
            # so the tegenbewijs and the WWR see each person's own return. None stays
            # None: no figure.
            gain = None
            if s.investment_gain is not None:
                gain = sum(
                    (
                        owned.value_growth.get(k, zero) + share * joint.value_growth.get(k, zero)
                        for k in (*_ACTUAL_RETURN_TREATMENTS, BANK, DEBT)
                    ),
                    start=zero,
                )
            yield person, balances, gain

    def _box3(
        self,
        b: dict[str, np.ndarray],
        actual_return: np.ndarray | None,
        s: YearState,
        cfg: NLTaxConfig,
        loss_carry: np.ndarray | None = None,
        steps: dict[str, np.ndarray] | None = None,
    ) -> np.ndarray:
        """Box 3 for one taxpayer (or a partner pair) holding the balances in `b`."""
        zero = np.zeros_like(s.home_value)
        bank = b.get(BANK, zero)
        # An overdrawn bank account is money owed, so it belongs in the debt figure. The
        # engine lets cash go negative (it never liquidates investments to cover a
        # shortfall), and clamping the negative to zero here would tax the investments
        # while the borrowing that sustained them stayed invisible.
        overdraft = np.maximum(0.0, -bank)
        # HOME and PENSION are Box 1 — deliberately absent from the wealth base.
        return box3_tax_array(
            bank=np.maximum(0.0, bank),
            investments=np.maximum(0.0, b.get(INVESTMENT, zero)),
            # DEBT balances are stored negative (amount owed, signed); negate to the
            # positive figure box3_tax_array expects. Do NOT clip: a wrong-sign
            # (positive) stored balance yields a negative here and box3_tax_array
            # raises, rather than silently zeroing the deduction.
            debt=-b.get(DEBT, zero) + overdraft,
            # investment_gain is ndarray | None: None means "no actual-return figure
            # available" (no tegenbewijs election possible — falls back to forfaitair),
            # while a run at 0.0 means a proven flat year (a real, electable actual
            # return). Do not conflate the two by defaulting one to the other.
            actual_return=actual_return,
            year=s.year,
            fiscal_partners=s.fiscal_partners,
            cfg=cfg,
            loss_carry=loss_carry,
            steps=steps,
        )

    def annual_housing_adjustment(self, s: YearState, cfg: NLTaxConfig) -> np.ndarray:
        """Hypotheekrenteaftrek netted against the eigenwoningforfait (Box 1)."""
        return net_housing_tax_effect_array(
            s.mortgage_interest_paid, s.home_value, year=s.year, cfg=cfg
        )

    def purchase_costs(
        self,
        price: Decimal,
        *,
        buyer_age: int,
        own_occupancy: bool = True,
        starter_exemption_used: bool,
        mortgage_amount: Decimal,
        cfg: NLTaxConfig,
    ) -> tuple[Decimal, bool]:
        """Overdrachtsbelasting, with the startersvrijstelling where the buyer qualifies.

        `mortgage_amount` is ignored: registering a Dutch mortgage costs notary fees,
        which are a purchase cost but not a tax, and nothing scales with the debt.
        """
        del mortgage_amount
        return transfer_tax(
            price,
            buyer_age=buyer_age,
            own_occupancy=own_occupancy,
            starter_exemption_used=starter_exemption_used,
            cfg=cfg,
        )

    def state_pension_date(self, birth_date: date, *, sex: Sex | None, growth: int) -> date:
        """The AOW date, extrapolating past the legislated schedule by `growth`.

        The AOW age is the same for everyone, so `sex` is ignored.
        """
        del sex
        return aow_date(birth_date, growth_months_per_decade=growth)

    def gift_tax_free_amount(
        self,
        amount: Decimal,
        *,
        recipient_birth_date: date,
        gift_date: date,
        onetime_used: bool,
        cfg: NLTaxConfig,
    ) -> Decimal:
        """The schenkvrijstelling covering a parental gift — one-time or annual, not both."""
        return gift_tax_free_amount(
            amount,
            recipient_birth_date=recipient_birth_date,
            gift_date=gift_date,
            onetime_used=onetime_used,
            cfg=cfg,
        )

    def withdrawal_tax(
        self,
        amount: np.ndarray,
        *,
        treatment: str,
        realized_gain: np.ndarray,
        owner_person_id: int | None,  # noqa: ARG002  # country-neutral seam; only an overlay reads it
        owner_income: np.ndarray,
        owner_state_pension_date: date | None,
        year: int,
        cfg: NLTaxConfig,
    ) -> np.ndarray:
        """Box 1 tax on a lijfrente uitkering. A Box 3 withdrawal is not a taxable event.

        The uitkering is stacked on the owner's other income for the year
        (`box1.pension_withdrawal_tax_array`), under the schedule for their age:
        below AOW age, from it, or the month-weighted blend in the year they reach it.
        `owner_income` is take-home pay, so it is grossed up first through the same
        schedule (`box1.gross_from_net_array`). Below AOW age it is taken to be wages,
        from AOW age to be AOW and pension.

        `realized_gain` is ignored: a uitkering is taxed on the gross amount, because
        the contributions were deducted going in. There is no basis to net off.
        """
        del realized_gain
        if treatment != PENSION:
            return np.zeros_like(amount)
        share = aow_year_share(owner_state_pension_date, year)
        other = gross_from_net_array(owner_income, aow_share=share, cfg=cfg)
        return pension_withdrawal_tax_array(amount, other_income=other, aow_share=share, cfg=cfg)

    def contribution_room(
        self,
        *,
        prior_income: np.ndarray,
        owner_state_pension_date: date | None,
        year: int,
        cfg: NLTaxConfig,
        prior_cfg: NLTaxConfig,
    ) -> np.ndarray:
        """The jaarruimte (`box1.jaarruimte_array`), from last year's income.

        `prior_income` is take-home pay, grossed up through last year's schedule at last
        year's AOW share; the cap and the franchise are this year's (art. 3.127 lid 3).
        Zero from the year that opens five years or more past AOW age (lid 1).
        """
        if owner_state_pension_date is not None:
            five_past = owner_state_pension_date.year + 5
            if five_past < year or (
                five_past == year
                and (owner_state_pension_date.month, owner_state_pension_date.day) == (1, 1)
            ):
                return np.zeros_like(prior_income)
        share = aow_year_share(owner_state_pension_date, year - 1)
        gross = gross_from_net_array(prior_income, aow_share=share, cfg=prior_cfg)
        return jaarruimte_array(gross, cfg=cfg)

    def contribution_relief(
        self,
        contributed: np.ndarray,
        *,
        treatment: str,
        owner_person_id: int,  # noqa: ARG002  # only the explanation recorder reads it
        room: np.ndarray,
        withdrawn: np.ndarray,
        owner_income: np.ndarray,
        owner_state_pension_date: date | None,
        year: int,
        cfg: NLTaxConfig,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Box 1 tax saved by a lijfrente premium, deducted up to the jaarruimte.

        Only a premium into the lijfrente (`PENSION`) is deductible, and only up to
        `room`; the rest is not deductible. `owner_income` is grossed up as in
        `withdrawal_tax`, and the premium comes off that income plus the year's payouts
        (`box1.premium_relief_array`).
        """
        if treatment != PENSION:
            return np.zeros_like(contributed), np.zeros_like(contributed)
        share = aow_year_share(owner_state_pension_date, year)
        other = gross_from_net_array(owner_income, aow_share=share, cfg=cfg)
        deducted = np.minimum(contributed, np.maximum(room, 0.0))
        relief = premium_relief_array(
            deducted, other_income=other, withdrawn=withdrawn, aow_share=share, cfg=cfg
        )
        return relief, deducted

    def annual_basis_step_up(self, s: YearState, cfg: NLTaxConfig) -> dict[str, np.ndarray]:
        """None: Box 3 is charged on the wealth itself, so it creates no acquisition cost.

        Nothing was deemed distributed, so nothing is at risk of being taxed twice.
        """
        del s, cfg
        return {}

    def withdrawal_taxed_treatments(self) -> frozenset[str]:
        """Just the pension wrapper — see `_WITHDRAWAL_TAXED`."""
        return _WITHDRAWAL_TAXED

    def sweep_excluded_treatments(self) -> frozenset[str]:
        """Just the pension wrapper: locked until pension age — see `_SWEEP_EXCLUDED`."""
        return _SWEEP_EXCLUDED

    def capital_first_treatments(self) -> frozenset[str]:
        """None: every sale realizes its gain by the moving average."""
        return frozenset()

    def valid_treatments(self) -> frozenset[str]:
        """The `nl.*` tax_treatment keys an Account may carry under this regime."""
        return _TREATMENTS

    def annual_tax_treatments(self) -> frozenset[str]:
        """Box 3: bank, investments and debt. Box 1 never reaches the annual charge."""
        return _BOX3

    def actual_return_treatments(self) -> frozenset[str]:
        """The treatments whose value change feeds the tegenbewijs/WWR actual return."""
        return _ACTUAL_RETURN_TREATMENTS
