"""Read-only reference routes: the resolved tax config, the meta facts, the country list."""

from importlib.metadata import PackageNotFoundError, version
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from vuurtoren import domain
from vuurtoren.api.deps import SessionDep, get_or_404, household_or_404, scenario_from_row
from vuurtoren.api.schemas import MetaOut, TaxConfigOut, TaxFieldOut
from vuurtoren.seed import is_example_household
from vuurtoren.tables import HouseholdRow, PersonRow, ScenarioRow
from vuurtoren.tax.config import Unit, resolve_tax_config
from vuurtoren.tax.household import HouseholdTax
from vuurtoren.tax.registry import overlays_for, regime_for, registered_countries

router = APIRouter()

try:
    VERSION = version("vuurtoren")
except PackageNotFoundError:  # the Pyodide build can mount the source tree, not the wheel
    VERSION = "0+unknown"


@router.get("/api/tax-config")
def get_tax_config(
    session: SessionDep,
    year: Annotated[int, Query(ge=1, le=9999)],
    country: str | None = None,
    scenario_id: domain.Id | None = None,
) -> TaxConfigOut:
    """Return the resolved tax config for a year, per field with its provenance.

    This is the tax panel's read model. A scenario_id resolves through that scenario's
    tax overrides, so overridden fields come back with status "user".
    """
    if country is None:
        country = household_or_404(session, None).tax_country
    overrides = None
    if scenario_id is not None:
        overrides = scenario_from_row(get_or_404(session, ScenarioRow, scenario_id)).overrides
    try:
        cfg = resolve_tax_config(country, year, overrides)
        # A country with a config but no residence regime (the US) is unknown here too.
        treatments = sorted(regime_for(country).valid_treatments())
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    # The `Money`/`Rate`/`Year` annotation already drives indexing and range validation.
    # Shipping it lets the panel format and range-check from the
    # same declaration instead of re-deriving one from field names.
    units = {name: unit for unit in Unit for name in type(cfg).fields_with_unit(unit)}
    fields = type(cfg).model_fields
    return TaxConfigOut(
        country=country,
        year=cfg.year,
        currency=type(cfg).currency,
        # The treatments an account may carry under this country's regime. The drawer
        # had an `nl.*` list baked in, which is simply wrong for an Austrian household.
        valid_treatments=treatments,
        fields={
            name: TaxFieldOut(
                value=str(getattr(cfg, name)),
                unit=units.get(name),
                source_year=cfg.source_years[name],
                # The prose next to the field declaration, so a figure the panel has no
                # group for still has a label rather than being dropped.
                description=fields[name].description if name in fields else None,
                status=prov.status,
                source=prov.source,
                sources=list(prov.sources or (prov.source,)),
                verified_on=prov.verified_on.isoformat(),
            )
            for name, prov in sorted(cfg.provenance.items())
        },
    )


@router.get("/api/meta")
def get_meta(session: SessionDep) -> MetaOut:
    """What a first-time reader needs in order to judge the numbers in front of them.

    Two facts that belong together because they answer the same question — "how much
    should I trust this?" — and nothing on the Plan surface was saying either. Whose
    numbers these are was marked only in the browser build, and what the model does not
    cover was written down only in the regime modules' docstrings.
    """
    household = session.query(HouseholdRow).order_by(HouseholdRow.id).first()
    country = household.tax_country if household is not None else None
    limitations = ()
    overlays = ()
    if household is not None and country:
        people = [
            row.to_domain() for row in session.query(PersonRow).filter_by(household_id=household.id)
        ]
        try:
            overlays = overlays_for(people, residence=country)
        except ValueError:
            # Filing statuses the projection would refuse (say, one person MFJ and one
            # MFS): the Plan shows that error itself, so list the residence half only.
            overlays = ()
        try:
            limitations = HouseholdTax(residence=regime_for(country), overlays=overlays).limitations
        except KeyError:
            # An unregistered country is a real state (the field was free text until the
            # select shipped). Say nothing rather than 500 the surface that reads it.
            limitations = ()
    return MetaOut(
        version=VERSION,
        example_data=is_example_household(session),
        tax_country=country,
        # Whose citizenship taxes also reach the household, so the limits read "NL + US".
        overlay_countries=sorted({overlay.citizenship for _, overlay in overlays}),
        limitations=list(limitations),
    )


@router.get("/api/tax-countries")
def list_tax_countries() -> list[str]:
    """The country codes a household may set as its tax country.

    The field was free text, so a typo passed CRUD validation and surfaced as a 404 from
    the projection rather than as an option that was never offered.
    """
    return registered_countries()
