"""Reading a Sure export: the parser and `POST /api/import/sure/preview`.

The export is built here, in the shape Sure's `Family::DataExporter` writes: `all.ndjson`
holds one `{"type": ..., "data": ...}` record per line, with decimals as strings, positive
amounts as outflows, and liabilities at a positive balance. Every name in it is made up.
"""

import base64
import io
import json
import types
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from vuurtoren.api import app
from vuurtoren.imports import common
from vuurtoren.imports.common import MAX_COMPRESSED, MAX_UNCOMPRESSED, ExportFileError
from vuurtoren.imports.sure import _Totals, read_sure_export

FIXTURE = Path(__file__).parent / "fixtures" / "sure-lighthouse-keepers.zip"
"""`_zip(_members())` with fixed timestamps, for the browser tests; see `_write_fixture`."""
client = TestClient(app, raise_server_exceptions=False)
TODAY = date(2027, 1, 15)
"""A day after the export's last complete month, December 2026."""


def _account(id_: str, name: str, type_: str, balance: str | None, **extra: Any) -> dict:  # noqa: ANN401
    return {
        "id": id_,
        "name": name,
        "accountable_type": type_,
        "balance": balance,
        "currency": "EUR",
        "status": "active",
        "exclude_from_reports": False,
        "accountable": {"id": f"x-{id_}"},
    } | extra


ACCOUNTS = [
    _account("a1", "Harbour Current", "Depository", "2150.75"),
    _account("a2", "Tidewater Index Fund", "Investment", "25750.5"),
    _account("a3", "Gull Card", "CreditCard", "450.0"),
    _account("a4", "Rowing Boat", "Vehicle", "3000.0"),
    _account("a5", "Old Rowing Club", "Depository", "0.0", status="disabled"),
    _account("a6", "Gull Savings", "Depository", "10500.0"),
]
CATEGORIES = [
    {"id": "c1", "name": "Food", "parent_id": None},
    {"id": "c2", "name": "Groceries", "parent_id": "c1"},
    {"id": "c3", "name": "Housing", "parent_id": None},
    {"id": "c4", "name": "Salary", "parent_id": None},
    {"id": "c5", "name": "Investment Contributions", "parent_id": None},
]


def _tx(
    day: str,
    account: str,
    amount: str,
    category: str | None,
    kind: str = "standard",
    **extra: Any,  # noqa: ANN401
) -> dict:
    return {
        "id": f"t-{day}-{account}-{amount}",
        "account_id": account,
        "date": day,
        "amount": amount,
        "currency": "EUR",
        "excluded": False,
        "category_id": category,
        "kind": kind,
    } | extra


def _transactions() -> list[dict]:
    rows = []
    for month in range(1, 13):
        d = f"2026-{month:02d}"
        rows += [
            _tx(f"{d}-01", "a1", "-3123.45", "c4"),
            _tx(f"{d}-02", "a1", "1250.0", "c3"),
            _tx(f"{d}-05", "a3", "412.34", "c2"),
            # Saving into the fund: Sure files the outflow leg as an investment
            # contribution, in its own category.
            _tx(f"{d}-10", "a1", "500.0", "c5", "investment_contribution"),
            _tx(f"{d}-10", "a2", "-500.0", None, "funds_movement"),
            _tx(f"{d}-11", "a1", "200.0", None, "funds_movement"),
            _tx(f"{d}-11", "a6", "-200.0", None, "funds_movement"),
            _tx(f"{d}-20", "a1", "412.34", None, "cc_payment"),
            _tx(f"{d}-20", "a3", "-412.34", None, "funds_movement"),
        ]
    return [
        *rows,
        _tx("2026-03-08", "a3", "-20.5", "c1"),
        _tx("2026-06-20", "a1", "120.0", None),
        _tx("2026-04-01", "a1", "-360.0", None),
        _tx("2026-05-02", "a1", "9999.0", "c3", excluded=True),
        _tx("2026-07-02", "a1", "5000.0", "c3", "one_time"),
        _tx("2026-05-03", "a5", "777.0", "c3"),
        # A split: the parent is excluded, its lines carry the amounts.
        _tx(
            "2026-09-10",
            "a1",
            "300.0",
            None,
            excluded=True,
            split_lines=[
                {"amount": "200.0", "category_id": "c2", "kind": "standard", "excluded": False},
                {"amount": "100.0", "category_id": "c3", "kind": "standard", "excluded": False},
            ],
        ),
        # Outside the window: 12 complete months end in December 2026.
        _tx("2025-12-02", "a1", "9999.0", "c3"),
        _tx("2027-02-02", "a1", "9999.0", "c3"),
    ]


