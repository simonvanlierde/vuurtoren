# ruff: noqa: S608 -- the tests write SQL into their own copy of the fixture
"""Reading an Actual Budget export: the parser and `POST /api/import/actual/preview`.

The fixture is a real export of a fictional budget; `tests/fixtures/README.md` says how it
was made and what it holds.
"""

import base64
import io
import sqlite3
import time
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from vuurtoren.api import app
from vuurtoren.domain import AccountKind
from vuurtoren.imports import actual, common
from vuurtoren.imports.actual import read_actual_export
from vuurtoren.imports.common import MAX_COMPRESSED, MAX_UNCOMPRESSED, ExportFileError

FIXTURE = Path(__file__).parent / "fixtures" / "actual-lighthouse-keepers.zip"
client = TestClient(app, raise_server_exceptions=False)
TODAY = date(2027, 1, 15)
"""A day after the fixture's last complete month, December 2026."""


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
    db.executescript(sql)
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


def test_an_overdrawn_account_is_suggested_as_a_debt() -> None:
    """A negative balance saves only as a debt, so that is the kind the preview suggests."""
    data = _with_sql(
        """UPDATE transactions SET amount = amount - 2000000
           WHERE starting_balance_flag = 1
             AND acct = (SELECT id FROM accounts WHERE name = 'Gull Savings')"""
    )
    accounts = {a.name: a for a in read_actual_export(data, TODAY).accounts}
    assert (accounts["Gull Savings"].balance, accounts["Gull Savings"].kind) == (
        Decimal("-9500.00"),
        AccountKind.DEBT,
    )
    assert accounts["Harbour Current"].kind is AccountKind.CASH


def test_twelve_month_averages() -> None:
    """Jan to Dec 2026; the split counts its two halves once, starting balances not at all."""
    preview = read_actual_export(FIXTURE.read_bytes(), TODAY)
    assert (preview.first_month, preview.last_month, preview.months) == (
        date(2026, 1, 1),
        date(2026, 12, 1),
        12,
    )
    assert preview.currency is None
    assert preview.income_monthly_average == Decimal("3123.45")
    # Usual Expenses: 12 x 412.34 food - 20.50 refund + 100 + 200 split halves = 5227.58.
    assert {s.group: s.monthly_average for s in preview.spending} == {
        "Housing": Decimal("1250.00"),
        "Usual Expenses": Decimal("435.63"),
    }


