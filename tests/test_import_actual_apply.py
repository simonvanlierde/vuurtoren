"""`POST /api/import/apply`: a mapped Actual import, written in one transaction.

The mapping is the client's: new accounts, new values for existing ones, and expense
flows. Each row passes the checks its CRUD route makes, and one refused row leaves the
database as it was.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from vuurtoren import domain
from vuurtoren.api import app, get_session, imports as imports_api, schemas
from vuurtoren.db import create_all, make_engine
from vuurtoren.tables import ActualMonthRow
from vuurtoren.tax.registry import regime_for, registered_countries

if TYPE_CHECKING:
    from collections.abc import Iterator

APPLY = "/api/import/apply"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """A TestClient on a temp SQLite file."""
    engine = make_engine(tmp_path / "test.db")
    create_all(engine)
    factory = sessionmaker(bind=engine)

    def _session() -> Iterator[object]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _household(client: TestClient) -> int:
    return client.post("/api/households", json={"name": "Lighthouse Keepers"}).json()["id"]


def _account(client: TestClient, hh: int, **kw: Any) -> int:  # noqa: ANN401 -- JSON fields
    body = {"household_id": hh, "name": "Old savings", "tax_treatment": "nl.box3_bank", **kw}
    r = client.post("/api/accounts", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _name(client: TestClient, account_id: int) -> str:
    return next(a["name"] for a in client.get("/api/accounts").json() if a["id"] == account_id)


def _state(client: TestClient) -> tuple[list[Any], list[Any], list[Any]]:
    return (
        client.get("/api/accounts").json(),
        client.get("/api/cash-flows").json(),
        client.get("/api/actual-months").json(),
    )


def test_new_update_and_skip(client: TestClient) -> None:
    """A new account is created, an existing one gets the balance, a skipped one is untouched."""
    hh = _household(client)
    updated = _account(client, hh, manual_value="100.00")
    skipped = _account(client, hh, name="Untouched", manual_value="5.00")
    r = client.post(
        APPLY,
        json={
            "new_accounts": [
                {
                    "household_id": hh,
                    "name": "Tidewater Index Fund",
                    "kind": "equity",
                    "tax_treatment": "nl.box3_investment",
                    "manual_value": "25750.50",
                }
            ],
            "updates": [{"account_id": updated, "manual_value": "10500.00"}],
            "cash_flows": [
                {"household_id": hh, "label": "Housing", "amount_monthly": "1250.00"},
                {"household_id": hh, "label": "Food", "amount_monthly": "412.34"},
            ],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json() == {
        "accounts_created": 1,
        "accounts_updated": 1,
        "cash_flows_created": 2,
        "actual_months_stored": 0,
    }
    accounts, flows, _ = _state(client)
    by_id = {a["id"]: a for a in accounts}
    assert by_id[updated]["manual_value"] == "10500.00"
    assert by_id[skipped]["manual_value"] == "5.00"
    (new,) = [a for a in accounts if a["id"] not in {updated, skipped}]
    assert (new["name"], new["kind"], new["manual_value"]) == (
        "Tidewater Index Fund",
        "equity",
        "25750.50",
    )
    assert [(f["label"], f["kind"], f["amount_monthly"]) for f in flows] == [
        ("Housing", "expense", "1250.00"),
        ("Food", "expense", "412.34"),
    ]


# Each bad row comes after a good one of every type, so a write that is not rolled back shows.
BAD_ROWS = {
    "unknown treatment": ("new_accounts", {"name": "Bad", "tax_treatment": "nl.box3_investmnet"}),
    "negative asset": (
        "new_accounts",
        {"name": "Bad", "tax_treatment": "nl.box3_bank", "manual_value": "-1.00"},
    ),
    "unknown household": (
        "cash_flows",
        {"household_id": 999, "label": "Bad", "amount_monthly": "1.00"},
    ),
    "unknown household for a month": (
        "actual_months",
        {"household_id": 999, "month": "2026-11-01", "spending": "1.00"},
    ),
    # A month is stored by its 1st; any other day would be a second row for the same month.
    "month not on the 1st": ("actual_months", {"month": "2026-11-15", "spending": "1.00"}),
    # One row per month: a second would be stored over the first and counted twice.
    "month twice": ("actual_months", {"month": "2026-10-01", "spending": "5.00"}),
    "month after the current one": ("actual_months", {"month": "2999-01-01", "spending": "1.00"}),
    "month before 1900": ("actual_months", {"month": "1899-12-01", "spending": "1.00"}),
    "spending past the cent": ("actual_months", {"month": "2026-09-01", "spending": "1.001"}),
    "unknown account": ("updates", {"account_id": 999, "manual_value": "1.00"}),
    "debt made positive": ("updates", {"account_id": "debt", "manual_value": "1.00"}),
    # The projection opens on the latest price point, so a new manual_value would be ignored.
    "account with a price point": ("updates", {"account_id": "priced", "manual_value": "9000.00"}),
    "fetched-price account": ("updates", {"account_id": "fetched", "manual_value": "9000.00"}),
    # Two Actual accounts onto one: the second would silently overwrite the first.
    "account updated twice": ("updates", {"account_id": "existing", "manual_value": "300.00"}),
}


@pytest.mark.parametrize("bad", BAD_ROWS.values(), ids=BAD_ROWS.keys())
def test_one_bad_row_writes_nothing(client: TestClient, bad: tuple[str, dict[str, Any]]) -> None:
    """Every way a row is refused rolls back the rows before it."""
    hh = _household(client)
    existing = _account(client, hh, manual_value="100.00")
    debt = _account(
        client, hh, name="Loan", kind="debt", tax_treatment="nl.box3_debt", manual_value="-50.00"
    )
    priced = _account(client, hh, name="Priced", manual_value="100.00")
    point = {"account_id": priced, "date": "2026-11-30", "price_native": "100.00"}
    point |= {"currency": "EUR", "fx_rate_to_eur": "1", "value_eur": "100.00", "source": "manual"}
    assert client.post("/api/price-points", json=point).status_code == 201
    fetched = _account(
        client,
        hh,
        name="Fund",
        kind="equity",
        tax_treatment="nl.box3_investment",
        isin="VWCE.DE",
        price_source="stooq",
        units="10",
    )
    ids = {"debt": debt, "priced": priced, "fetched": fetched, "existing": existing}
    body: dict[str, list[dict[str, Any]]] = {
        "new_accounts": [{"household_id": hh, "name": "Good", "tax_treatment": "nl.box3_bank"}],
        "updates": [{"account_id": existing, "manual_value": "200.00"}],
        "cash_flows": [{"household_id": hh, "label": "Good", "amount_monthly": "10.00"}],
        "actual_months": [{"household_id": hh, "month": "2026-10-01", "spending": "10.00"}],
    }
    section, row = bad
    row = {"household_id": hh, **row} if section != "updates" else dict(row)
    row["account_id"] = ids.get(row.get("account_id"), row.get("account_id"))
    if section != "updates":
        del row["account_id"]
    body[section].append(row)
    before = _state(client)
    r = client.post(APPLY, json=body)
    assert r.status_code in {404, 422}, r.text
    assert r.json()["detail"] != "Not Found", "the route is missing"
    if section == "updates" and row["account_id"] in ids.values():
        assert repr(_name(client, row["account_id"])) in str(r.json()["detail"])
    assert _state(client) == before


def test_actual_months_are_stored_and_a_reimport_replaces_its_months(client: TestClient) -> None:
    """Each import stores its months; a month imported again takes the newer total."""
    hh = _household(client)

    def apply(*months: tuple[str, str]) -> Any:  # noqa: ANN401 -- httpx is not a direct dependency
        rows = [{"household_id": hh, "month": m, "spending": s} for m, s in months]
        return client.post(APPLY, json={"actual_months": rows})

    assert apply(("2026-10-01", "1700.00"), ("2026-11-01", "1650.00")).status_code == 201
    r = apply(("2026-11-01", "1600.00"), ("2026-12-01", "1800.00"))
    assert r.status_code == 201, r.text
    assert r.json()["actual_months_stored"] == 2
    stored = client.get("/api/actual-months").json()
    assert [(m["household_id"], m["month"], m["spending"]) for m in stored] == [
        (hh, "2026-10-01", "1700.00"),
        (hh, "2026-11-01", "1600.00"),
        (hh, "2026-12-01", "1800.00"),
    ]


def test_an_apply_holds_at_most_120_months(client: TestClient) -> None:
    """Ten years: far past one import's twelve, and a bound on what a body can ask."""
    hh = _household(client)
    months = [
        {"household_id": hh, "month": f"{2000 + i // 12}-{i % 12 + 1:02d}-01", "spending": "1.00"}
        for i in range(121)
    ]
    assert client.post(APPLY, json={"actual_months": months}).status_code == 422
    r = client.post(APPLY, json={"actual_months": months[:120]})
    assert r.status_code == 201, r.text


