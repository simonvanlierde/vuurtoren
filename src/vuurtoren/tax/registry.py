"""The country registry: which regime, overlay and explanation each country code means.

The one module outside `tax/<cc>/` that names countries' rules, so the seam modules
(`tax/regime.py`, `tax/overlay.py`) stay country-neutral and invariant 1 can prove it.
One dict, no plugin discovery: adding a country is one entry in `_registry`.
"""

from decimal import Decimal
from functools import cache
from typing import TYPE_CHECKING, Any, Protocol

from vuurtoren.tax.at.regime import ATTaxRegime
from vuurtoren.tax.nl.explanation import NLTaxExplanation
from vuurtoren.tax.nl.regime import NLTaxRegime
from vuurtoren.tax.us.overlay import (
    USCitizenshipOverlay,
    check_filing_statuses,
    joint_election_spouse,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from vuurtoren.domain import Person
    from vuurtoren.tax.overlay import CitizenshipOverlay
    from vuurtoren.tax.regime import TaxRegime


def regime_for(country: str) -> TaxRegime[Any]:
    """The regime implementation for an ISO country code.

    The return is `TaxRegime[Any]` because the country is a runtime string: which config
    class the regime expects is only knowable once `country` is. Callers pair it with
    `resolve_tax_config(country, ...)` for the same country.

    Args:
        country: ISO 3166-1 alpha-2 code, e.g. `"NL"`.

    Returns:
        The `TaxRegime` for that country.

    Raises:
        KeyError: if no regime is implemented for `country`.
    """
    registry = _registry()
    if country not in registry:
        msg = f"no tax regime for country {country!r}"
        raise KeyError(msg)
    return registry[country]


@cache
def _registry() -> dict[str, TaxRegime[Any]]:
    """The one registry both `regime_for` and `registered_countries` read.

    Cached because the regimes are stateless — every method takes the year's state and
    the config as arguments — so one instance each is all there ever needs to be.
    """
    return {"NL": NLTaxRegime(), "AT": ATTaxRegime()}


def registered_countries() -> list[str]:
    """ISO codes a household may set as its tax country, sorted.

    NOT `TAX_CONFIG`'s keys. That registry holds *figures*, and the US set is registered
    there as a citizenship overlay's parameters — somewhere a household is taxed from,
    never somewhere it lives. Offering "US" as a residence would 404 the projection.
    """
    return sorted(_registry())


def explanation_regime_for(country: str, year: int) -> NLTaxExplanation:
    """A fresh recording regime; unsupported countries fail rather than show Dutch law."""
    if country != "NL":
        msg = "tax explanations currently support Dutch residence only"
        raise ValueError(msg)
    return NLTaxExplanation(year)


def overlays_for(
    people: Sequence[Person],
    *,
    residence: str,
    usd_to_eur: Decimal = Decimal(1),
    us_joint_return: bool = False,
) -> tuple[tuple[Person, CitizenshipOverlay[Any, Any]], ...]:
    """The citizenship overlays that reach these people, paired with them.

    The counterpart of `regime_for` and the same shape of thing: one registry, no plugin
    discovery. It lives outside `engine/` because the engine may name no country
    (invariant #1) — it asks for whatever reaches its people and is handed a tuple it
    cannot introspect.

    `residence` is the household's tax country, passed through uninterpreted. A citizenship
    tax is usually mediated by a treaty with the country the person lives in, and only the
    overlay knows whether that matters — the engine hands over the fact and asks nothing.

    `usd_to_eur` is the same shape of hand-over: the engine's arrays are in the household's
    reporting currency and an overlay's figures may not be, so the rate travels with the
    fact rather than the engine deciding whether any translation is needed. Named for the
    only pair that exists today, and honestly so — a second one would rename it rather than
    pretend this had been general all along.

    `us_joint_return` is `Assumptions.us_joint_return`. A household that cannot make that
    election raises `ValueError` rather than project the unelected answer under its name.

    Empty for every household without a US person, which is what keeps that household's
    numbers bit-for-bit what they were before any of this existed.
    """
    us_people = [person for person in people if person.us_person]
    check_filing_statuses(us_people)
    spouse = joint_election_spouse(people) if us_joint_return else None
    return tuple(
        (
            person,
            USCitizenshipOverlay(
                person=person, residence=residence, usd_to_eur=usd_to_eur, spouse=spouse
            ),
        )
        for person in us_people
    )


class Tagged(Protocol):
    """Anything with a name and a residence tax treatment: an `Account`, a save body, a seed row."""

    @property
    def name(self) -> str: ...  # noqa: D102
    @property
    def tax_treatment(self) -> str: ...  # noqa: D102


class UnknownTreatmentError(ValueError):
    """Accounts whose tax_treatment the country's regime does not know.

    Carries `valid` and `stale` so a caller can word the refusal for where it is raised
    (a save names the one field, a move names its milestone); `str()` is the general form.
    """

    def __init__(self, country: str, valid: frozenset[str], stale: list[Tagged]) -> None:
        self.country = country
        self.valid = valid
        self.stale = stale
        names = ", ".join(f"{a.name} ({a.tax_treatment})" for a in stale)
        super().__init__(
            f"account(s) with a tax treatment {country} does not know: "
            f"{names}. Retag them for {country}: {sorted(valid)}"
        )


def check_treatments(
    accounts: Iterable[Tagged], country: str, *, regime: TaxRegime[Any] | None = None
) -> None:
    """Refuse accounts whose tax treatment `country`'s regime does not know.

    Such an account is taxed as nothing, silently. Every save path, the scenario overlay,
    the projection and a move abroad ask this one question.

    Args:
        accounts: the accounts to check, all of them: a changed country leaves untouched
            ones on the old country's keys.
        country: ISO code of the residence the accounts are taxed under.
        regime: the regime to ask instead of the registered one (a caller-supplied regime
            in `project`).

    Raises:
        ValueError: `country` has no registered regime (and no `regime` was given): no
            projection could run on it.
        UnknownTreatmentError: one or more accounts carry a key the regime does not know.
    """
    if regime is None:
        try:
            regime = regime_for(country)
        except KeyError:
            msg = f"no tax regime for country {country!r}"
            raise ValueError(msg) from None
    valid = regime.valid_treatments()
    stale = [a for a in accounts if a.tax_treatment not in valid]
    if stale:
        raise UnknownTreatmentError(country, valid, stale)
