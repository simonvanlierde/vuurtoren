"""Reading a Sure export: the parser and `POST /api/import/sure/preview`.

The export is built here, in the shape Sure's `Family::DataExporter` writes (every cell
quoted, positive amounts are outflows, liabilities carry a positive balance). Every name in
it is made up.
"""

import base64
import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from vuurtoren.api import app
from vuurtoren.imports.common import MAX_COMPRESSED, MAX_UNCOMPRESSED, ExportFileError
from vuurtoren.imports.sure import read_sure_export

FIXTURE = Path(__file__).parent / "fixtures" / "sure-lighthouse-keepers.zip"
"""`_members()` zipped, for the browser tests; `tests/fixtures/README.md` says how."""
client = TestClient(app, raise_server_exceptions=False)
TODAY = date(2027, 1, 15)
"""A day after the export's last complete month, December 2026."""

ACCOUNTS = """\
"id","name","type","subtype","balance","currency","created_at"
"a1","Harbour Current","Depository","checking","2150.75","EUR","2025-11-02T09:00:00Z"
"a2","Tidewater Index Fund","Investment","brokerage","25750.5","EUR","2025-11-02T09:00:00Z"
"a3","Gull Card","CreditCard","","450.0","EUR","2025-11-02T09:00:00Z"
"a4","Rowing Boat","Vehicle","","3000","EUR","2025-11-02T09:00:00Z"
"""
CATEGORIES = """\
"name","color","parent_category","lucide_icon"
"Food","#6172F3","","utensils"
"Groceries","#6172F3","Food","shopping-cart"
"Housing","#6172F3","","house"
"Salary","#6172F3","","briefcase"
"""


def _transactions() -> str:
    rows = ['"date","account_name","amount","name","category","tags","notes","currency"']
    for month in range(1, 13):
        day = f"2026-{month:02d}"
        rows += [
            f'"{day}-01","Harbour Current","-3123.45","Pay","Salary","","","EUR"',
            f'"{day}-02","Harbour Current","1250","Rent","Housing","","","EUR"',
            f'"{day}-05","Gull Card","412.34","Shop","Groceries","","","EUR"',
            # A transfer: one row per side, no category, so the two cancel.
            f'"{day}-10","Harbour Current","500","To fund","","","","EUR"',
            f'"{day}-10","Tidewater Index Fund","-500","From current","","","","EUR"',
        ]
    rows += [
        '"2026-03-08","Gull Card","-20.5","Refund","Food","","","EUR"',
        '"2026-06-20","Harbour Current","120","Cash","","","","EUR"',
        # Before the window: 12 complete months end in December 2026.
        '"2025-12-02","Harbour Current","9999","Old","Housing","","","EUR"',
        # After today: ignored.
        '"2027-02-02","Harbour Current","9999","Later","Housing","","","EUR"',
    ]
    return "\n".join(rows) + "\n"


def _members(**override: str | bytes | None) -> dict[str, str | bytes]:
    members: dict[str, str | bytes | None] = {
        "version.txt": "export_version: 2\n",
        "accounts.csv": ACCOUNTS,
        "transactions.csv": _transactions(),
        "trades.csv": '"date","account_name","ticker","quantity","price","amount","currency"\n',
        "categories.csv": CATEGORIES,
        "merchants.csv": '"name","color","website_url"\n',
        "rules.csv": '"name","resource_type","active","effective_date","conditions","actions"'
        ',"group"\n',
        "attachments.json": '{"version":1,"binary_included":false,"attachments":[]}',
        "all.ndjson": "",
    }
    members.update(override)
    return {k: v for k, v in members.items() if v is not None}


