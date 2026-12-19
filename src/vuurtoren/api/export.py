"""Export a household as one JSON document, and import one back."""

from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException

from vuurtoren import domain
from vuurtoren.api.crud import check_treatment
from vuurtoren.api.deps import (
    SessionDep,
    household_or_404,
    household_rows,
    lock_for_write,
    scenario_from_row,
)
from vuurtoren.api.schemas import (
    ActualMonth,
    ExportDocument,
    ImportDocument,
    ImportedCountsOut,
    ImportOut,
    PricePointOut,
)
from vuurtoren.tables import (
    AccountRow,
    ActualMonthRow,
    CashFlowRow,
    HouseholdRow,
    MilestoneRow,
    PersonRow,
    PricePointRow,
    ScenarioRow,
)
from vuurtoren.tax.config import check_tax_override_source_years, pin_tax_override_source_years

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

router = APIRouter()

# Version 2 adds the price year to saved money overrides. Households without
# these overrides can still export version 1.
_EXPORT_VERSIONS = {1, 2}


def _has_tax_price_years(scenarios: list[domain.Scenario]) -> bool:
    return any(
        isinstance(value, domain.TaxMoneyOverride)
        for scenario in scenarios
        for years in scenario.overrides.tax.values()
        for fields in years.values()
        for value in fields.values()
    )


def _export_household(session: Session, household_id: int | None) -> ExportDocument:
    household_row = household_or_404(session, household_id)
    hh_id = household_row.id
    account_rows = household_rows(session, AccountRow, hh_id)
    account_ids = [a.id for a in account_rows]
    price_points = (
        session.query(PricePointRow)
        .filter(PricePointRow.account_id.in_(account_ids))
        .order_by(PricePointRow.id)
        .all()
        if account_ids
        else []
    )
    scenarios = [scenario_from_row(r) for r in household_rows(session, ScenarioRow, hh_id)]
    return ExportDocument(
        version=2 if _has_tax_price_years(scenarios) else 1,
        household=household_row.to_domain(),
        people=[r.to_domain() for r in household_rows(session, PersonRow, hh_id)],
        accounts=[r.to_domain() for r in account_rows],
        price_points=[PricePointOut.model_validate(r) for r in price_points],
        cash_flows=[r.to_domain() for r in household_rows(session, CashFlowRow, hh_id)],
        milestones=[r.to_domain() for r in household_rows(session, MilestoneRow, hh_id)],
        scenarios=scenarios,
        actual_months=[
            ActualMonth.model_validate(r)
            for r in session.query(ActualMonthRow)
            .filter_by(household_id=hh_id)
            .order_by(ActualMonthRow.month)
        ],
    )


@router.get("/api/export")
def export_household(session: SessionDep, household_id: domain.Id | None = None) -> ExportDocument:
    """Return one household and everything hanging off it as a single JSON document."""
    return _export_household(session, household_id)


@router.post("/api/import", status_code=201)
def import_household(doc: ImportDocument, session: SessionDep) -> ImportOut:
    """Load a whole household from an export document into an empty database.

    See `import_document`. A document whose rows name anything outside it, or whose
    scenario a save would refuse, is a 422; a database that already holds a household
    is a 409. Either way nothing is written.
    """
    return import_document(session, doc)