def _ndjson(
    accounts: list[dict] | None = None,
    categories: list[dict] | None = None,
    transactions: list[dict] | None = None,
) -> str:
    records = [
        *({"type": "Account", "data": a} for a in accounts or ACCOUNTS),
        {"type": "Balance", "data": {"account_id": "a1", "date": "2026-01-01", "balance": "1"}},
        *({"type": "Category", "data": c} for c in categories or CATEGORIES),
        {"type": "Tag", "data": {"id": "g1", "name": "Holiday"}},
        *({"type": "Transaction", "data": t} for t in transactions or _transactions()),
        {"type": "Transfer", "data": {"id": "f1", "status": "confirmed"}},
    ]
    return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records)


def _members(**override: str | bytes | None) -> dict[str, str | bytes]:
    members: dict[str, str | bytes | None] = {
        "version.txt": "export_version: 2\n",
        "accounts.csv": '"id","name","type","subtype","balance","currency","created_at"\n',
        "transactions.csv": '"date","account_name","amount","name","category","tags","notes"\n',
        "trades.csv": '"date","account_name","ticker","quantity","price","amount","currency"\n',
        "categories.csv": '"name","color","parent_category","lucide_icon"\n',
        "merchants.csv": '"name","color","website_url"\n',
        "rules.csv": '"name","resource_type","active","effective_date","conditions"\n',
        "attachments.json": '{"version":1,"binary_included":false,"attachments":[]}',
        "all.ndjson": _ndjson(),
    }
    members.update(override)
    return {k: v for k, v in members.items() if v is not None}


