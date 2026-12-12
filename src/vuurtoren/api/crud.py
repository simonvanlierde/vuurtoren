"""Generic CRUD over the household tables."""

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError
from sqlalchemy import text

from vuurtoren import domain
from vuurtoren.api.deps import SessionDep, get_or_404, household_or_404, scenario_from_row
from vuurtoren.api.schemas import (
    AccountIn,
    CashFlowIn,
    HouseholdIn,
    MilestoneIn,
    PersonIn,
    PricePointIn,
    PricePointOut,
    ScenarioIn,
)
from vuurtoren.tables import (
    AccountRow,
    CashFlowRow,
    HouseholdRow,
    MilestoneRow,
    PersonRow,
    PricePointRow,
    ScenarioRow,
)
from vuurtoren.tax.registry import Tagged, UnknownTreatmentError, check_treatments, regime_for

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from decimal import Decimal

    from pydantic import BaseModel
    from sqlalchemy.orm import Session

router = APIRouter()


def _register_crud(
    router: APIRouter,
    path: str,
    name: str,
    row_cls: type[Any],
    in_schema: type[BaseModel],
    out_schema: type[BaseModel],
    to_domain: Callable[[Any], BaseModel] = lambda r: r.to_domain(),
    to_kwargs: Callable[[BaseModel], dict[str, Any]] | None = None,
    validate: Callable[[Any, Session], None] | None = None,
) -> None:
    """Wire POST/GET (list)/PUT/DELETE for one table under /api.

    `to_domain` maps a fetched row to the response schema (defaults to its own
    `to_domain()`); `to_kwargs` maps a validated request body to row constructor
    kwargs (defaults to `body.model_dump()` — overridden for the two JSON-column
    tables, where a nested Decimal/date has to become a JSON-safe string first).

    `validate` runs on create and update for a check pydantic cannot make on its own,
    because it needs the database — an account's `tax_treatment` is only meaningful
    against its household's tax country.
    """
    to_kwargs = to_kwargs or (lambda body: body.model_dump())

    def checked(body: BaseModel, session: Session) -> None:
        if validate is None:
            return
        # Take the write lock before `validate` reads: the session's BEGIN is deferred, and
        # a read snapshot that another request writes past cannot become a write. Two
        # scenarios the client saves at once failed with "database is locked".
        session.execute(text(f"DELETE FROM {row_cls.__tablename__} WHERE 0"))  # noqa: S608 -- a table name
        validate(body, session)

    # `in_schema`/`out_schema` are runtime variables holding a Pydantic model class, not
    # literal types, so ty cannot follow them into a parameter annotation or a
    # `list[...]` type-form. FastAPI only needs the runtime class to build the route.
    @router.post(f"/api/{path}", response_model=out_schema, status_code=201, name=f"create_{name}")
    def create(body: in_schema, session: SessionDep) -> BaseModel:  # ty: ignore[invalid-type-form]
        checked(body, session)
        row = row_cls(**to_kwargs(body))
        session.add(row)
        session.commit()
        session.refresh(row)
        return to_domain(row)

    @router.get(f"/api/{path}", response_model=list[out_schema], name=f"list_{name}")  # ty: ignore[invalid-type-form]
    def list_all(session: SessionDep) -> list[BaseModel]:
        rows = session.query(row_cls).order_by(row_cls.id).all()
        return [to_domain(r) for r in rows]

    @router.put(f"/api/{path}/{{item_id}}", response_model=out_schema, name=f"update_{name}")
    def update(
        item_id: domain.Id,
        body: in_schema,  # ty: ignore[invalid-type-form]
        session: SessionDep,
    ) -> BaseModel:
        checked(body, session)
        row = get_or_404(session, row_cls, item_id)
        for k, v in to_kwargs(body).items():
            setattr(row, k, v)
        session.commit()
        session.refresh(row)
        return to_domain(row)

    @router.delete(f"/api/{path}/{{item_id}}", status_code=204, name=f"delete_{name}")
    def delete(item_id: domain.Id, session: SessionDep) -> None:
        session.delete(get_or_404(session, row_cls, item_id))
        session.commit()


def check_treatment(tax_country: str, account: Tagged) -> None:
    """Answer 422 for a tax_treatment the country's regime does not know.

    The field was free text, so `nl.box3_investmnet` saved cleanly and then taxed
    nothing at all — a silent zero rather than an error. A household on an unregistered
    country (a row stored before the country was checked) is refused too: no projection
    could run on it.
    """
    try:
        check_treatments([account], tax_country)
    except UnknownTreatmentError as e:
        raise HTTPException(
            status_code=422,
            detail=(
                f"tax_treatment {account.tax_treatment!r} is not one the "
                f"{tax_country} regime knows: {sorted(e.valid)}"
            ),
        ) from None
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


def validate_account(body: AccountIn, session: Session) -> None:
    """Gate an account create/update on its household's regime."""
    check_treatment(household_or_404(session, body.household_id).tax_country, body)


def _validate_milestone(body: MilestoneIn, session: Session) -> None:
    """Refuse a milestone naming a person who is not in its household.

    Saved unchecked, it was refused only at projection time, so the Plan answered 400
    until the row was fixed.
    """
    ids = {
        p.id for p in session.query(PersonRow).filter(PersonRow.household_id == body.household_id)
    }
    named = [
        getattr(body.params, "person_id", None),
        getattr(body.params, "buyer_person_id", None),
        body.age_person_id,
    ]
    unknown = sorted({i for i in named if i is not None and i not in ids})
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown person id(s) {unknown}")
    if isinstance(body.params, domain.ChangeTaxResidence):
        _check_move(session, body.household_id, body.label, body.params)
    if isinstance(body.params, domain.Rebalance):
        _check_rebalance_accounts(session, body.household_id, body.params.equity_share)