def import_document(session: Session, doc: ImportDocument) -> ImportOut:
    """Write `doc` as the database's only household, or refuse before writing anything.

    Ids are preserved verbatim, which keeps every foreign key valid without remapping —
    including the ones buried in milestone `params` and scenario `overrides` dict-keys.
    That makes the target an *empty* database: the browser build opens one each session
    and a restore starts clean, so any existing household is refused with 409 rather
    than merged. `ImportDocument` has already checked that every reference stays inside
    the document.
    NOTE: preserve-ids-into-empty-DB. Merging into a populated database would mean
    remapping every id (and rewriting those embedded references) — the reason it 409s.
    """
    if doc.version not in _EXPORT_VERSIONS:
        raise HTTPException(
            status_code=422,
            detail=f"unsupported export version {doc.version}; this build reads 1 and 2",
        )

    if doc.version == 1 and _has_tax_price_years(doc.scenarios):
        raise HTTPException(status_code=422, detail="tax price years require export version 2")
    if doc.version == 2:
        try:
            for scenario in doc.scenarios:
                check_tax_override_source_years(scenario.overrides.tax)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Import writes accounts straight to the table, bypassing the create/update gate, so
    # it runs the same check itself — before the emptiness check, because a malformed
    # document is wrong whatever the target database holds.
    for account in doc.accounts:
        check_treatment(doc.household.tax_country, account)

    # Before reading, so a second import waits and then sees the first's household: 409.
    lock_for_write(session)

    # Every other table hangs off a household by foreign key, so no household means
    # no row an imported id could collide with.
    if session.query(HouseholdRow.id).first() is not None:
        raise HTTPException(
            status_code=409,
            detail="this database already holds a household; import fills an empty one",
        )

    # These tables carry ForeignKey columns but no ORM relationship(), so the unit of
    # work cannot order a bulk insert itself. Flush each level before the rows that
    # reference it, or SQLite's per-row FK check fails. One commit at the end: a failure
    # part-way rolls back with the session.
    session.add(HouseholdRow(**doc.household.model_dump()))
    session.flush()
    session.add_all(PersonRow(**p.model_dump()) for p in doc.people)
    session.flush()  # people before accounts, which reference owner_person_id
    session.add_all(AccountRow(**a.model_dump()) for a in doc.accounts)
    session.flush()
    session.add_all(PricePointRow(**pp.model_dump()) for pp in doc.price_points)
    session.add_all(CashFlowRow(**c.model_dump()) for c in doc.cash_flows)
    session.add_all(_milestone_row(m) for m in doc.milestones)
    session.add_all(_scenario_row(s, legacy=doc.version == 1) for s in doc.scenarios)
    session.add_all(ActualMonthRow(**m.model_dump()) for m in doc.actual_months)
    session.commit()

    return ImportOut(
        household_id=doc.household.id,
        imported=ImportedCountsOut(
            people=len(doc.people),
            accounts=len(doc.accounts),
            price_points=len(doc.price_points),
            cash_flows=len(doc.cash_flows),
            milestones=len(doc.milestones),
            scenarios=len(doc.scenarios),
            actual_months=len(doc.actual_months),
        ),
    )


def _milestone_row(m: domain.Milestone) -> MilestoneRow:
    """Build a MilestoneRow, storing `params` as the JSON-safe dict the column holds."""
    data = m.model_dump()
    data["params"] = m.params.model_dump(mode="json")
    return MilestoneRow(**data)


def _scenario_row(s: domain.Scenario, *, legacy: bool) -> ScenarioRow:
    """Build a ScenarioRow with the original price year of each stored amount."""
    data = s.model_dump()
    data["overrides"] = pin_tax_override_source_years(s.overrides, legacy=legacy).model_dump(
        mode="json"
    )
    return ScenarioRow(**data)


@router.delete("/api/households/{household_id}/all", status_code=204)
def delete_household_and_everything(household_id: domain.Id, session: SessionDep) -> None:
    """Delete one household and every row that hangs off it, leaving import a clean target.

    The plain household DELETE refuses while people or accounts still reference it. This
    is the way out of the example household: start empty, or import a saved export.
    Dependants go first, in the reverse of import's insert order, for the FK checks.
    """
    lock_for_write(session)
    hh_id = household_or_404(session, household_id).id
    account_ids = [a for (a,) in session.query(AccountRow.id).filter_by(household_id=hh_id)]
    if account_ids:
        session.query(PricePointRow).filter(PricePointRow.account_id.in_(account_ids)).delete()
    for row_cls in (
        ActualMonthRow,
        CashFlowRow,
        MilestoneRow,
        ScenarioRow,
        AccountRow,
        PersonRow,
    ):
        session.query(row_cls).filter_by(household_id=hh_id).delete()
    session.query(HouseholdRow).filter_by(id=hh_id).delete()
    session.commit()
