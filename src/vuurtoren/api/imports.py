"""A budgeting app's export: preview what it holds, then write the rows the user mapped.

The preview reads the file and writes nothing. The apply takes the mapping the client
built from the preview, not the file.
"""

import base64
import binascii
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError, model_validator

from vuurtoren import domain
from vuurtoren.api.crud import validate_account
from vuurtoren.api.deps import SessionDep, get_or_404, household_or_404, lock_for_write
from vuurtoren.api.schemas import (
    MAX_STORED_MONTHS,
    AccountIn,
    ActualMonth,
    ActualMonthIn,
    CashFlowIn,
    check_one_row_per_month,
)
from vuurtoren.imports.actual import read_actual_export
from vuurtoren.imports.common import MAX_COMPRESSED, BudgetPreview, ExportFileError
from vuurtoren.imports.sure import read_sure_export
from vuurtoren.tables import AccountRow, ActualMonthRow, CashFlowRow, PricePointRow

if TYPE_CHECKING:
    from collections.abc import Callable

router = APIRouter()


class ExportFileIn(BaseModel):
    """A budgeting app's export zip, as the app saves it."""

    # Base64 in JSON, so one body works the same over HTTP and the Pyodide worker message.
    file_b64: str = Field(max_length=-(-MAX_COMPRESSED // 3) * 4)


def _preview(body: ExportFileIn, read: Callable[[bytes], BudgetPreview]) -> BudgetPreview:
    try:
        return read(base64.b64decode(body.file_b64, validate=True))
    except (binascii.Error, ExportFileError) as e:
        detail = "The file is not valid base64." if isinstance(e, binascii.Error) else str(e)
        raise HTTPException(status_code=422, detail=detail) from e


@router.post("/api/import/actual/preview")
def preview_actual(body: ExportFileIn) -> BudgetPreview:
    """Accounts with balances, 12-month spending per category group, and income.

    Anything that is not a readable Actual Budget export is a 422 that says why.
    """
    return _preview(body, read_actual_export)


@router.post("/api/import/sure/preview")
def preview_sure(body: ExportFileIn) -> BudgetPreview:
    """Accounts with balances, 12-month spending per top-level category, and income.

    Anything that is not a readable Sure export is a 422 that says why.
    """
    return _preview(body, read_sure_export)


class AccountValueIn(BaseModel):
    """A new `manual_value` for an existing MANUAL account with no price points."""

    account_id: domain.Id
    manual_value: domain.Amount


class ImportApplyIn(BaseModel):
    """The rows a mapped import writes. An account the user skipped is in no list."""

    new_accounts: list[AccountIn] = []
    updates: list[AccountValueIn] = []
    cash_flows: list[CashFlowIn] = []
    actual_months: list[ActualMonthIn] = Field(default=[], max_length=120)
    """The preview's `monthly_spending`; a month already stored is replaced."""

    @model_validator(mode="after")
    def _one_row_per_month(self) -> ImportApplyIn:
        check_one_row_per_month(self.actual_months)
        return self


class ImportApplied(BaseModel):
    """How many rows the import wrote."""

    accounts_created: int
    accounts_updated: int
    cash_flows_created: int
    actual_months_stored: int


@router.post("/api/import/apply", status_code=201)
def apply_import(body: ImportApplyIn, session: SessionDep) -> ImportApplied:
    """Write the mapped rows in one transaction.

    Each row passes the checks its CRUD route makes. One refused row is a 404 or 422
    that names it, and nothing is written.
    """
    lock_for_write(session)
    for account in body.new_accounts:
        validate_account(account, session)
        session.add(AccountRow(**account.model_dump()))
    seen: set[int] = set()
    for update in body.updates:
        row = get_or_404(session, AccountRow, update.account_id)
        if update.account_id in seen:
            raise HTTPException(
                status_code=422, detail=f"account {row.name!r} is mapped from two accounts"
            )
        seen.add(update.account_id)
        # The projection opens on an account's latest price point, so a new manual_value
        # would be saved and then ignored.
        if (
            row.price_source is not domain.PriceSource.MANUAL
            or session.query(PricePointRow).filter_by(account_id=row.id).first()
        ):
            raise HTTPException(
                status_code=422,
                detail=f"account {row.name!r} takes its value from price points, not a balance",
            )
        try:
            checked = AccountIn.model_validate(
                {**row.to_domain().model_dump(), "manual_value": update.manual_value}
            )
        except ValidationError as e:
            error = e.errors()[0]
            where = ".".join(str(part) for part in error["loc"])
            raise HTTPException(
                status_code=422, detail=f"account {row.name!r}: {where}: {error['msg']}"
            ) from e
        validate_account(checked, session)
        row.manual_value = update.manual_value
    for flow in body.cash_flows:
        household_or_404(session, flow.household_id)
        session.add(CashFlowRow(**flow.model_dump()))
    for month in body.actual_months:
        household_or_404(session, month.household_id)
        session.merge(ActualMonthRow(**month.model_dump()))
    session.flush()
    for household_id in {m.household_id for m in body.actual_months}:
        if session.query(ActualMonthRow).filter_by(household_id=household_id).count() > (
            MAX_STORED_MONTHS
        ):
            raise HTTPException(
                status_code=422,
                detail=f"a household stores at most {MAX_STORED_MONTHS} months of spending",
            )
    # The only commit: a refused row above raises first, and the session rolls back on close.
    session.commit()
    return ImportApplied(
        accounts_created=len(body.new_accounts),
        accounts_updated=len(body.updates),
        cash_flows_created=len(body.cash_flows),
        actual_months_stored=len(body.actual_months),
    )


@router.get("/api/actual-months")
def list_actual_months(session: SessionDep) -> list[ActualMonth]:
    """Every stored month of actual spending, oldest first."""
    rows = session.query(ActualMonthRow).order_by(ActualMonthRow.household_id, ActualMonthRow.month)
    return [ActualMonth.model_validate(r) for r in rows]
