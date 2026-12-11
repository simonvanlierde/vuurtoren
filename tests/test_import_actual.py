"""Reading an Actual Budget export: the parser and `POST /api/import/actual/preview`.

The fixture is a real export of a fictional budget; `tests/fixtures/README.md` says how it
was made and what it holds.
"""

import base64
import io
import sqlite3
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from vuurtoren.api import app
from vuurtoren.imports.actual import (
    MAX_COMPRESSED,
    MAX_UNCOMPRESSED,
    ActualImportError,
    read_actual_export,
)

FIXTURE = Path(__file__).parent / "fixtures" / "actual-lighthouse-keepers.zip"
client = TestClient(app)


def _members() -> dict[str, bytes]:
    with zipfile.ZipFile(FIXTURE) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _with_sql(sql: str) -> bytes:
    """The fixture with `sql` run against its database."""
    members = _members()
    db = sqlite3.connect(":memory:")
    db.deserialize(members["db.sqlite"])
    db.execute(sql)
    db.commit()
    members["db.sqlite"] = db.serialize()
    return _zip(members)


def _preview(data: bytes) -> Any:  # noqa: ANN401 -- httpx is not a direct dependency
    return client.post(
        "/api/import/actual/preview", json={"file_b64": base64.b64encode(data).decode()}
    )


def test_balances_to_the_cent() -> None:
    """Each balance sums its live rows; closed and off-budget accounts are flagged."""
    r = _preview(FIXTURE.read_bytes())
    assert r.status_code == 200, r.text
    body = r.json()
    accounts = {a["name"]: a for a in body["accounts"]}
    assert {n: a["balance"] for n, a in accounts.items()} == {
        "Harbour Current": "18518.82",
        "Gull Savings": "10500.00",
        "Tidewater Index Fund": "25750.50",
        "Old Rowing Club": "0.00",
    }
    assert accounts["Tidewater Index Fund"]["offbudget"] is True
    assert accounts["Old Rowing Club"]["closed"] is True
    assert body["budget_name"] == "Lighthouse Keepers"


def test_twelve_month_averages() -> None:
    """Jan to Dec 2026; the split counts its two halves once, starting balances not at all."""
    preview = read_actual_export(FIXTURE.read_bytes())
    assert preview.months == 12
    assert preview.as_of == date(2026, 12, 10)
    assert preview.income_monthly_average == Decimal("3123.45")
    # Usual Expenses: 12 x 412.34 food - 20.50 refund + 100 + 200 split halves = 5227.58.
    assert {s.group: s.monthly_average for s in preview.spending} == {
        "Housing": Decimal("1250.00"),
        "Usual Expenses": Decimal("435.63"),
    }


def test_a_tombstoned_row_is_ignored() -> None:
    """The fixture holds a deleted 999.99 in General; reviving it moves both numbers."""
    revived = read_actual_export(
        _with_sql("UPDATE transactions SET tombstone = 0 WHERE amount = -99999")
    )
    spending = {s.group: s.monthly_average for s in revived.spending}
    assert spending["Usual Expenses"] == Decimal("518.96")
    assert next(a.balance for a in revived.accounts if a.name == "Harbour Current") == Decimal(
        "17518.83"
    )
    tombstoned_account = read_actual_export(
        _with_sql("UPDATE accounts SET tombstone = 1 WHERE name = 'Gull Savings'")
    )
    assert "Gull Savings" not in {a.name for a in tombstoned_account.accounts}


def test_a_transfer_is_kept_out_of_spending() -> None:
    """Actual lets an on- to off-budget transfer carry a category; it is still not spending."""
    data = _with_sql(
        "UPDATE transactions SET category = (SELECT id FROM categories WHERE name = 'Food')"
        " WHERE transferred_id IS NOT NULL"
    )
    spending = {s.group: s.monthly_average for s in read_actual_export(data).spending}
    assert spending["Usual Expenses"] == Decimal("435.63")


def test_a_folder_wrapped_export_is_read() -> None:
    """A zip of the budget's folder, not of its two files, reads the same."""
    members = {
        "Lighthouse Keepers/": b"",
        **{f"Lighthouse Keepers/{n}": d for n, d in _members().items()},
    }
    assert len(read_actual_export(_zip(members)).accounts) == 4


def _bomb() -> bytes:
    """A zip whose db.sqlite inflates past the uncompressed limit from a few hundred kB."""
    buf = io.BytesIO()
    chunk = b"\0" * (1 << 20)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("metadata.json", b"{}")
        with zf.open("db.sqlite", "w", force_zip64=True) as f:
            for _ in range(MAX_UNCOMPRESSED // len(chunk) + 1):
                f.write(chunk)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        pytest.param(b"not a zip at all", "not a zip", id="non-zip"),
        pytest.param(_bomb(), "uncompressed", id="zip-bomb"),
        pytest.param(_zip({**_members(), "notes.txt": b"x"}), "members", id="too-many-members"),
        pytest.param(_zip({"../db.sqlite": b"x", "metadata.json": b"{}"}), "path", id="traversal"),
        pytest.param(
            _zip({"/db.sqlite": b"x", "metadata.json": b"{}"}), "path", id="absolute-path"
        ),
        pytest.param(
            _zip({"a/b/db.sqlite": b"x", "a/b/metadata.json": b"{}"}), "path", id="nested-folder"
        ),
        pytest.param(
            _zip({"db.sqlite": b"x", "budget.json": b"{}"}),
            "db.sqlite and metadata.json",
            id="wrong-names",
        ),
        pytest.param(
            _zip({"db.sqlite": b"not sqlite", "metadata.json": b"{}"}),
            "Actual",
            id="not-a-database",
        ),
        pytest.param(
            _zip({"db.sqlite": sqlite3.connect(":memory:").serialize(), "metadata.json": b"{}"}),
            "Actual",
            id="empty-database",
        ),
    ],
)
def test_a_bad_file_is_a_422(data: bytes, message: str) -> None:
    """The file is a trust boundary: each refusal says why, none is a 500."""
    r = _preview(data)
    assert r.status_code == 422, r.text
    assert message in r.json()["detail"]


def test_a_file_over_the_compressed_limit_is_refused() -> None:
    """The size check runs before the zip is opened."""
    with pytest.raises(ActualImportError, match="20 MB"):
        read_actual_export(b"\0" * (MAX_COMPRESSED + 1))


def test_bad_base64_is_a_422() -> None:
    """A body that does not decode is the client's error."""
    r = client.post("/api/import/actual/preview", json={"file_b64": "not base64!"})
    assert r.status_code == 422