def _zip(members: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(zipfile.ZipInfo(name, date_time=(2027, 1, 15, 0, 0, 0)), data, 8)
    return buf.getvalue()


def _write_fixture() -> None:
    """Rewrite FIXTURE after changing `_members()`."""
    FIXTURE.write_bytes(_zip(_members()))


def _read(**override: str | bytes | None) -> Any:  # noqa: ANN401
    return read_sure_export(_zip(_members(**override)), TODAY)


def _preview(data: bytes) -> Any:  # noqa: ANN401 -- httpx is not a direct dependency
    return client.post(
        "/api/import/sure/preview", json={"file_b64": base64.b64encode(data).decode()}
    )


def test_balances_kinds_and_status() -> None:
    """A liability's positive balance becomes a negative debt; a disabled account is closed."""
    r = _preview(FIXTURE.read_bytes())
    assert r.status_code == 200, r.text
    accounts = {a["name"]: (a["balance"], a["kind"], a["closed"]) for a in r.json()["accounts"]}
    assert accounts == {
        "Harbour Current": ("2150.75", "cash", False),
        "Tidewater Index Fund": ("25750.50", "equity", False),
        "Gull Card": ("-450.00", "debt", False),
        "Rowing Boat": ("3000.00", None, False),
        "Old Rowing Club": ("0.00", "cash", True),
        "Gull Savings": ("10500.00", "cash", False),
    }


def test_the_committed_fixture_is_this_export() -> None:
    """The browser tests read the same export these tests build."""
    with zipfile.ZipFile(FIXTURE) as zf:
        committed = {name: zf.read(name) for name in zf.namelist()}
    built = {k: v.encode() if isinstance(v, str) else v for k, v in _members().items()}
    assert committed == built


def test_spending_follows_sures_budget_rules() -> None:
    """Transfers, card payments, one-off and excluded rows stay out; saving is not spending.

    Food: 12 x 412.34 - 20.50 refund + 200.00 split line = 5127.58, over 12 months.
    Housing: 12 x 1250.00 + 100.00 split line. The disabled account's row is left out.
    """
    p = _read()
    assert (p.first_month, p.last_month, p.months) == (date(2026, 1, 1), date(2026, 12, 1), 12)
    assert {g.group: g.monthly_average for g in p.spending} == {
        "Food": Decimal("427.30"),
        "Housing": Decimal("1258.33"),
        None: Decimal("10.00"),
    }
    assert p.income_monthly_average == Decimal("3123.45")
    # Uncategorized money in is not netted against uncategorized spending.
    assert p.uncategorized_inflow_monthly_average == Decimal("30.00")
    assert p.currency is None


def test_uncategorized_pay_does_not_hide_uncategorized_spending() -> None:
    """Money in and money out with no category are reported apart, never netted."""
    month = [_tx("2026-01-01", "a1", "-3000.0", None), _tx("2026-01-02", "a1", "800.0", None)]
    p = _read(**{"all.ndjson": _ndjson(transactions=month)})
    assert {g.group: g.monthly_average for g in p.spending} == {None: Decimal("800.00")}
    assert p.uncategorized_inflow_monthly_average == Decimal("3000.00")


def test_an_account_excluded_from_reports_adds_no_spending() -> None:
    """Sure leaves such an account out of its budget, and so does the import."""
    accounts = [a | {"exclude_from_reports": a["id"] == "a3"} for a in ACCOUNTS]
    p = _read(**{"all.ndjson": _ndjson(accounts=accounts)})
    # Food was the card's groceries and refund; only the split line on a1 is left.
    assert {g.group: g.monthly_average for g in p.spending}["Food"] == Decimal("16.67")


def test_a_group_that_nets_to_zero_is_dropped() -> None:
    """A group with no net spending adds no flow and no income."""
    month = [_tx("2026-01-03", "a1", "10.0", "c3"), _tx("2026-01-04", "a1", "-10.0", "c3")]
    p = _read(**{"all.ndjson": _ndjson(transactions=month)})
    assert p.spending == []
    assert p.income_monthly_average == Decimal(0)


@pytest.mark.parametrize(
    ("type_", "balance", "expected"),
    [
        ("CreditCard", "-50.0", ("50.00", "cash")),
        ("Depository", "-20.0", ("-20.00", "debt")),
    ],
)
def test_a_balance_of_the_other_sign_changes_the_kind(
    type_: str, balance: str, expected: tuple[str, str]
) -> None:
    """An overpaid card is money held and an overdrawn account a debt, so Apply can save each."""
    accounts = [_account("a1", "Odd One", type_, balance)]
    r = _preview(_zip(_members(**{"all.ndjson": _ndjson(accounts=accounts)})))
    assert [(a["balance"], a["kind"]) for a in r.json()["accounts"]] == [expected]


def test_the_window_spans_only_rows_that_count() -> None:
    """A 2024 row on a disabled account must not stretch three months of data to twelve."""
    rows = [
        _tx("2024-01-02", "a5", "777.0", "c3"),
        *(_tx(f"2026-{m:02d}-01", "a1", "300.0", "c3") for m in (9, 10, 11)),
    ]
    p = _read(**{"all.ndjson": _ndjson(transactions=rows)})
    assert (p.first_month, p.last_month, p.months) == (date(2026, 9, 1), date(2026, 11, 1), 3)
    assert {g.group: g.monthly_average for g in p.spending} == {"Housing": Decimal("300.00")}


def test_a_loan_payment_is_not_spending() -> None:
    """The plan pays a debt account's mortgage itself, so Sure's loan payments would count twice."""
    rows = [
        _tx("2026-01-01", "a1", "100.0", "c3"),
        _tx("2026-01-02", "a1", "1500.0", "c3", "loan_payment"),
    ]
    p = _read(**{"all.ndjson": _ndjson(transactions=rows)})
    assert {g.group: g.monthly_average for g in p.spending} == {"Housing": Decimal("100.00")}


def test_an_account_keeps_only_the_fields_read() -> None:
    """A padded account record must not stay in memory whole."""
    totals = _Totals()
    totals.add({"type": "Account", "data": ACCOUNTS[0] | {"padding": "x" * 1000}})
    kept = vars(totals.accounts["a1"])
    assert set(kept) == {"name", "type", "balance", "currency", "open", "reported"}


def test_a_currency_on_a_disabled_account_is_not_named() -> None:
    """Only accounts and rows that count can make amounts unconverted."""
    accounts = [a | {"currency": "USD"} if a["id"] == "a5" else a for a in ACCOUNTS]
    rows = [*_transactions(), _tx("2026-05-04", "a5", "5.0", "c3", currency="USD")]
    assert _read(**{"all.ndjson": _ndjson(accounts=accounts, transactions=rows)}).currency is None


def test_a_currency_outside_the_window_is_not_named() -> None:
    """A foreign row from before the months averaged does not touch the averages."""
    rows = [*_transactions(), _tx("2025-03-04", "a1", "5.0", "c3", currency="USD")]
    assert _read(**{"all.ndjson": _ndjson(transactions=rows)}).currency is None


def test_foreign_currencies_are_named() -> None:
    """Amounts are not converted, so a currency other than EUR is reported."""
    accounts = [a | {"currency": "USD"} if a["id"] == "a4" else a for a in ACCOUNTS]
    assert _read(**{"all.ndjson": _ndjson(accounts=accounts)}).currency == "USD"


def test_an_unread_member_is_not_decompressed() -> None:
    """Only all.ndjson is read; the CSVs can be any size within the zip limits."""
    assert _read(**{"transactions.csv": b" " * (MAX_UNCOMPRESSED + 1)}).months == 12


def test_a_slow_read_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """A large file stops at the deadline with a reason, not after a minute of work."""
    clock = iter(range(0, 10**9, 1))
    monkeypatch.setattr(common, "time", types.SimpleNamespace(monotonic=lambda: next(clock)))
    rows = [_tx("2026-01-02", "a1", "1.0", "c3")] * 20
    with pytest.raises(ExportFileError, match="longer than 5 s"):
        _read(**{"all.ndjson": _ndjson(transactions=rows)})


def test_the_actual_fixture_is_not_a_sure_export() -> None:
    """Picking the other app's export names the app it was picked for."""
    fixture = Path(__file__).parent / "fixtures" / "actual-lighthouse-keepers.zip"
    r = _preview(fixture.read_bytes())
    assert r.status_code == 422
    assert "Sure" in r.json()["detail"]


def _with_tx(**fields: Any) -> str:  # noqa: ANN401
    return _ndjson(transactions=[_tx("2026-01-02", "a1", "1.0", "c3") | fields])


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"all.ndjson": None}, "all.ndjson"),
        ({"evil.sh": "x"}, "member"),
        ({"version.txt": None, "../all.ndjson": "x"}, "outside"),
        ({"all.ndjson": _with_tx(amount="1_000")}, "amount"),
        ({"all.ndjson": _with_tx(amount="1e3")}, "amount"),
        ({"all.ndjson": _with_tx(amount="NaN")}, "amount"),
        ({"all.ndjson": _with_tx(amount=12.5)}, "amount"),
        ({"all.ndjson": _with_tx(amount="1" + "0" * 20)}, "amount"),
        ({"all.ndjson": _with_tx(date="20260101")}, "date"),
        ({"all.ndjson": _with_tx(date="2026-W01-1")}, "date"),
        ({"all.ndjson": _with_tx(date="2026-02-30")}, "date"),
        ({"all.ndjson": _with_tx(kind=["standard"])}, "kind"),
        ({"all.ndjson": _ndjson(accounts=[*ACCOUNTS, ACCOUNTS[0]])}, "twice"),
        ({"all.ndjson": _ndjson(accounts=[ACCOUNTS[0] | {"currency": "€€€"}])}, "currency"),
        ({"all.ndjson": _ndjson(accounts=[ACCOUNTS[0] | {"name": 7}])}, "name"),
        ({"all.ndjson": _ndjson() + "{not json\n"}, "JSON"),
        ({"all.ndjson": _ndjson(accounts=[ACCOUNTS[0] | {"name": "x\ud800"}])}, "name"),
        ({"all.ndjson": _ndjson(accounts=[ACCOUNTS[0] | {"id": "\ud800"}])}, "id"),
        ({"all.ndjson": _ndjson(categories=[CATEGORIES[2] | {"name": "\udfff"}])}, "name"),
        ({"all.ndjson": _with_tx(amount=None)}, "amount"),
        ({"all.ndjson": _with_tx(split_lines=[{"amount": None, "kind": "standard"}])}, "amount"),
        ({"all.ndjson": _with_tx(excluded="true")}, "excluded"),
        ({"all.ndjson": _ndjson() + '{"type":["x"],"data":{}}\n'}, "type"),
        ({"all.ndjson": _ndjson(accounts=[ACCOUNTS[0] | {"status": ["active"]}])}, "status"),
        ({"all.ndjson": _ndjson(accounts=[ACCOUNTS[0] | {"status": {}}])}, "status"),
        (
            {"all.ndjson": _ndjson(accounts=[ACCOUNTS[0] | {"exclude_from_reports": "no"}])},
            "exclude_from_reports",
        ),
        ({"all.ndjson": _ndjson() + '{"type":"Transaction","data":[]}\n'}, "record"),
        ({"all.ndjson": _ndjson() + "[" * 100_000 + "\n"}, "JSON"),
        ({"all.ndjson": _ndjson() + "x" * (common.MAX_LINE + 1)}, "1 MiB"),
        ({"all.ndjson": b"\xff\xfe" + b"\x00garbage\n"}, "JSON"),
    ],
)
def test_bad_exports_are_a_422_that_says_why(
    override: dict[str, str | bytes | None], reason: str
) -> None:
    """Each fault the reader checks for is refused with a reason, never a 500."""
    r = _preview(_zip(_members(**override)))
    assert r.status_code == 422, r.text
    assert reason in r.json()["detail"]