def test_a_tombstoned_row_is_ignored() -> None:
    """The fixture holds a deleted 999.99 in General; reviving it moves both numbers."""
    revived = read_actual_export(
        _with_sql("UPDATE transactions SET tombstone = 0 WHERE amount = -99999"), TODAY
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
    spending = {s.group: s.monthly_average for s in read_actual_export(data, TODAY).spending}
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
            "SQLite",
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
    with pytest.raises(ExportFileError, match="20 MiB"):
        read_actual_export(b"\0" * (MAX_COMPRESSED + 1))


def test_bad_base64_is_a_422() -> None:
    """A body that does not decode is the client's error."""
    r = client.post("/api/import/actual/preview", json={"file_b64": "not base64!"})
    assert r.status_code == 422


# A copy of one January grocery row, moved to `date` with `amount`.
_COPY_ROW = (
    "INSERT INTO transactions (id, acct, category, amount, date, tombstone, isParent, isChild,"
    " starting_balance_flag) SELECT id || '-{tag}', acct, category, {amount}, {date}, 0, 0, 0, 0"
    " FROM transactions WHERE amount = -41234 AND date = 20260110"
)


@pytest.mark.parametrize(
    ("sql", "today", "window", "usual"),
    [
        pytest.param(
            _COPY_ROW.format(tag="old", amount=-500000, date=20250610),
            TODAY,
            (date(2026, 1, 1), date(2026, 12, 1), 12),
            "435.63",
            id="more-than-12-months",
        ),
        # Jan-Jun: 6 x 412.34 - 20.50 refund + 300 split = 2753.54.
        pytest.param(
            "", date(2026, 7, 15), (date(2026, 1, 1), date(2026, 6, 1), 6), "458.92", id="fewer"
        ),
        # Data runs to 10 Dec and today is 11 Dec: December is dropped. Jan-Nov = 4815.24.
        pytest.param(
            "",
            date(2026, 12, 11),
            (date(2026, 1, 1), date(2026, 11, 1), 11),
            "437.75",
            id="partial-last-month",
        ),
        # Without the 1 January salary the data starts on 2 January: January is dropped.
        pytest.param(
            "DELETE FROM transactions WHERE date = 20260101",
            date(2026, 7, 15),
            (date(2026, 2, 1), date(2026, 6, 1), 5),
            "468.24",
            id="partial-first-month",
        ),
        pytest.param(
            _COPY_ROW.format(tag="future", amount=-500000, date=20270320),
            TODAY,
            (date(2026, 1, 1), date(2026, 12, 1), 12),
            "435.63",
            id="future-date",
        ),
    ],
)
def test_the_window_is_complete_months_up_to_today(
    sql: str, today: date, window: tuple[date, date, int], usual: str
) -> None:
    """Up to 12 complete months, none after today: a partial month would skew the average."""
    preview = read_actual_export(_with_sql(sql) if sql else FIXTURE.read_bytes(), today)
    assert (preview.first_month, preview.last_month, preview.months) == window
    assert {s.group: s.monthly_average for s in preview.spending}["Usual Expenses"] == Decimal(
        usual
    )


def test_uncategorized_inflows_are_reported_apart() -> None:
    """An uncategorized inflow is not a refund of uncategorized spending: the user decides."""
    data = _with_sql(
        _COPY_ROW.format(tag="in", amount=120000, date=20260315)
        + ";"
        + _COPY_ROW.format(tag="out", amount=-24000, date=20260316)
        + "; UPDATE transactions SET category = NULL WHERE id LIKE '%-in' OR id LIKE '%-out'"
    )
    preview = read_actual_export(data, TODAY)
    assert preview.uncategorized_inflow_monthly_average == Decimal("100.00")
    assert {s.group: s.monthly_average for s in preview.spending}[None] == Decimal("20.00")


@pytest.mark.parametrize(
    ("code", "flagged"), [("USD", "USD"), ("EUR", None), ("", None)], ids=["usd", "eur", "unset"]
)
def test_a_budget_in_another_currency_is_flagged(code: str, flagged: str | None) -> None:
    """Amounts are not converted, so a non-euro budget names its currency for the client."""
    data = _with_sql(
        f"INSERT INTO preferences (id, value) VALUES ('defaultCurrencyCode', '{code}')"
    )
    assert read_actual_export(data, TODAY).currency == flagged


_SLOW_VIEW = (
    "DROP TABLE category_mapping; CREATE VIEW category_mapping AS WITH RECURSIVE r(i) AS"
    " (SELECT 1 UNION ALL SELECT i + 1 FROM r WHERE i < 30000000)"
    " SELECT CAST(i AS TEXT) AS id, CAST(i AS TEXT) AS transferId FROM r"
)


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        pytest.param(_SLOW_VIEW, "category_mapping", id="view-for-a-table"),
        pytest.param(
            "DROP VIEW v_categories; DROP TABLE categories; CREATE VIRTUAL TABLE categories"
            " USING fts5(id, name, cat_group, is_income, tombstone)",
            "categories",
            id="virtual-table",
        ),
        pytest.param(
            "CREATE VIEW slow AS " + _SLOW_VIEW.split(" AS ", 1)[1] + ";"
            " CREATE TRIGGER t AFTER INSERT ON accounts BEGIN SELECT * FROM slow; END",
            None,
            id="trigger-never-fires",
        ),
    ],
)
def test_the_files_own_sql_never_runs(sql: str, message: str | None) -> None:
    """Every table read must be a real table, so a planted view cannot hang the request."""
    start = time.monotonic()
    data = _with_sql(sql)
    if message is None:
        assert read_actual_export(data, TODAY).months == 12
    else:
        with pytest.raises(ExportFileError, match=message):
            read_actual_export(data, TODAY)
    assert time.monotonic() - start < 10


def test_a_slow_query_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """A database big enough to read slowly stops at the deadline with a 422, not a hang."""
    monkeypatch.setattr(common, "READ_SECONDS", -1)
    with pytest.raises(ExportFileError, match="longer than"):
        read_actual_export(FIXTURE.read_bytes(), TODAY)