def _zip(members: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _preview(data: bytes) -> Any:  # noqa: ANN401 -- httpx is not a direct dependency
    return client.post(
        "/api/import/sure/preview", json={"file_b64": base64.b64encode(data).decode()}
    )


def test_balances_and_kinds() -> None:
    """A liability's positive balance becomes a negative debt; a vehicle has no kind."""
    r = _preview(_zip(_members()))
    assert r.status_code == 200, r.text
    accounts = {a["name"]: (a["balance"], a["kind"]) for a in r.json()["accounts"]}
    assert accounts == {
        "Harbour Current": ("2150.75", "cash"),
        "Tidewater Index Fund": ("25750.50", "equity"),
        "Gull Card": ("-450.00", "debt"),
        "Rowing Boat": ("3000.00", None),
    }


def test_spending_per_parent_category_and_income() -> None:
    """Twelve complete months; children roll up to their parent, refunds net, transfers cancel."""
    p = read_sure_export(_zip(_members()), TODAY)
    assert (p.first_month, p.last_month, p.months) == (date(2026, 1, 1), date(2026, 12, 1), 12)
    spending = {g.group: g.monthly_average for g in p.spending}
    # Food: 12 x 412.34 - 20.50 = 4927.58, over 12 months.
    assert spending == {
        "Food": Decimal("410.63"),
        "Housing": Decimal("1250.00"),
        None: Decimal("10.00"),
    }
    assert p.income_monthly_average == Decimal("3123.45")
    assert p.uncategorized_inflow_monthly_average == Decimal(0)
    assert p.currency is None


def test_uncategorized_net_inflow_is_reported_not_spent() -> None:
    """Net uncategorized money in is neither spending nor income: the user decides."""
    extra = '"2026-04-01","Harbour Current","-360","Gift","","","","EUR"\n'
    p = read_sure_export(_zip(_members(**{"transactions.csv": _transactions() + extra})), TODAY)
    assert None not in {g.group for g in p.spending}
    assert p.uncategorized_inflow_monthly_average == Decimal("20.00")


def test_without_categories_csv_each_category_is_its_own_group() -> None:
    """An older export may lack categories.csv; Groceries then stands alone.

    Food is then only its refund: it brought money in, so it counts as income.
    """
    p = read_sure_export(_zip(_members(**{"categories.csv": None})), TODAY)
    assert {g.group for g in p.spending} == {"Groceries", "Housing", None}
    assert p.income_monthly_average == Decimal("3125.16")


def test_foreign_currencies_are_named() -> None:
    """Amounts are not converted, so a currency other than EUR is reported."""
    accounts = ACCOUNTS.replace('"3000","EUR"', '"3000","USD"')
    p = read_sure_export(_zip(_members(**{"accounts.csv": accounts})), TODAY)
    assert p.currency == "USD"


def test_an_unread_member_is_not_decompressed() -> None:
    """all.ndjson can be far larger than the CSVs; only the members read count."""
    huge = b" " * (MAX_UNCOMPRESSED + 1)
    p = read_sure_export(_zip(_members(**{"all.ndjson": huge})), TODAY)
    assert p.months == 12


def test_the_committed_fixture_is_this_export() -> None:
    """The browser tests read the same export these tests build."""
    with zipfile.ZipFile(FIXTURE) as zf:
        committed = {name: zf.read(name) for name in zf.namelist()}
    built = {k: v.encode() if isinstance(v, str) else v for k, v in _members().items()}
    assert committed == built


def test_the_actual_fixture_is_not_a_sure_export() -> None:
    """Picking the other app's export names the app it was picked for."""
    fixture = Path(__file__).parent / "fixtures" / "actual-lighthouse-keepers.zip"
    r = _preview(fixture.read_bytes())
    assert r.status_code == 422
    assert "Sure" in r.json()["detail"]


@pytest.mark.parametrize(
    ("members", "reason"),
    [
        (_members(**{"transactions.csv": None}), "transactions.csv"),
        (_members(**{"evil.sh": "x"}), "member"),
        (_members(**{"version.txt": None, "../accounts.csv": "x"}), "outside"),
        (_members(**{"accounts.csv": '"id","name"\n"a1","x"\n'}), "column"),
        (_members(**{"accounts.csv": ACCOUNTS.replace("2150.75", "NaN")}), "amount"),
        (_members(**{"accounts.csv": ACCOUNTS.replace("2150.75", "1e400")}), "amount"),
        (_members(**{"accounts.csv": ACCOUNTS.replace('"a2"', '"a1"')}), "twice"),
        (
            _members(**{"accounts.csv": ACCOUNTS.replace('"EUR"', '"€€€"')}),
            "currency",
        ),
        (
            _members(**{"transactions.csv": _transactions().replace("2026-03-08", "2026-02-30")}),
            "date",
        ),
        (_members(**{"transactions.csv": _transactions() + '"2026-04-01","x"\n'}), "column"),
        (_members(**{"transactions.csv": b"\xff\xfe" + b"\x00garbage"}), "UTF-8"),
        (_members(**{"transactions.csv": '"a\n' + "b" * 200_000}), "CSV"),
    ],
)
def test_bad_exports_are_a_422_that_says_why(members: dict[str, str | bytes], reason: str) -> None:
    """Each fault the reader checks for is refused with a reason, never a 500."""
    r = _preview(_zip(members))
    assert r.status_code == 422, r.text
    assert reason in r.json()["detail"]


def test_size_limits() -> None:
    """The compressed and uncompressed limits hold, as for the Actual import."""
    with pytest.raises(ExportFileError, match="20 MiB"):
        read_sure_export(b"\0" * (MAX_COMPRESSED + 1), TODAY)
    bomb = _members(**{"transactions.csv": "x" * (MAX_UNCOMPRESSED + 1)})
    with pytest.raises(ExportFileError, match="100 MiB"):
        read_sure_export(_zip(bomb), TODAY)
    assert _preview(b"not a zip").status_code == 422