def test_a_stored_month_past_the_clock_still_reads(client: TestClient) -> None:
    """The date bound is on input only: a clock set back must not break the backup path."""
    hh = _household(client)
    with next(app.dependency_overrides[get_session]()) as session:
        session.add(ActualMonthRow(household_id=hh, month=date(2999, 1, 1), spending=Decimal(1)))
        session.commit()
    r = client.get("/api/export")
    assert r.status_code == 200, r.text
    assert r.json()["actual_months"][0]["month"] == "2999-01-01"
    r = client.get("/api/actual-months")
    assert r.status_code == 200, r.text
    assert [m["month"] for m in r.json()] == ["2999-01-01"]


def test_an_apply_never_stores_more_months_than_an_import_restores(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated applies stop at the bound import holds, so every export can be restored."""
    assert imports_api.MAX_STORED_MONTHS == schemas.MAX_STORED_MONTHS
    monkeypatch.setattr(imports_api, "MAX_STORED_MONTHS", 3)
    hh = _household(client)

    def apply(*months: str) -> int:
        rows = [{"household_id": hh, "month": m, "spending": "1.00"} for m in months]
        return client.post(APPLY, json={"actual_months": rows}).status_code

    assert apply("2026-09-01", "2026-10-01") == 201
    assert apply("2026-10-01", "2026-11-01") == 201  # one replaced, one added: three
    assert apply("2026-12-01") == 422
    assert len(client.get("/api/actual-months").json()) == 3


def test_actual_months_travel_with_the_export(client: TestClient) -> None:
    """An export carries the stored months; deleting the household drops them; import restores."""
    hh = _household(client)
    assert "actual_months" not in client.get("/api/export").json()
    month = {"household_id": hh, "month": "2026-12-01", "spending": "1650.00"}
    assert client.post(APPLY, json={"actual_months": [month]}).status_code == 201
    doc = client.get("/api/export").json()
    assert doc["actual_months"] == [month]
    assert client.delete(f"/api/households/{hh}/all").status_code == 204
    assert client.get("/api/actual-months").json() == []
    r = client.post("/api/import", json=doc)
    assert r.status_code == 201, r.text
    assert r.json()["imported"]["actual_months"] == 1
    assert client.get("/api/export").json() == doc


BAD_DOCUMENT_MONTHS = {
    "another household": ({"household_id": "other"}, "outside the document"),
    "a month twice": ({}, "share a month"),
    "after the current month": ({"month": "2999-01-01"}, "after the current month"),
    "before 1900": ({"month": "1899-12-01"}, "before 1900"),
}


@pytest.mark.parametrize("bad", BAD_DOCUMENT_MONTHS.values(), ids=BAD_DOCUMENT_MONTHS.keys())
def test_an_imported_month_is_refused_with_its_reason(
    client: TestClient, bad: tuple[dict[str, Any], str]
) -> None:
    """A month the apply would refuse is refused by import too, before anything is written."""
    hh = _household(client)
    doc = client.get("/api/export").json()
    good = {"household_id": hh, "month": "2026-12-01", "spending": "1.00"}
    row, reason = bad
    row = {**good, **row}
    if row["household_id"] == "other":
        row["household_id"] = hh + 1
    doc["actual_months"] = [good, row]
    assert client.delete(f"/api/households/{hh}/all").status_code == 204
    r = client.post("/api/import", json=doc)
    assert r.status_code == 422
    assert reason in str(r.json()["detail"])
    assert client.get("/api/households").json() == []


def test_the_client_knows_every_owner_taxed_treatment() -> None:
    """The import's picker leaves these out: an Actual account names no owner to give them."""
    source = (Path(__file__).parents[1] / "frontend/src/lib/api.ts").read_text()
    block = re.search(r"OWNER_TAXED_TREATMENTS[^=]*= \[(.*?)\]", source, re.DOTALL)
    assert block, "OWNER_TAXED_TREATMENTS not found in api.ts"
    assert set(re.findall(r'"([^"]+)"', block.group(1))) == domain.OWNER_TAXED_TREATMENTS


def test_a_refused_stored_value_names_the_account_and_field(client: TestClient) -> None:
    """An imported account may hold a quote symbol past 32 characters; say which one."""
    hh = _household(client)
    _account(client, hh, name="Old broker", manual_value="100.00")
    doc = client.get("/api/export").json()
    doc["accounts"][0]["isin"] = "X" * 33
    assert client.delete(f"/api/households/{hh}/all").status_code == 204
    assert client.post("/api/import", json=doc).status_code == 201
    account_id = client.get("/api/accounts").json()[0]["id"]
    r = client.post(APPLY, json={"updates": [{"account_id": account_id, "manual_value": "1"}]})
    assert r.status_code == 422
    assert r.json()["detail"].startswith("account 'Old broker': isin: ")


def test_every_regime_keeps_the_owner_taxed_treatments_out_of_the_sweep() -> None:
    """The owner-taxed list is the sweep exclusions, which the client's filter relies on.

    `rebalances` in scenarioCompare.ts leaves these out as the accounts no rebalance moves.
    """
    excluded = set().union(
        *(regime_for(c).sweep_excluded_treatments() for c in registered_countries())
    )
    assert excluded == domain.OWNER_TAXED_TREATMENTS
