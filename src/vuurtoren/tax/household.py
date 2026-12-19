"""`HouseholdTax` — one residence regime plus any per-person citizenship overlays.

Mirrors `TaxRegime`, minus the `cfg` arguments: it resolves each year's residence and
overlay configs itself, so the engine holds exactly one tax object and never resolves a
config. Invariant #1 holds: this module names no country.

**It owns the ordering rule**, which is the reason it exists rather than the engine doing
the summing. Residence tax is computed first, then each overlay is handed that figure as
its foreign-tax-credit input. Which tax is computed first is international tax doctrine,
not arithmetic, and it has no business in a country-neutral engine.

With no overlays — every household without a US person — each method returns exactly what
the residence regime returns.
"""

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import numpy as np

from vuurtoren.tax.config import resolve_indexed_tax_config

if TYPE_CHECKING:
    from datetime import date
    from decimal import Decimal

    from vuurtoren.domain import Person, ScenarioOverrides, Sex
    from vuurtoren.tax.config import TaxConfigBase
    from vuurtoren.tax.overlay import CitizenshipOverlay
    from vuurtoren.tax.regime import Limitation, TaxRegime, YearState


@dataclass(frozen=True)
class HouseholdTax:
    """The household's whole tax picture: where it lives, plus who it belongs to.

    `overlays` pairs a person with the overlay that reaches them. Empty is the common
    case and must stay indistinguishable from the bare residence regime.

    Frozen, and the year's overlay state with it: `close_year` returns the successor that
    carries the next year's state, and `annual_investment_tax` asks without advancing
    anything, so it may be called as often as a caller likes.
    """

    residence: TaxRegime[Any]
    overlays: tuple[tuple[Person, CitizenshipOverlay[Any, Any]], ...] = ()
    carries: tuple[Any, ...] = ()
    """Each overlay's carry into the current year, in `overlays` order; empty before the
    first year. Opaque here: only the overlay that returned one reads it."""
    residence_carry: Any = None
    """The residence regime's carry into the current year (see `TaxRegime.next_carry`).
    Opaque here too."""
    parked_carries: tuple[tuple[str, Any], ...] = ()
    """The carry of each country the household has left, by country code, waiting for a
    return (see `move_to`)."""
    overrides: ScenarioOverrides | None = None
    """The scenario's tax overrides, applied to the residence and overlay configs alike."""
    index_inflation: float | None = None
    """The rate every config is indexed by from its source year; None leaves them
    unindexed. Without it a 2050 bracket stayed in 2026 money while the income it taxed
    had inflated for 24 years."""
    configs: dict[tuple[str, int], TaxConfigBase] = field(
        default_factory=dict, repr=False, compare=False
    )
    """Resolved configs by (country, year). `replace` hands the same dict to every
    successor, so one projection resolves each config once: resolving it every month
    was about a tenth of a deterministic run. Safe to share because the key holds every
    input that varies within a projection and the configs are frozen."""

    def cfg(self, year: int) -> TaxConfigBase:
        """The residence country's tax config for `year`, in that year's money."""
        return self._config(self.residence.country, year)

    def _config(self, country: str, year: int) -> TaxConfigBase:
        key = (country, year)
        if key not in self.configs:
            self.configs[key] = resolve_indexed_tax_config(
                country, year, self.overrides, inflation=self.index_inflation
            )
        return self.configs[key]

    def move_to(self, residence: TaxRegime[Any]) -> HouseholdTax:
        """This composite under a new residence regime, overlays and their carries intact.

        The carry of the regime being left is parked under its country and picked up again
        on a return: a Dutch loss pool survives years abroad, since art. 5.67 Wet IB 2001
        (as amended by Kamerstuk 36748) cancels nothing for a returning resident.
        """
        parked = dict(self.parked_carries)
        parked[self.residence.country] = self.residence_carry
        carry = parked.pop(residence.country, None)
        return replace(
            self,
            residence=residence,
            residence_carry=carry,
            parked_carries=tuple(parked.items()),
        )

    @property
    def country(self) -> str:
        """The residence country. A citizenship overlay does not change where you live."""
        return self.residence.country

    @property
    def limitations(self) -> tuple[Limitation, ...]:
        """The residence regime's, then each overlay's, each listed once.

        Two US people share one overlay list, so it is not repeated per person.
        """
        listed = dict.fromkeys(self.residence.limitations)
        for _, overlay in self.overlays:
            listed.update(dict.fromkeys(overlay.limitations))
        return tuple(listed)

    # --- the two methods an overlay contributes to ---

    def annual_investment_tax(self, s: YearState) -> np.ndarray:
        """Residence tax, plus each overlay's charge on top of it. Advances nothing."""
        return self.close_year(s)[0]

    def close_year(self, s: YearState) -> tuple[np.ndarray, HouseholdTax]:
        """The year's investment tax, and this composite carrying the overlays into the next.

        Call it once per tax year with the year being charged and keep the returned
        composite; the tax is the same figure `annual_investment_tax` gives.
        """
        cfg = self.cfg(s.year)
        s = replace(s, residence_carry=self.residence_carry)
        due = self.residence.annual_investment_tax(s, cfg)
        closed = replace(self, residence_carry=self.residence.next_carry(s, cfg))
        if not self.overlays:
            return due, closed

        shares = _base_shares(s, self.residence.annual_tax_treatments())
        total = due
        carries = self.carries or (None,) * len(self.overlays)
        next_carries = []
        for (person, overlay), carry in zip(self.overlays, carries, strict=True):
            person_slice = s.by_person.get(person.id)
            if person_slice is None:
                next_carries.append(carry)
                continue
            overlay_cfg = self._config(overlay.citizenship, s.year)
            # The credit input is the residence tax attributable to this person. Split
            # pro rata by their share of the taxed base — an approximation, because a
            # progressive or allowance-bearing residence tax is not linear in the base,
            # and the alternative (re-running the residence regime on one person's slice)
            # would misstate a household allowance just as badly in the other direction.
            charge, carry_out = overlay.annual_tax(
                person_slice,
                overlay_cfg,
                residence_tax=due * shares.get(person.id, 0.0),
                carry=carry,
            )
            total = total + charge
            next_carries.append(carry_out)
        return total, replace(closed, carries=tuple(next_carries))

    def withdrawal_tax(
        self,
        amount: np.ndarray,
        *,
        treatment: str,
        realized_gain: np.ndarray,
        owner_person_id: int | None,
        owner_income: np.ndarray,
        owner_state_pension_date: date | None,
        year: int,
    ) -> np.ndarray:
        """Residence tax on the sale, plus the owner's overlay if one reaches them.

        A jointly held account (`owner_person_id is None`) is charged by no overlay. The
        filing-status share is an annual-tax concept applied to balances; applying it to a
        realization would be a different rule on a different base, so it is left to the
        overlay's annual charge rather than guessed at here.
        """
        due = self.residence.withdrawal_tax(
            amount,
            treatment=treatment,
            realized_gain=realized_gain,
            owner_person_id=owner_person_id,
            owner_income=owner_income,
            owner_state_pension_date=owner_state_pension_date,
            year=year,
            cfg=self.cfg(year),
        )
        if not self.overlays or owner_person_id is None:
            return due
        for person, overlay in self.overlays:
            if person.id != owner_person_id:
                continue
            due = due + overlay.withdrawal_tax(
                amount,
                treatment=treatment,
                realized_gain=realized_gain,
                cfg=self._config(overlay.citizenship, year),
            )
        return due

    # --- everything else is a residence concept and delegates untouched ---

    def annual_housing_adjustment(self, s: YearState) -> np.ndarray:
        """Delegated: where a home sits is a residence question."""
        return self.residence.annual_housing_adjustment(s, self.cfg(s.year))

    def annual_basis_step_up(self, s: YearState) -> dict[str, np.ndarray]:
        """Delegated. An overlay's own step-up lands with its own charge, in phase 3."""
        return self.residence.annual_basis_step_up(s, self.cfg(s.year))

    def contribution_room(
        self, *, prior_income: np.ndarray, owner_state_pension_date: date | None, year: int
    ) -> np.ndarray:
        """Delegated: what a premium may deduct is a residence question."""
        return self.residence.contribution_room(
            prior_income=prior_income,
            owner_state_pension_date=owner_state_pension_date,
            year=year,
            cfg=self.cfg(year),
            prior_cfg=self.cfg(year - 1),
        )

    def contribution_relief(
        self,
        contributed: np.ndarray,
        *,
        treatment: str,
        owner_person_id: int,
        room: np.ndarray,
        withdrawn: np.ndarray,
        owner_income: np.ndarray,
        owner_state_pension_date: date | None,
        year: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Delegated: no overlay models a deduction for a pension premium."""
        return self.residence.contribution_relief(
            contributed,
            treatment=treatment,
            owner_person_id=owner_person_id,
            room=room,
            withdrawn=withdrawn,
            owner_income=owner_income,
            owner_state_pension_date=owner_state_pension_date,
            year=year,
            cfg=self.cfg(year),
        )

    def purchase_costs(
        self,
        price: Decimal,
        *,
        buyer_age: int,
        own_occupancy: bool = True,
        starter_exemption_used: bool,
        mortgage_amount: Decimal,
        year: int,
    ) -> tuple[Decimal, bool]:
        """Delegated: transfer taxes follow the property, not the buyer's passport."""
        return self.residence.purchase_costs(
            price,
            buyer_age=buyer_age,
            own_occupancy=own_occupancy,
            starter_exemption_used=starter_exemption_used,
            mortgage_amount=mortgage_amount,
            cfg=self.cfg(year),
        )

    def state_pension_date(self, birth_date: date, *, sex: Sex | None, growth: int) -> date:
        """Delegated: a state pension comes from where you live and work."""
        return self.residence.state_pension_date(birth_date, sex=sex, growth=growth)

    def gift_tax_free_amount(
        self,
        amount: Decimal,
        *,
        recipient_birth_date: date,
        gift_date: date,
        onetime_used: bool,
    ) -> Decimal:
        """Delegated."""
        return self.residence.gift_tax_free_amount(
            amount,
            recipient_birth_date=recipient_birth_date,
            gift_date=gift_date,
            onetime_used=onetime_used,
            cfg=self.cfg(gift_date.year),
        )

    def withdrawal_taxed_treatments(self) -> frozenset[str]:
        """The residence set, widened by nothing.

        An overlay charging on a sale is reached through an account the residence regime
        already taxes on the way out, or not at all — phase 3 revisits this if a US
        person turns out to owe tax on a sale the Netherlands does not touch.
        """
        return self.residence.withdrawal_taxed_treatments()

    def sweep_excluded_treatments(self) -> frozenset[str]:
        """Delegated: whether a wrapper is a bad destination is a residence fact."""
        return self.residence.sweep_excluded_treatments()

    def capital_first_treatments(self) -> frozenset[str]:
        """Delegated: how a sale realizes its gain is the residence regime's rule."""
        return self.residence.capital_first_treatments()

    def valid_treatments(self) -> frozenset[str]:
        """The residence set, unwidened.

        Overlay keys live on `Account.overlay_treatment` and are validated separately,
        which is the point of them being a different field.
        """
        return self.residence.valid_treatments()

    def actual_return_treatments(self) -> frozenset[str]:
        """Delegated: the tegenbewijs base is a Dutch concept, not a citizenship one."""
        return self.residence.actual_return_treatments()


def _base_shares(s: YearState, taxed: frozenset[str]) -> dict[int, np.ndarray | float]:
    """Each person's share of the household's taxed balances, per run.

    Read from the residence keys in `taxed` (`annual_tax_treatments`), the base the
    charge being split was computed on. A person's net base is floored at zero, so a
    partner whose debt exceeds their assets takes no share rather than a negative one,
    and every share stays in [0, 1]. Where no one has a taxed base left but tax is still
    due (interest on a deposit emptied by year-end), it is split equally.

    A joint holding counts whole for everyone here, matching how `PersonSlice` presents
    it; the overlay applies its own filing-status fraction to the slice itself. This is
    only used to split the residence tax for the credit input, so it needs to be
    proportionate rather than exact.
    """

    def taxed_balance(owner: int | None) -> np.ndarray | float:
        maps = s.by_owner.get(owner)
        return sum(v for k, v in maps.balances.items() if k in taxed) if maps else 0.0

    joint = taxed_balance(None)
    totals = {pid: np.maximum(0.0, taxed_balance(pid) + joint) for pid in s.by_person}
    grand = sum(totals.values())
    if not isinstance(grand, np.ndarray):
        return {}
    safe = np.where(grand > 0.0, grand, 1.0)
    equal = 1.0 / len(totals)
    return {pid: np.where(grand > 0.0, v / safe, equal) for pid, v in totals.items()}