def test_an_average_past_the_amount_bound_is_refused() -> None:
    """Each row may be in range while their sum is not."""
    rows = [_tx(f"2026-01-{d:02d}", "a1", "9000000000000.0", "c3") for d in range(1, 29)]
    with pytest.raises(ExportFileError, match="amount"):
        _read(**{"all.ndjson": _ndjson(transactions=rows)})


def test_size_limits() -> None:
    """The compressed and uncompressed limits hold, as for the Actual import."""
    with pytest.raises(ExportFileError, match="20 MiB"):
        read_sure_export(b"\0" * (MAX_COMPRESSED + 1), TODAY)
    line = '{"type":"Tag","data":{"name":"' + "x" * 4000 + '"}}\n'
    lines = (line * (MAX_UNCOMPRESSED // 4000 + 1)).encode()
    with pytest.raises(ExportFileError, match="100 MiB"):
        _read(**{"all.ndjson": lines})
    assert _preview(b"not a zip").status_code == 422


def test_monthly_spending_is_each_month_of_the_window() -> None:
    """Each month's spending over the groups imported as flows; refunds net in their month."""
    p = _read()
    by_month = {m.month: m.spending for m in p.monthly_spending}
    assert list(by_month) == [date(2026, i, 1) for i in range(1, 13)]
    assert by_month[date(2026, 1, 1)] == Decimal("1662.34")
    assert by_month[date(2026, 3, 1)] == Decimal("1641.84")  # the 20.50 refund
    assert by_month[date(2026, 6, 1)] == Decimal("1782.34")  # 120.00 uncategorized
    assert by_month[date(2026, 9, 1)] == Decimal("1962.34")  # the split's two lines
    assert sum(by_month.values()) == Decimal("20347.58")


def test_a_month_with_no_rows_is_zero() -> None:
    """A month inside the window with nothing spent is listed as 0, not left out."""
    rows = [_tx("2026-01-01", "a1", "10.0", "c3"), _tx("2026-03-04", "a1", "30.0", "c3")]
    p = _read(**{"all.ndjson": _ndjson(transactions=rows)})
    assert [(m.month.month, m.spending) for m in p.monthly_spending] == [
        (1, Decimal("10.0")),
        (2, Decimal(0)),
        (3, Decimal("30.0")),
    ]


def test_a_month_past_the_amount_bound_is_refused() -> None:
    """A month the apply could not store is refused at preview, though its average fits."""
    big = [_tx("2026-01-01", "a1", "1.0", "c3"), _tx("2026-02-02", "a1", "9000000000000", "c3")]
    big.append(_tx("2026-02-03", "a1", "9000000000000", "c3"))
    with pytest.raises(ExportFileError, match="month's spending"):
        _read(**{"all.ndjson": _ndjson(transactions=big)})
