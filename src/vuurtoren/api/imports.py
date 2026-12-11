"""Preview what a budgeting app's export would bring in. Reads the file; writes nothing."""

import base64
import binascii

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from vuurtoren.imports.actual import (
    MAX_COMPRESSED,
    ActualImportError,
    ActualPreview,
    read_actual_export,
)

router = APIRouter()


class ActualFileIn(BaseModel):
    """An Actual Budget export zip, as Actual's "Export data" saves it."""

    # Base64 in JSON, so one body works the same over HTTP and the Pyodide worker message.
    file_b64: str = Field(max_length=-(-MAX_COMPRESSED // 3) * 4)


@router.post("/api/import/actual/preview")
def preview_actual(body: ActualFileIn) -> ActualPreview:
    """Accounts with balances, 12-month spending per category group, and income.

    Anything that is not a readable Actual Budget export is a 422 that says why.
    """
    try:
        return read_actual_export(base64.b64decode(body.file_b64, validate=True))
    except (binascii.Error, ActualImportError) as e:
        detail = "The file is not valid base64." if isinstance(e, binascii.Error) else str(e)
        raise HTTPException(status_code=422, detail=detail) from e