def _bad_utf8_name() -> bytes:
    raw = bytearray(_zip({"db.sqlite": b"x", "metadata.json": b"{}"}))
    k = raw.find(b"PK\x01\x02")
    raw[k + 9] |= 0x08  # bit 11 of the flags: the name is UTF-8
    raw[raw.find(b"db.sqlite", k)] = 0xFF
    return bytes(raw)


_ROW = "WHERE amount = -41234 AND date = 20260310"


def _without_views() -> str:
    """SQL dropping the fixture's views, which pin the columns they read."""
    db = sqlite3.connect(":memory:")
    db.deserialize(_members()["db.sqlite"])
    views = db.execute("SELECT name FROM sqlite_schema WHERE type = 'view'").fetchall()
    return "".join(f"DROP VIEW {name};" for (name,) in views)


@pytest.mark.parametrize(
    ("data", "status"),
    [
        pytest.param(
            _with_sql(f"UPDATE transactions SET amount = NULL {_ROW}"), 200, id="null-amount"
        ),
        pytest.param(
            _with_sql(f"UPDATE transactions SET amount = 'abc' {_ROW}"), 200, id="text-amount"
        ),
        pytest.param(
            _with_sql(f"UPDATE transactions SET amount = 9e999 {_ROW}"), 422, id="inf-amount"
        ),
        pytest.param(
            _with_sql(f"UPDATE transactions SET date = '2026-03-10' {_ROW}"), 200, id="text-date"
        ),
        pytest.param(
            _with_sql(f"UPDATE transactions SET date = 20260310.5 {_ROW}"), 200, id="real-date"
        ),
        pytest.param(
            _with_sql(f"UPDATE transactions SET date = 20261399 {_ROW}"), 422, id="month-13"
        ),
        pytest.param(_with_sql("UPDATE accounts SET name = NULL"), 200, id="null-name"),
        pytest.param(_with_sql("UPDATE accounts SET name = x'00ff'"), 200, id="blob-name"),
        pytest.param(_zip({"db.sqlite": b"", "metadata.json": b"{}"}), 422, id="empty-db"),
        pytest.param(_bad_utf8_name(), 422, id="bad-utf8-member-name"),
        pytest.param(_with_sql("UPDATE transactions SET date = 99991215"), 422, id="year-9999"),
        pytest.param(_with_sql("UPDATE transactions SET date = 10101"), 422, id="year-1"),
        pytest.param(_zip({**_members(), "metadata.json": b"[" * 200_000}), 422, id="deep-json"),
        pytest.param(
            # Past the 1 MiB string limit; at 400 MB it took 29 s and 4.6 GB before the limit.
            _with_sql(
                _without_views()
                + "ALTER TABLE accounts DROP COLUMN name; ALTER TABLE accounts ADD COLUMN"
                " name TEXT GENERATED ALWAYS AS (hex(zeroblob(2000000))) VIRTUAL"
            ),
            422,
            id="huge-generated-name",
        ),
    ],
)
def test_an_odd_value_is_never_a_500(data: bytes, status: int) -> None:
    """A value Actual would not write is read the way Actual's views read it, or refused."""
    r = _preview(data)
    assert r.status_code == status, r.text


def test_a_programming_slip_is_not_reported_as_a_bad_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the file's own faults become an ExportFileError; a bug stays a loud error."""

    def slip(_db: sqlite3.Connection) -> None:
        msg = "a bug, not the file"
        raise ValueError(msg)

    monkeypatch.setattr(actual, "_foreign_currency", slip)
    with pytest.raises(ValueError, match="a bug") as caught:
        read_actual_export(FIXTURE.read_bytes(), TODAY)
    assert not isinstance(caught.value, ExportFileError)


def test_monthly_spending_covers_the_window() -> None:
    """One total per month of the window, over the groups the import turns into flows.

    Together they are the window's spending: 12 x 1250.00 housing + 5227.58 usual expenses.
    """
    p = read_actual_export(FIXTURE.read_bytes(), TODAY)
    assert [m.month for m in p.monthly_spending] == [date(2026, i, 1) for i in range(1, 13)]
    assert sum(m.spending for m in p.monthly_spending) == Decimal("20227.58")