def _check_move(
    session: Session, household_id: int, label: str, move: domain.ChangeTaxResidence
) -> None:
    """Refuse a move that leaves an account on a key the new country does not know.

    A retag naming an unknown account is refused too. An account added after the move is
    caught at projection.
    """
    _check_known_ids(session, AccountRow, household_id, move.retag, "retag")
    rows = session.query(AccountRow).filter(AccountRow.household_id == household_id)
    after = [
        SimpleNamespace(name=r.name, tax_treatment=move.retag.get(r.id, r.tax_treatment))
        for r in rows
    ]
    try:
        check_treatments(after, move.country)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"milestone {label!r}: {e}") from None


def _validate_scenario(body: ScenarioIn, session: Session) -> None:
    """Refuse overrides no projection could apply.

    That is an override aimed at a row outside the household, or an added milestone a
    milestone save would refuse.

    Saved unchecked, every projection of the scenario answered 400 or 500.
    """
    _check_known_ids(session, AccountRow, body.household_id, body.overrides.accounts, "accounts")
    _check_known_ids(
        session, CashFlowRow, body.household_id, body.overrides.cash_flows, "cash_flows"
    )
    for i, added in enumerate(body.overrides.added_milestones):
        try:
            # The projection reads each entry as a domain.Milestone, id included.
            domain.Milestone.model_validate(added)
            milestone = MilestoneIn.model_validate({**added, "household_id": body.household_id})
        except ValidationError as e:
            error = e.errors()[0]
            where = ".".join(str(part) for part in error["loc"])
            detail = f"added_milestones[{i}]: {where}: {error['msg']}"
            raise HTTPException(status_code=422, detail=detail) from None
        _validate_milestone(milestone, session)


def _check_known_ids(
    session: Session, row_cls: type[Any], household_id: int, keyed: Mapping[int, object], what: str
) -> None:
    """Answer 422 when a key of `keyed` is not the id of one of the household's rows."""
    if not keyed:
        return
    known = {r.id for r in session.query(row_cls).filter(row_cls.household_id == household_id)}
    if unknown := sorted(set(keyed) - known):
        raise HTTPException(status_code=422, detail=f"{what} names unknown id(s) {unknown}")


def _check_rebalance_accounts(session: Session, household_id: int, share: Decimal) -> None:
    """Refuse a rebalance with no equity or no bond account to put its share into.

    An account counts toward its kind when its starting treatment is one the sweep may
    use, or when a stored move retags it onto one the new country's sweep may use: a
    lijfrente bond account a move to Austria retags to `at.investment` is fair game after
    the move. Whether the move comes before the rebalance, and whether an account is
    liquid yet, depend on the month it fires, which the projection checks. A side whose
    share is zero needs no account.
    """

    def excluded(country: str) -> frozenset[str]:
        try:
            return regime_for(country).sweep_excluded_treatments()
        except KeyError:
            return frozenset()

    country = household_or_404(session, household_id).tax_country
    accounts = session.query(AccountRow).filter(AccountRow.household_id == household_id).all()
    usable = {row.id for row in accounts if row.tax_treatment not in excluded(country)}
    for row in session.query(MilestoneRow).filter(MilestoneRow.household_id == household_id):
        if row.params.get("type") == "change_tax_residence":
            left_out = excluded(row.params["country"])
            usable |= {
                int(i)
                for i, treatment in row.params.get("retag", {}).items()
                if treatment not in left_out
            }
    kinds = {row.kind for row in accounts if row.id in usable}
    needed = {"an equity account": (domain.AccountKind.EQUITY, share > 0)}
    needed["a bond account"] = (domain.AccountKind.BOND, share < 1)
    missing = [name for name, (kind, wanted) in needed.items() if wanted and kind not in kinds]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=(
                f"a rebalance to {share} equity needs {' and '.join(missing)} outside a pension"
            ),
        )


_register_crud(router, "households", "household", HouseholdRow, HouseholdIn, domain.Household)
_register_crud(router, "people", "person", PersonRow, PersonIn, domain.Person)
_register_crud(
    router,
    "accounts",
    "account",
    AccountRow,
    AccountIn,
    domain.Account,
    validate=validate_account,
)
_register_crud(router, "cash-flows", "cash_flow", CashFlowRow, CashFlowIn, domain.CashFlow)
_register_crud(
    router,
    "milestones",
    "milestone",
    MilestoneRow,
    MilestoneIn,
    domain.Milestone,
    validate=_validate_milestone,
    to_kwargs=lambda body: {
        **body.model_dump(exclude={"params"}),
        "params": body.params.model_dump(mode="json"),  # ty: ignore[missing-attribute]
    },
)
_register_crud(
    router,
    "scenarios",
    "scenario",
    ScenarioRow,
    ScenarioIn,
    domain.Scenario,
    to_domain=scenario_from_row,
    validate=_validate_scenario,
    to_kwargs=lambda body: {
        **body.model_dump(exclude={"overrides"}),
        "overrides": body.overrides.model_dump(mode="json"),  # ty: ignore[missing-attribute]
    },
)
_register_crud(
    router,
    "price-points",
    "price_point",
    PricePointRow,
    PricePointIn,
    PricePointOut,
    PricePointOut.model_validate,
)
