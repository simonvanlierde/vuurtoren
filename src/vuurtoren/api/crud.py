"""Generic CRUD over the household tables."""

from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from vuurtoren import domain
from vuurtoren.api.deps import (
    SessionDep,
    assemble_plan,
    get_or_404,
    household_or_404,
    lock_for_write,
    scenario_from_row,
)
from vuurtoren.api.schemas import (
    AccountIn,
    CashFlowIn,
    HouseholdIn,
    MilestoneIn,
    PersonIn,
    PlanRequestBase,
    PricePointIn,
    PricePointOut,
    ScenarioIn,
)
from vuurtoren.engine.milestones import check_milestones
from vuurtoren.scenarios import apply_scenario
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
    from collections.abc import Callable
    from decimal import Decimal

    from pydantic import BaseModel
    from sqlalchemy.orm import Session

    from vuurtoren.domain import PlanInput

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
    validate: Callable[[Any, Session, int | None], None] | None = None,
) -> None:
    """Wire POST/GET (list)/PUT/DELETE for one table under /api.

    `to_domain` maps a fetched row to the response schema (defaults to its own
    `to_domain()`); `to_kwargs` maps a validated request body to row constructor
    kwargs (defaults to `body.model_dump()` — overridden for the two JSON-column
    tables, where a nested Decimal/date has to become a JSON-safe string first).

    `validate` runs on create and update for a check pydantic cannot make on its own,
    because it needs the database — an account's `tax_treatment` is only meaningful
    against its household's tax country. It gets the row's id on update, None on create.
    """
    to_kwargs = to_kwargs or (lambda body: body.model_dump())

    # `in_schema`/`out_schema` are runtime variables holding a Pydantic model class, not
    # literal types, so ty cannot follow them into a parameter annotation or a
    # `list[...]` type-form. FastAPI only needs the runtime class to build the route.
    @router.post(f"/api/{path}", response_model=out_schema, status_code=201, name=f"create_{name}")
    def create(body: in_schema, session: SessionDep) -> BaseModel:  # ty: ignore[invalid-type-form]
        lock_for_write(session)
        if validate is not None:
            validate(body, session, None)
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
        lock_for_write(session)
        row = get_or_404(session, row_cls, item_id)
        if validate is not None:
            validate(body, session, item_id)
        for k, v in to_kwargs(body).items():
            setattr(row, k, v)
        session.commit()
        session.refresh(row)
        return to_domain(row)

    @router.delete(f"/api/{path}/{{item_id}}", status_code=204, name=f"delete_{name}")
    def delete(item_id: domain.Id, session: SessionDep) -> None:
        lock_for_write(session)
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


def validate_account(body: AccountIn, session: Session, _item_id: int | None = None) -> None:
    """Gate an account create/update on its household's regime."""
    check_treatment(household_or_404(session, body.household_id).tax_country, body)


def _check_people(body: MilestoneIn, session: Session) -> None:
    """Refuse a milestone naming a person who is not in its household."""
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


def _validate_milestone(body: MilestoneIn, session: Session, item_id: int | None = None) -> None:
    """Refuse a milestone the projection would refuse, before it is saved.

    Saved unchecked, it was refused only at projection time, so the Plan answered 400
    until the row was fixed. The checks are the projection's own, on the household's plan
    with this milestone in place of its stored version.
    """
    _check_people(body, session)
    # 0 for a new row: the engine's unsaved rows use 0 and below.
    candidate = domain.Milestone(id=item_id or 0, **body.model_dump())
    plan = _stored_plan(session, body.household_id)
    others = [m for m in plan.milestones if m.id != item_id]
    _check_plan(replace(plan, milestones=[*others, candidate]), [candidate])


def _validate_scenario(body: ScenarioIn, session: Session, _item_id: int | None = None) -> None:
    """Refuse a scenario the projection would refuse, before it is saved.

    The overrides are applied as the projection applies them, then its milestone checks
    run on the result, so an added move or rebalance sees the scenario's own accounts and
    moves. Saved unchecked, every projection of the scenario answered 400 or 500.
    """
    added: list[domain.Milestone] = []
    for i, entry in enumerate(body.overrides.added_milestones):
        try:
            # The projection reads each entry as a domain.Milestone, id included; a save
            # bounds it as MilestoneIn.
            milestone = domain.Milestone.model_validate(entry)
            checked = MilestoneIn.model_validate({**entry, "household_id": body.household_id})
        except ValidationError as e:
            raise HTTPException(
                status_code=422, detail=f"added_milestones[{i}]: {_first_error(e)}"
            ) from None
        _check_people(checked, session)
        added.append(milestone)
    scenario = domain.Scenario(
        id=0, household_id=body.household_id, name=body.name, overrides=body.overrides
    )
    try:
        applied, _ = apply_scenario(_stored_plan(session, body.household_id), scenario)
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=_first_error(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    _check_plan(applied, added)


def _first_error(e: ValidationError) -> str:
    error = e.errors()[0]
    return f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"


def _stored_plan(session: Session, household_id: int) -> PlanInput:
    """The household's stored plan, as a projection request would assemble it."""
    # The start is a placeholder: `check_milestones` does not read it.
    request = PlanRequestBase(household_id=household_id, start=date(2000, 1, 1))
    return assemble_plan(session, request)[0]


def _check_plan(plan: PlanInput, new: list[domain.Milestone]) -> None:
    """Answer 422 for a milestone in `plan` the projection would refuse.

    Each of the `new` ones that rebalances also needs an account on both sides.
    """
    try:
        check_milestones(plan)
    except (ValueError, NotImplementedError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    for milestone in new:
        if isinstance(milestone.params, domain.Rebalance):
            _check_rebalance_accounts(plan, milestone.params.equity_share)


def _check_rebalance_accounts(plan: PlanInput, share: Decimal) -> None:
    """Refuse a rebalance with no equity or no bond account to put its share into.

    An account counts toward its kind when its starting treatment is one the sweep may
    use, or when a move in the plan retags it onto one the new country's sweep may use: a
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

    usable = {
        a.id for a in plan.accounts if a.tax_treatment not in excluded(plan.household.tax_country)
    }
    for m in plan.milestones:
        if isinstance(m.params, domain.ChangeTaxResidence):
            left_out = excluded(m.params.country)
            usable |= {i for i, treatment in m.params.retag.items() if treatment not in left_out}
    kinds = {a.kind for a in plan.accounts if a.id in usable}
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
