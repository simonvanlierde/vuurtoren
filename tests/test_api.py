"""Tests for the FastAPI layer.

Every test drives a temp SQLite file through `TestClient` — no session, no fixture
that reaches into `vuurtoren.api`'s module-level engine. `get_session` is overridden
per test so the real `data/vuurtoren.db` default path is never touched.
"""

from __future__ import annotations

import functools
import json
import operator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from vuurtoren import prices
from vuurtoren.api import _engine, app, get_session
from vuurtoren.api.export import import_document
from vuurtoren.api.schemas import ExportDocument, ImportDocument
from vuurtoren.db import create_all, make_engine
from vuurtoren.demo import demo_document
from vuurtoren.returns_data import START_YEARS
from vuurtoren.seed import EXAMPLE_HOUSEHOLD_PATH, load_household_spec
from vuurtoren.tables import ScenarioRow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

    from httpx2 import Response


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """Provide a TestClient backed by a temp SQLite file, isolated per test."""
    engine = make_engine(tmp_path / "test.db")
    create_all(engine)
    session_factory = sessionmaker(bind=engine)

    def _override_get_session() -> Iterator[object]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _make_household(client: TestClient) -> int:
    resp = client.post("/api/households", json={"name": "Test Household"})
    assert resp.status_code == 201
    return resp.json()["id"]


ECB_XML_USD = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"'
    ' xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">'
    '<Cube><Cube time="2026-07-23"><Cube currency="USD" rate="1.0850"/></Cube></Cube>'
    "</gesmes:Envelope>"
)


# --- CRUD round-trips ---


def test_household_crud_roundtrip(client: TestClient) -> None:
    """A household round-trips through create, list, update and delete."""
    resp = client.post(
        "/api/households",
        json={"name": "Acme", "fiscal_partners": True, "life_expectancy_age": 90},
    )
    assert resp.status_code == 201
    household = resp.json()
    hh_id = household["id"]
    assert household["name"] == "Acme"
    assert household["fiscal_partners"] is True

    resp = client.get("/api/households")
    assert resp.status_code == 200
    assert [h["name"] for h in resp.json()] == ["Acme"]

    resp = client.put(f"/api/households/{hh_id}", json={"name": "Acme Renamed"})
    assert resp.status_code == 200
    assert resp.json()["name"] == "Acme Renamed"

    resp = client.delete(f"/api/households/{hh_id}")
    assert resp.status_code == 204
    assert client.get("/api/households").json() == []


def test_account_decimal_fidelity_roundtrip(client: TestClient) -> None:
    """Money never round-trips through a float (invariant 4 in CONTRIBUTING.md).

    A value with more precision than a float can carry exactly must come back
    byte-identical as a string.
    """
    hh_id = _make_household(client)
    resp = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Brokerage",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "12345.67",
            "cost_basis": "10000.01",
            "return_assumption": 0.06,
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["manual_value"] == "12345.67"
    assert isinstance(body["manual_value"], str)
    assert body["cost_basis"] == "10000.01"

    # Raw response text must never contain an unquoted float for the money fields.
    assert '"manual_value":"12345.67"' in resp.text.replace(" ", "")

    account_id = body["id"]
    (stored,) = client.get("/api/accounts").json()
    assert stored["manual_value"] == "12345.67"

    resp = client.put(
        f"/api/accounts/{account_id}",
        json={
            "household_id": hh_id,
            "name": "Brokerage",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "99999.99",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["manual_value"] == "99999.99"

    resp = client.delete(f"/api/accounts/{account_id}")
    assert resp.status_code == 204


def test_account_currency_round_trips_through_a_whole_object_put(client: TestClient) -> None:
    """PUT the account exactly as the UI does: the object it just read, currency changed.

    The read model carries an `id` the write model has no field for, so this also pins
    that the extra key is ignored rather than rejected.
    """
    hh_id = _make_household(client)
    account = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "US brokerage",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "5000.00",
        },
    ).json()
    assert account["currency"] == "EUR"  # the default, so existing accounts are unaffected

    resp = client.put(f"/api/accounts/{account['id']}", json={**account, "currency": "USD"})
    assert resp.status_code == 200
    assert resp.json()["currency"] == "USD"
    assert resp.json()["manual_value"] == "5000.00"  # the rest of the object survived

    resp = client.put(f"/api/accounts/{account['id']}", json={**account, "currency": "XYZ"})
    assert resp.status_code == 422


def test_price_point_decimal_fidelity_and_uniqueness(client: TestClient) -> None:
    """A price point's decimals survive at full precision; a duplicate account+date is rejected."""
    hh_id = _make_household(client)
    account_id = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "ETF",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "1000.00",
        },
    ).json()["id"]

    payload = {
        "account_id": account_id,
        "date": "2026-01-15",
        "price_native": "123.456789",
        "currency": "USD",
        "fx_rate_to_eur": "0.923456",
        "value_eur": "114.02",
        "source": "manual",
    }
    resp = client.post("/api/price-points", json=payload)
    assert resp.status_code == 201
    body = resp.json()
    # ExactDecimal fields must survive with full precision, not quantised to cents.
    assert body["price_native"] == "123.456789"
    assert body["fx_rate_to_eur"] == "0.923456"
    assert body["value_eur"] == "114.02"

    # A second point for the same account+date violates the UNIQUE constraint.
    resp = client.post("/api/price-points", json=payload)
    assert resp.status_code == 409


def test_cash_flow_crud_roundtrip(client: TestClient) -> None:
    """A cash flow's Money amount round-trips as a string."""
    hh_id = _make_household(client)
    resp = client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "Salary",
            "amount_monthly": "5000.00",
            "kind": "income",
        },
    )
    assert resp.status_code == 201
    assert resp.json()["amount_monthly"] == "5000.00"


# --- discriminated-union validation on write ---


def test_milestone_with_unknown_type_is_rejected_with_422(client: TestClient) -> None:
    """An unknown milestone params type is rejected and never persisted."""
    hh_id = _make_household(client)
    resp = client.post(
        "/api/milestones",
        json={
            "household_id": hh_id,
            "label": "Bad milestone",
            "on_date": "2030-01-01",
            "params": {"type": "not_a_real_milestone_type", "amount": "100"},
        },
    )
    assert resp.status_code == 422

    # And it must not have persisted.
    assert client.get("/api/milestones").json() == []


def test_milestone_valid_params_roundtrip(client: TestClient) -> None:
    """A milestone's discriminated params round-trip by id."""
    hh_id = _make_household(client)
    resp = client.post(
        "/api/milestones",
        json={
            "household_id": hh_id,
            "label": "Windfall",
            "on_date": "2030-06-01",
            "params": {"type": "lump_sum_in", "amount": "5000.50"},
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["params"]["type"] == "lump_sum_in"
    assert body["params"]["amount"] == "5000.50"

    (stored,) = client.get("/api/milestones").json()
    assert stored["id"] == body["id"]
    assert stored["params"]["amount"] == "5000.50"


def test_a_projection_refuses_accounts_tagged_for_the_old_tax_country(
    client: TestClient,
) -> None:
    """The household may switch country first; projecting before the retag is a 400.

    Account saves are checked against the household's current country, so the switch
    has to save while the accounts still carry `nl.*` keys. Projected like that, Austria
    taxed them as nothing.
    """
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/cash-flows",
        json={"household_id": hh_id, "label": "Living", "amount_monthly": "1500.00"},
    )
    resp = client.put(f"/api/households/{hh_id}", json={"name": "x", "tax_country": "AT"})
    assert resp.status_code == 200

    req = {"start": "2026-01-01"}
    for path, extra in (
        ("/api/project", {}),
        ("/api/sensitivity", {}),
        ("/api/sweep", {"knob": "monthly_spending", "points": 2, "n_runs": 2}),
    ):
        resp = client.post(path, json={**req, **extra})
        assert resp.status_code == 400, path
        detail = resp.json()["detail"]
        assert "Cash buffer (nl.box3_bank)" in detail
        assert "World equity (nl.box3_investment)" in detail

    retag = {"Cash buffer": "at.bank", "World equity": "at.investment"}
    for account in client.get("/api/accounts").json():
        put = client.put(
            f"/api/accounts/{account['id']}",
            json={**account, "tax_treatment": retag[account["name"]]},
        )
        assert put.status_code == 200
    assert client.post("/api/project", json=req).status_code == 200


def test_a_household_the_engine_cannot_run_is_refused_at_save(client: TestClient) -> None:
    """Saved, an unknown tax country broke every read and projection with a 500."""
    body = {"tax_country": "ZZ"}
    resp = client.post("/api/households", json={"name": "x", **body})
    assert resp.status_code == 422
    hh_id = _make_household(client)
    assert client.put(f"/api/households/{hh_id}", json={"name": "x", **body}).status_code == 422
    assert client.get("/api/households").status_code == 200


def test_a_scenario_with_an_unknown_tax_field_is_refused_at_save(client: TestClient) -> None:
    """A typo'd tax figure saved cleanly, then every projection of the scenario was a 500."""
    hh_id = _make_household(client)
    resp = client.post(
        "/api/scenarios",
        json={
            "household_id": hh_id,
            "name": "bad",
            "overrides": {"tax": {"NL": {"2026": {"box3_rat": "0.40"}}}},
        },
    )
    assert resp.status_code == 422
    assert "box3_rat" in str(resp.json()["detail"])
    out_of_range = {"tax": {"NL": {"2026": {"box3_rate": "5"}}}}
    resp = client.post(
        "/api/scenarios", json={"household_id": hh_id, "name": "bad", "overrides": out_of_range}
    )
    assert resp.status_code == 422


def test_live_tax_overrides_with_an_unknown_field_are_a_400(client: TestClient) -> None:
    """The same check on a projection's own overrides, which are never saved."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/project",
        json={"start": "2026-01-01", "overrides": {"tax": {"NL": {"2026": {"bogus": "1"}}}}},
    )
    assert resp.status_code == 400
    assert "bogus" in resp.json()["detail"]


def test_an_out_of_range_assumption_is_a_422_with_the_field_named(client: TestClient) -> None:
    """A finite but absurd rate overflowed the engine into a bare 500."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/project", json={"start": "2026-01-01", "assumptions": {"inflation": 1e308}}
    )
    assert resp.status_code == 422
    assert "inflation" in str(resp.json()["detail"])


def test_a_scenario_with_an_out_of_range_assumption_is_refused_at_save(
    client: TestClient,
) -> None:
    """The same range applies to a scenario's own assumption overrides."""
    hh_id = _make_household(client)
    resp = client.post(
        "/api/scenarios",
        json={"household_id": hh_id, "name": "Wild", "overrides": {"assumptions": {"swr": 0}}},
    )
    assert resp.status_code == 422
    assert "swr" in str(resp.json()["detail"])
    assert client.get("/api/scenarios").json() == []


def test_scenario_with_malformed_overrides_shape_is_rejected_with_422(client: TestClient) -> None:
    """A scenario override that doesn't nest per-year is rejected and never persisted."""
    hh_id = _make_household(client)
    resp = client.post(
        "/api/scenarios",
        json={
            "household_id": hh_id,
            "name": "Bad scenario",
            "overrides": {"tax": "this-should-be-a-nested-object-not-a-string"},
        },
    )
    assert resp.status_code == 422
    assert client.get("/api/scenarios").json() == []


@pytest.mark.parametrize("key", ["milestones", "acounts"])
def test_scenario_with_an_unknown_overrides_key_is_rejected_with_422(
    client: TestClient, key: str
) -> None:
    """A stray overrides key fails loudly instead of being stored and ignored.

    `milestones` included: per-milestone patching was never built, so the key is unknown.
    """
    hh_id = _make_household(client)
    resp = client.post(
        "/api/scenarios",
        json={"household_id": hh_id, "name": "Typo", "overrides": {key: {"1": {"x": 1}}}},
    )
    assert resp.status_code == 422
    assert client.get("/api/scenarios").json() == []


@pytest.mark.parametrize("key", ["bogus", "aow_growth_months_per_decade"])
def test_scenario_with_an_unknown_assumption_is_rejected_with_422(
    client: TestClient, key: str
) -> None:
    """A misspelt or retired assumption is refused at save, as a tax override is.

    Stored, it broke every later projection of the scenario with a 400. Import still
    renames the retired field, so only a new save of the old name is refused.
    """
    hh_id = _make_household(client)
    resp = client.post(
        "/api/scenarios",
        json={"household_id": hh_id, "name": "Typo", "overrides": {"assumptions": {key: 1}}},
    )
    assert resp.status_code == 422
    assert key in str(resp.json()["detail"])
    assert client.get("/api/scenarios").json() == []


def test_scenario_valid_overrides_roundtrip(client: TestClient) -> None:
    """A scenario's nested override values round-trip."""
    hh_id = _make_household(client)
    resp = client.post(
        "/api/scenarios",
        json={
            "household_id": hh_id,
            "name": "Box 3 at 40%",
            "overrides": {"tax": {"NL": {"2026": {"box3_rate": "0.40"}}}},
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["overrides"]["tax"]["NL"]["2026"]["box3_rate"] == "0.40"


# --- /api/project ---


def _seed_projectable_household(client: TestClient) -> int:
    hh_id = _make_household(client)
    client.post(
        "/api/people",
        json={"household_id": hh_id, "name": "Alex", "birth_date": "1990-01-01"},
    )
    client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Cash buffer",
            "kind": "cash",
            "tax_treatment": "nl.box3_bank",
            "manual_value": "10000.00",
        },
    )
    client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "World equity",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "5000.00",
            "return_assumption": 0.05,
        },
    )
    return hh_id


def test_tax_explanation_uses_the_projected_year_and_overrides(client: TestClient) -> None:
    """The explanation is the displayed plan, including indexed and edited figures."""
    _seed_projectable_household(client)
    request = {
        "start": "2026-07-01",
        "overrides": {"tax": {"NL": {"2027": {"box3_rate": "0.40"}}}},
    }
    projection = client.post("/api/project", json=request).json()
    result = client.post("/api/tax-explanation", json={**request, "year": 2027})
    assert result.status_code == 200, result.text
    report = result.json()
    assert report["first_month"] == "2027-01-01"
    for key, values in projection["tax_paid"].items():
        assert Decimal(report["totals"][key]) == Decimal(str(values[0][1]))
    box3 = next(c for c in report["calculations"] if c["label"] == "Box 3")
    tax = next(s for s in box3["steps"] if s["rule"] == "Box 3-belasting")
    rate = tax["parameters"]["box3_rate"]
    assert rate["value"] == "0.40"
    assert rate["status"] == "user"
    assert rate["source"].startswith("https://")
    assert rate["source"] in rate["sources"]
    assert rate["verified_on"]
    partial = client.post("/api/tax-explanation", json={**request, "year": 2026}).json()
    assert partial["first_month"] == "2026-07-01"
    outside = client.post("/api/tax-explanation", json={**request, "year": 2025})
    assert outside.status_code == 400
    assert "December" in outside.json()["detail"]


def test_tax_explanation_keeps_bracket_terms_with_reversed_override(client: TestClient) -> None:
    """A validated threshold override changes each reported rule by its own formula."""
    hh_id = _make_household(client)
    person = client.post(
        "/api/people",
        json={"household_id": hh_id, "name": "Alex", "birth_date": "1960-01-01"},
    ).json()
    pension = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "owner_person_id": person["id"],
            "name": "Pension",
            "kind": "pension",
            "tax_treatment": "nl.box1_pension",
            "manual_value": "2000000",
            "liquid_from": "2026-01-01",
        },
    )
    assert pension.status_code == 201, pension.text
    cash = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Cash",
            "kind": "cash",
            "tax_treatment": "nl.box3_bank",
            "manual_value": "10000",
        },
    )
    assert cash.status_code == 201, cash.text
    expense = client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "Expenses",
            "kind": "expense",
            "amount_monthly": "10000",
        },
    )
    assert expense.status_code == 201, expense.text
    response = client.post(
        "/api/tax-explanation",
        json={
            "start": "2026-01-01",
            "year": 2026,
            "overrides": {"tax": {"NL": {"2026": {"box1_bracket_1_to": "100000"}}}},
        },
    )
    assert response.status_code == 200, response.text
    calculation = next(
        c
        for c in response.json()["calculations"]
        if c["label"] == "Box 1 — inclusief lijfrente-uitkering"
    )
    income = Decimal(
        next(
            s["value"]
            for s in calculation["steps"]
            if s["rule"] == "Belastbaar Box 1-inkomen (bruto terugberekend)"
        )
    )
    first = next(s for s in calculation["steps"] if s["rule"].startswith("Schijf 1"))
    assert income >= Decimal(100000)
    assert Decimal(first["value"]) == Decimal("35750.00")
    override = first["parameters"]["box1_bracket_1_to"]
    assert override["status"] == "user"
    assert Decimal(override["value"]) == Decimal(100000)


def test_tax_explanation_rejects_another_residence_country(client: TestClient) -> None:
    """An Austrian household never gets a Dutch tax explanation."""
    hh_id = _seed_projectable_household(client)
    client.put(f"/api/households/{hh_id}", json={"name": "Test", "tax_country": "AT"})
    response = client.post("/api/tax-explanation", json={"start": "2026-01-01", "year": 2026})
    assert response.status_code == 400
    assert "Dutch residence" in response.json()["detail"]


def test_project_returns_a_projection(client: TestClient) -> None:
    """A deterministic /api/project run returns months, net worth and a fire number."""
    _seed_projectable_household(client)
    resp = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 1})
    assert resp.status_code == 200
    data = resp.json()
    assert data["months"][0] == "2026-01-01"
    # net_worth is (n_runs, n_months); run 0's opening balance is the seeded total.
    assert data["net_worth"][0][0] == pytest.approx(15000.0)
    assert "fire" in data
    assert "fire_number" in data["fire"]


def test_project_opens_on_the_latest_price_point(client: TestClient) -> None:
    """A stored price point, not manual_value, sets the account's opening balance.

    The latest one wins, as on the Accounts view; an account without one keeps its
    manual_value.
    """
    _seed_projectable_household(client)
    equity_id = next(a["id"] for a in client.get("/api/accounts").json() if a["kind"] == "equity")
    for on_date, value in (("2025-12-01", "6000.00"), ("2025-12-31", "7500.00")):
        resp = client.post(
            "/api/price-points",
            json={
                "account_id": equity_id,
                "date": on_date,
                "price_native": "1",
                "currency": "EUR",
                "fx_rate_to_eur": "1",
                "value_eur": value,
                "source": "manual",
            },
        )
        assert resp.status_code == 201
    data = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 1}).json()
    assert data["net_worth"][0][0] == pytest.approx(10000.0 + 7500.0)


def test_project_reports_the_inflation_factor_series(client: TestClient) -> None:
    """The real-terms deflator rides along with every projection, one value per month."""
    _seed_projectable_household(client)
    data = client.post("/api/project", json={"start": "2026-01-01"}).json()
    assert len(data["inflation_factor"]) == len(data["months"])
    assert data["inflation_factor"][0] == 1.0


def test_bequest_floor_lowers_success_probability(client: TestClient) -> None:
    """min_end_net_worth narrows success to runs that also finish above the floor."""
    _seed_projectable_household(client)
    req = {"start": "2026-01-01", "n_runs": 64, "seed": 42}
    base = client.post("/api/project", json=req).json()
    floored = client.post("/api/project", json={**req, "min_end_net_worth": 1e12}).json()
    # Nobody ends a seeded starter household holding a trillion euros.
    assert floored["success_probability"] == 0.0
    assert floored["success_probability"] <= base["success_probability"]


def test_monte_carlo_reports_how_often_the_guardrail_cut_spending(client: TestClient) -> None:
    """The share of runs that cut and their median months cut; a bad cut is a 422."""
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Volatile equity",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "200000.00",
            "volatility_assumption": 0.2,
        },
    )
    client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "Living",
            "amount_monthly": "1500",
            "kind": "expense",
        },
    )
    req = {"start": "2026-01-01", "n_runs": 64, "seed": 42}
    fixed = client.post("/api/project", json=req).json()
    assert fixed["spending_cuts"] == {"share_of_runs": 0.0, "median_months": None}

    # No band: a run cuts in any month its withdrawal rate rises above its first.
    rule = {"spending_rule": "guardrail", "guardrail_band": 0.0, "guardrail_cut": 0.1}
    cut = client.post("/api/project", json={**req, "assumptions": rule}).json()["spending_cuts"]
    assert 0.5 < cut["share_of_runs"] <= 1.0
    assert cut["median_months"] > 0

    for bad in ({**rule, "guardrail_cut": 2}, {**rule, "guardrail_band": 1.5}):
        assert client.post("/api/project", json={**req, "assumptions": bad}).status_code == 422


def test_solve_success_goal_honours_the_bequest_floor(client: TestClient) -> None:
    """The success goal counts the floor the way /api/project does."""
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "Living",
            "amount_monthly": "1500",
            "kind": "expense",
        },
    )
    goal = {"type": "success_at_least", "probability": 0.5, "n_runs": 20}
    req = {"start": "2026-01-01", "knob": "monthly_spending"}
    plain = client.post("/api/solve", json={**req, "goal": goal}).json()
    floored = client.post(
        "/api/solve", json={**req, "goal": {**goal, "min_end_net_worth": 1e12}}
    ).json()
    assert plain["converged"]
    # No spending level leaves a trillion euros, so no level meets the goal.
    assert not floored["converged"]


def test_project_accepts_a_scenario_id(client: TestClient) -> None:
    """/api/project accepts a scenario_id alongside the household."""
    hh_id = _seed_projectable_household(client)
    scenario_id = client.post(
        "/api/scenarios", json={"household_id": hh_id, "name": "Baseline"}
    ).json()["id"]

    resp = client.post(
        "/api/project",
        json={"start": "2026-01-01", "n_runs": 1, "scenario_id": scenario_id},
    )
    assert resp.status_code == 200


def test_project_without_a_cash_account_is_a_400(client: TestClient) -> None:
    """/api/project rejects a household with no cash account."""
    hh_id = _make_household(client)
    client.post(
        "/api/people",
        json={"household_id": hh_id, "name": "Alex", "birth_date": "1990-01-01"},
    )
    resp = client.post("/api/project", json={"start": "2026-01-01"})
    assert resp.status_code == 400


def test_project_without_people_is_a_400_that_says_so(client: TestClient) -> None:
    """A household with no people has no horizon; say so, not Python's max() message."""
    hh_id = _make_household(client)
    client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Cash",
            "kind": "cash",
            "tax_treatment": "nl.box3_bank",
            "manual_value": "10000.00",
        },
    )
    resp = client.post("/api/project", json={"start": "2026-01-01"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "add a person to the household before projecting"


def test_project_with_unknown_scenario_is_a_404(client: TestClient) -> None:
    """/api/project 404s for a scenario_id that doesn't exist."""
    _seed_projectable_household(client)
    resp = client.post("/api/project", json={"start": "2026-01-01", "scenario_id": 999})
    assert resp.status_code == 404


def test_project_historical_mode_round_trips(client: TestClient) -> None:
    """Historical mode returns the Monte Carlo band shape.

    It also echoes the seed and the mode that produced it.
    """
    _seed_projectable_household(client)
    resp = client.post(
        "/api/project",
        json={"start": "2026-01-01", "n_runs": 200, "seed": 42, "mode": "historical"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "historical"
    assert data["seed"] == 42
    assert set(data["bands"]) == {"p10", "p50", "p90"}
    assert "success_probability" in data


def test_project_historical_mode_at_one_run_is_a_400(client: TestClient) -> None:
    """The deterministic path has no business bootstrapping.

    Reject rather than silently ignore the mode.
    """
    _seed_projectable_household(client)
    resp = client.post(
        "/api/project", json={"start": "2026-01-01", "n_runs": 1, "mode": "historical"}
    )
    assert resp.status_code == 400


def test_project_sequential_mode_runs_one_path_per_start_year(client: TestClient) -> None:
    """Sequential mode: n_runs comes from the dataset, and every run is labelled."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/project",
        json={"start": "2026-01-01", "n_runs": 200, "mode": "sequential"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "sequential"
    # The request asked for 200; the data says 55. The data wins, and says so.
    assert data["n_runs"] == len(START_YEARS)
    assert data["start_years"] == list(START_YEARS)
    assert len(data["fire"]["fi_dates"]) == len(START_YEARS)
    assert data["seed"] is None  # no rng to seed
    assert set(data["bands"]) == {"p10", "p50", "p90"}


def test_project_sequential_mode_reproduces_without_a_seed(client: TestClient) -> None:
    """Deterministic by construction: two identical requests give identical bands."""
    _seed_projectable_household(client)
    body = {"start": "2026-01-01", "mode": "sequential"}
    a = client.post("/api/project", json=body).json()
    b = client.post("/api/project", json=body).json()
    assert a["bands"] == b["bands"]


def test_project_gaussian_mode_carries_no_start_years(client: TestClient) -> None:
    """start_years is sequential-only — a bootstrapped run has no calendar name."""
    _seed_projectable_household(client)
    data = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 32, "seed": 3}).json()
    assert data["start_years"] is None


def test_project_monte_carlo_exposes_per_run_fi_dates(client: TestClient) -> None:
    """The Monte Carlo branch emits per-run FI dates — the FIRE-date histogram's data."""
    _seed_projectable_household(client)
    data = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 32, "seed": 7}).json()
    assert len(data["fire"]["fi_dates"]) == 32


# --- /api/solve ---


def test_solve_rejects_a_goal_missing_its_fields(client: TestClient) -> None:
    """A fire_by goal without a year is a 400, not a bisection over None."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/solve",
        json={"start": "2026-01-01", "knob": "monthly_spending", "goal": {"type": "fire_by"}},
    )
    assert resp.status_code == 400


def test_solve_die_with_zero_finds_a_spending(client: TestClient) -> None:
    """net_worth_at with at_least=0 solves the spending that depletes the pot by the year."""
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "Living",
            "amount_monthly": "500.00",
            "kind": "expense",
        },
    )
    resp = client.post(
        "/api/solve",
        json={
            "start": "2026-01-01",
            "knob": "monthly_spending",
            "goal": {"type": "net_worth_at", "year": 2050, "at_least": 0},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["converged"]
    assert data["solved_monthly"] > 0


def test_solve_without_flows_of_the_knob_does_not_converge(client: TestClient) -> None:
    """A household with no contribution flows can't solve for contributions — declines."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/solve",
        json={
            "start": "2026-01-01",
            "knob": "monthly_contributions",
            "goal": {"type": "fire_by", "year": 2050},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["converged"] is False


def test_sweep_returns_a_curve_of_points(client: TestClient) -> None:
    """/api/sweep returns one point per swept spending level with a success value."""
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "Living",
            "amount_monthly": "500.00",
            "kind": "expense",
        },
    )
    resp = client.post(
        "/api/sweep",
        json={"start": "2026-01-01", "knob": "monthly_spending", "points": 5, "n_runs": 32},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["points"]) == 5
    assert all("success" in p and "monthly" in p for p in data["points"])


@pytest.mark.parametrize("points", [0, 1, -3, 61])
def test_sweep_refuses_an_out_of_range_point_count(client: TestClient, points: int) -> None:
    """A degenerate or oversized curve is a 422, not an empty 200 or a silent clamp."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/sweep",
        json={"start": "2026-01-01", "knob": "monthly_spending", "points": points},
    )
    assert resp.status_code == 422


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/sweep", {"knob": "monthly_spending"}),
        ("/api/retirement", {"person_ids": [1], "probability": 0.9}),
        (
            "/api/solve",
            {"knob": "monthly_spending", "goal": {"type": "success_at_least", "probability": 0.9}},
        ),
    ],
)
def test_monte_carlo_run_count_over_the_limit_is_a_422(
    client: TestClient, path: str, body: dict[str, object]
) -> None:
    """The solver endpoints refuse more than 2000 runs instead of clamping silently."""
    _seed_projectable_household(client)
    target = body.get("goal", body)
    assert isinstance(target, dict)
    target["n_runs"] = 2001
    resp = client.post(path, json={"start": "2026-01-01", **body})
    assert resp.status_code == 422


def test_project_reports_net_swr(client: TestClient) -> None:
    """The deterministic projection carries a net SWR at or below the gross assumption."""
    _seed_projectable_household(client)
    data = client.post("/api/project", json={"start": "2026-01-01"}).json()
    assert "net_swr" in data["fire"]
    assert data["fire"]["net_swr"] <= 0.04
    assert "investment_income" in data


# --- /api/export ---


def test_export_shape(client: TestClient) -> None:
    """Export returns every entity keyed by table name, with money fields as strings."""
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/milestones",
        json={
            "household_id": hh_id,
            "label": "Windfall",
            "on_date": "2030-01-01",
            "params": {"type": "lump_sum_in", "amount": "1000"},
        },
    )
    client.post("/api/scenarios", json={"household_id": hh_id, "name": "Baseline"})

    resp = client.get("/api/export")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {
        "version",
        "household",
        "people",
        "accounts",
        "price_points",
        "cash_flows",
        "milestones",
        "scenarios",
    }
    assert data["household"]["id"] == hh_id
    assert len(data["people"]) == 1
    assert len(data["accounts"]) == 2
    assert data["accounts"][0]["manual_value"] == "10000.00"
    assert len(data["milestones"]) == 1
    assert len(data["scenarios"]) == 1


_FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("household", ["demo", "rich_v2"])
def test_export_document_bytes(client: TestClient, household: str) -> None:
    """An export is byte for byte what the untyped route wrote, and reads back losslessly.

    Users keep export files, so the response model must not change their bytes. The
    fixtures are that route's output for the same seeding; the demo's dates are pinned by
    its `today`, the rest are literals. "Tracker"'s 0.00001 checks the float spelling:
    pydantic writes `0.00001` where `json.dumps` writes `1e-05`.
    """
    if household == "demo":
        assert client.post("/api/import", json=demo_document(date(2026, 1, 1))).status_code == 201
    else:
        hh_id = _seed_rich_household(client)
        tax = {"NL": {"2027": {"box3_allowance_per_person": "60000"}}}
        scenario = {"household_id": hh_id, "name": "Allowance", "overrides": {"tax": tax}}
        assert client.post("/api/scenarios", json=scenario).status_code == 201
        tracker = {
            "household_id": hh_id,
            "name": "Tracker",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "expense_ratio": 0.00001,
        }
        assert client.post("/api/accounts", json=tracker).status_code == 201

    raw = client.get("/api/export").content
    # The fixture ends in a newline, which the end-of-file hook would add anyway.
    assert raw + b"\n" == (_FIXTURES / f"export_{household}.json").read_bytes()
    assert ExportDocument.model_validate_json(raw).model_dump_json().encode() == raw


def test_export_with_no_household_is_a_404(client: TestClient) -> None:
    """/api/export 404s when no household has been seeded."""
    resp = client.get("/api/export")
    assert resp.status_code == 404


# --- /api/import ---


def _seed_rich_household(client: TestClient) -> int:
    """A household exercising every foreign key an import must keep valid.

    Includes a milestone whose params carry a person id, a milestone whose params carry
    a cash-flow id, a scenario whose overrides are keyed by a cash-flow id, and a stored
    price point — the references a naive re-insert would break.
    """
    hh_id = _seed_projectable_household(client)  # one person, two accounts
    person_id = client.get("/api/people").json()[0]["id"]
    accounts = client.get("/api/accounts").json()
    cf_id = client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "Salary",
            "amount_monthly": "3000",
            "kind": "income",
            "owner_person_id": person_id,
        },
    ).json()["id"]
    client.post(
        "/api/milestones",
        json={
            "household_id": hh_id,
            "label": "Retire",
            "age_person_id": person_id,
            "age_years": 67,
            "params": {"type": "retire", "person_id": person_id},
        },
    )
    client.post(
        "/api/milestones",
        json={
            "household_id": hh_id,
            "label": "Raise",
            "on_date": "2030-01-01",
            "params": {
                "type": "income_change",
                "cash_flow_id": cf_id,
                "new_amount_monthly": "3500",
            },
        },
    )
    client.post(
        "/api/scenarios",
        json={
            "household_id": hh_id,
            "name": "What if",
            "overrides": {"cash_flows": {str(cf_id): {"amount_monthly": "4000"}}},
        },
    )
    client.post(
        "/api/price-points/manual",
        json={"account_id": accounts[1]["id"], "date": "2026-06-01", "value": "5100"},
    )
    return hh_id


def _client_on(engine: Engine) -> TestClient:
    """Point the app at `engine` and return a TestClient — caller clears overrides."""
    factory = sessionmaker(bind=engine)

    def _override() -> Iterator[object]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override
    return TestClient(app)


def test_export_carries_a_version(client: TestClient) -> None:
    """The export document is versioned so it is a stable interchange, not a blob."""
    _seed_projectable_household(client)
    data = client.get("/api/export").json()
    assert data["version"] == 1


def test_import_round_trips_a_full_export(tmp_path: Path) -> None:
    """Export a rich household into a fresh database and get the same document back.

    Ids are preserved, so every foreign key — including those inside milestone params
    and scenario overrides — survives the trip untouched.
    """
    src = make_engine(tmp_path / "src.db")
    create_all(src)
    dst = make_engine(tmp_path / "dst.db")
    create_all(dst)

    try:
        source = _client_on(src)
        hh_id = _seed_rich_household(source)
        doc = source.get("/api/export").json()

        target = _client_on(dst)
        resp = target.post("/api/import", json=doc)
        assert resp.status_code == 201
        assert resp.json()["household_id"] == hh_id
        assert resp.json()["imported"]["milestones"] == 2

        assert target.get("/api/export").json() == doc
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("origin", ["db", "v1_export", "new_scenario"])
def test_saved_tax_allowance_keeps_its_original_price_year(tmp_path: Path, origin: str) -> None:
    """Stored scenarios and exports keep the price year of an edited amount."""
    engine = make_engine(tmp_path / "household.db")
    create_all(engine)
    try:
        client = _client_on(engine)
        hh_id = _seed_projectable_household(client)
        overrides = {
            "tax": {"NL": {"2027": {"box3_allowance_per_person": "60000", "box3_rate": "0.40"}}}
        }
        scenario_body = {"household_id": hh_id, "name": "Allowance", "overrides": overrides}
        if origin == "db":
            with sessionmaker(bind=engine)() as session:
                session.add(ScenarioRow(id=1, **scenario_body))
                session.commit()
        elif origin == "v1_export":
            legacy = client.get("/api/export").json()
            legacy["version"] = 1
            legacy["scenarios"] = [{"id": 1, **scenario_body}]
            assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
            assert client.post("/api/import", json=legacy).status_code == 201
        else:
            created = client.post("/api/scenarios", json=scenario_body)
            assert created.status_code == 201, created.text

        source_year = 2027 if origin == "new_scenario" else 2026
        expected = Decimal(60000) if source_year == 2027 else Decimal(61200)
        listed = client.get("/api/scenarios").json()[0]["overrides"]["tax"]["NL"]["2027"]
        assert listed["box3_allowance_per_person"]["source_year"] == source_year
        panel = client.get("/api/tax-config", params={"year": 2027, "scenario_id": 1}).json()
        assert panel["fields"]["box3_allowance_per_person"]["source_year"] == source_year
        doc = client.get("/api/export").json()
        stored = doc["scenarios"][0]["overrides"]["tax"]["NL"]["2027"]
        assert stored["box3_allowance_per_person"] == {"value": "60000", "source_year": source_year}
        assert stored["box3_rate"] == "0.40"
        assert doc["version"] == 2
        assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
        assert client.post("/api/import", json=doc).status_code == 201
        assert client.get("/api/export").json() == doc

        report = client.post(
            "/api/tax-explanation",
            json={"start": "2027-01-01", "year": 2027, "scenario_id": 1},
        )
        assert report.status_code == 200, report.text
        parameter = next(
            step["parameters"]["box3_allowance_per_person"]
            for item in report.json()["calculations"]
            for step in item["steps"]
            if "box3_allowance_per_person" in step["parameters"]
        )
        assert parameter["source_year"] == source_year
        assert Decimal(parameter["value"]) == expected
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("version", "country", "field", "price_year"),
    [
        (1, "NL", "box3_allowance_per_person", 2026),
        (2, "NL", "box3_allowance_per_person", 2028),
        (2, "NL", "box3_allowance_per_person", 2025),
        (2, "NL", "box3_rate", 2026),
        (2, "XX", "box3_allowance_per_person", 2026),
    ],
)
def test_import_rejects_bad_tax_price_years(
    client: TestClient, version: int, country: str, field: str, price_year: int
) -> None:
    """An invalid price year is refused before writing any household rows."""
    hh_id = _seed_rich_household(client)
    doc = client.get("/api/export").json()
    doc["version"] = version
    doc["scenarios"][0]["overrides"]["tax"] = {
        country: {"2027": {field: {"value": "60000", "source_year": price_year}}}
    }
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
    assert client.post("/api/import", json=doc).status_code == 422
    assert client.get("/api/households").json() == []


def test_export_roundtrip_preserves_legacy_tax_override_fields(client: TestClient) -> None:
    """Adding a price year leaves legacy scalar entries intact through backup and restore."""
    hh_id = _seed_rich_household(client)
    legacy = client.get("/api/export").json()
    # A rate and a year carry no price year, so they stay bare scalars.
    scalar_fields = {"box3_rate": "0.4", "regime_switch_year": "2030"}
    legacy["scenarios"][0]["overrides"]["tax"] = {
        "NL": {
            "2027": {
                "box3_allowance_per_person": "60000",
                "ewf_threshold": "90000",
                **scalar_fields,
            }
        }
    }
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
    assert client.post("/api/import", json=legacy).status_code == 201

    upgraded = client.get("/api/export").json()
    assert upgraded["version"] == 2
    assert upgraded["scenarios"][0]["overrides"]["tax"]["NL"]["2027"] == {
        "box3_allowance_per_person": {"value": "60000", "source_year": 2026},
        "ewf_threshold": {"value": "90000", "source_year": 2026},
        **scalar_fields,
    }
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
    restored = client.post("/api/import", json=upgraded)
    assert restored.status_code == 201, restored.text
    assert client.get("/api/export").json() == upgraded


def test_import_into_a_populated_database_is_a_409(client: TestClient) -> None:
    """Preserving ids means a populated database is refused, not silently merged."""
    _seed_projectable_household(client)
    doc = client.get("/api/export").json()
    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 409


_SHIFT = 1000


def _shifted_export(doc: dict[str, Any]) -> dict[str, Any]:
    """`doc` (a `_seed_rich_household` export) with every id moved up by `_SHIFT`.

    The result names no row in the database, so a reference set back to an original
    id points outside the document at a row that exists.
    """

    def bump(row: dict[str, Any], *keys: str) -> None:
        for k in keys:
            if row.get(k) is not None:
                row[k] += _SHIFT

    doc = json.loads(json.dumps(doc))
    bump(doc["household"], "id")
    for p in doc["people"]:
        bump(p, "id", "household_id")
    for a in doc["accounts"]:
        bump(a, "id", "household_id", "owner_person_id")
    for pp in doc["price_points"]:
        bump(pp, "id", "account_id")
    for c in doc["cash_flows"]:
        bump(c, "id", "household_id", "owner_person_id", "target_account_id")
    for m in doc["milestones"]:
        bump(m, "id", "household_id", "age_person_id")
        bump(m["params"], "person_id", "cash_flow_id")
    for s in doc["scenarios"]:
        bump(s, "id", "household_id")
        cfs = s["overrides"]["cash_flows"]
        s["overrides"]["cash_flows"] = {str(int(k) + _SHIFT): v for k, v in cfs.items()}
    return doc


def _row_count(client: TestClient) -> int:
    paths = ("households", "people", "accounts", "price-points", "cash-flows")
    return sum(len(client.get(f"/api/{p}").json()) for p in (*paths, "milestones", "scenarios"))


# Each case: where in a shifted export to write, and what, so it names a seeded row.
_OUTSIDE: dict[str, tuple[tuple[str | int, ...], Callable[[dict[str, int]], object]]] = {
    "person.household_id": (("people", 0, "household_id"), lambda i: i["household"]),
    "account.household_id": (("accounts", 0, "household_id"), lambda i: i["household"]),
    "account.owner_person_id": (("accounts", 0, "owner_person_id"), lambda i: i["person"]),
    "cash_flow.owner_person_id": (("cash_flows", 0, "owner_person_id"), lambda i: i["person"]),
    "cash_flow.target_account_id": (
        ("cash_flows", 0, "target_account_id"),
        lambda i: i["account"],
    ),
    "price_point.account_id": (("price_points", 0, "account_id"), lambda i: i["account"]),
    "milestone.age_person_id": (("milestones", 0, "age_person_id"), lambda i: i["person"]),
    "milestone.params.person_id": (("milestones", 0, "params", "person_id"), lambda i: i["person"]),
    "milestone.params.cash_flow_id": (
        ("milestones", 1, "params", "cash_flow_id"),
        lambda i: i["cash_flow"],
    ),
    "milestone.params.target_account_id": (
        ("milestones", 1, "params"),
        lambda i: {"type": "lump_sum_in", "amount": "1", "target_account_id": i["account"]},
    ),
    "milestone.params.buyer_person_id": (
        ("milestones", 1, "params"),
        lambda i: {
            "type": "buy_property",
            "price": "1",
            "mortgage": "0",
            "annual_rate": "0.04",
            "buyer_person_id": i["person"],
        },
    ),
    "milestone.params.retag": (
        ("milestones", 1, "params"),
        lambda i: {
            "type": "change_tax_residence",
            "country": "AT",
            "retag": {str(i["account"]): "at.kest"},
        },
    ),
    "scenario.household_id": (("scenarios", 0, "household_id"), lambda i: i["household"]),
    "scenario.overrides.accounts": (
        ("scenarios", 0, "overrides", "accounts"),
        lambda i: {str(i["account"]): {"manual_value": "1"}},
    ),
    "scenario.overrides.cash_flows": (
        ("scenarios", 0, "overrides", "cash_flows"),
        lambda i: {str(i["cash_flow"]): {"amount_monthly": "1"}},
    ),
    "scenario.overrides.added_milestones": (
        ("scenarios", 0, "overrides", "added_milestones"),
        lambda i: [
            {
                "id": _SHIFT + 99,
                "household_id": _SHIFT + i["household"],
                "label": "Retire",
                "on_date": "2050-01-01",
                "params": {"type": "retire", "person_id": i["person"]},
            }
        ],
    ),
}


@pytest.mark.parametrize("case", _OUTSIDE)
def test_import_refuses_a_reference_outside_the_document(client: TestClient, case: str) -> None:
    """Every id a row names must be a row of the same document, or nothing is written.

    Otherwise an import grafts people or accounts onto a household it does not describe.
    """
    hh = _seed_rich_household(client)
    doc = client.get("/api/export").json()
    ids = {
        "household": hh,
        "person": doc["people"][0]["id"],
        "account": doc["accounts"][0]["id"],
        "cash_flow": doc["cash_flows"][0]["id"],
    }
    shifted = _shifted_export(doc)
    path, value = _OUTSIDE[case]
    parent: Any = functools.reduce(operator.getitem, path[:-1], shifted)
    parent[path[-1]] = value(ids)
    before = _row_count(client)

    resp = client.post("/api/import", json=shifted)

    assert resp.status_code == 422, resp.text
    assert "outside" in resp.text
    assert _row_count(client) == before


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    ("group", "patch"),
    [
        ("assumptions", {"inflation": 5}),
        ("tax", {"NL": {"2026": {"bogus_field": "1"}}}),
    ],
)
def test_import_refuses_a_scenario_override_a_save_would_refuse(
    client: TestClient, version: int, group: str, patch: dict[str, Any]
) -> None:
    """Import runs the scenario save checks, so a stored scenario can always project."""
    hh_id = _seed_rich_household(client)
    doc = client.get("/api/export").json()
    doc["version"] = version
    doc["scenarios"][0]["overrides"][group] = patch
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204

    resp = client.post("/api/import", json=doc)

    assert resp.status_code == 422, resp.text
    assert _row_count(client) == 0


def test_import_refuses_while_any_household_exists(client: TestClient) -> None:
    """Import fills an empty database only, even when no id collides."""
    _seed_rich_household(client)
    shifted = _shifted_export(client.get("/api/export").json())
    before = _row_count(client)

    resp = client.post("/api/import", json=shifted)

    assert resp.status_code == 409
    assert _row_count(client) == before


def test_a_shifted_export_imports_into_an_empty_database(client: TestClient) -> None:
    """The control for the refusals above: the shifted document itself is valid."""
    hh_id = _seed_rich_household(client)
    shifted = _shifted_export(client.get("/api/export").json())
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204

    assert client.post("/api/import", json=shifted).status_code == 201
    assert client.get("/api/export", params={"household_id": hh_id + _SHIFT}).json() == shifted


def _empty_db_export(client: TestClient) -> dict[str, Any]:
    """A rich export, with the database emptied so only the document decides."""
    hh_id = _seed_rich_household(client)
    doc = client.get("/api/export").json()
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
    return doc


def _added_retire(doc: dict[str, Any], person_id: object) -> list[dict[str, Any]]:
    """An `added_milestones` entry, stored untyped, that retires `person_id`."""
    return [
        {
            "id": 99,
            "household_id": doc["household"]["id"],
            "label": "Retire",
            "on_date": "2050-01-01",
            "params": {"type": "retire", "person_id": person_id},
        }
    ]


@pytest.mark.parametrize("person_id", [[1], {"id": 1}, True, "abc"])
def test_import_refuses_a_reference_that_is_not_an_id(
    client: TestClient, person_id: object
) -> None:
    """An untyped override holding a list, dict, bool or word where an id belongs is a 422."""
    doc = _empty_db_export(client)
    doc["scenarios"][0]["overrides"]["added_milestones"] = _added_retire(doc, person_id)

    resp = client.post("/api/import", json=doc)

    assert resp.status_code == 422, resp.text
    assert "outside" in resp.text
    assert _row_count(client) == 0


def test_import_accepts_an_added_milestone_id_stored_as_a_string(client: TestClient) -> None:
    """Projection coerces `"1"` to person 1, so a household holding one still round-trips."""
    doc = _empty_db_export(client)
    person_id = doc["people"][0]["id"]
    doc["scenarios"][0]["overrides"]["added_milestones"] = _added_retire(doc, str(person_id))

    assert client.post("/api/import", json=doc).status_code == 201, doc
    assert client.get("/api/export").json() == doc


@pytest.mark.parametrize(
    "section", ["people", "accounts", "price_points", "cash_flows", "milestones", "scenarios"]
)
def test_import_refuses_two_rows_with_one_id(client: TestClient, section: str) -> None:
    """A duplicate id is a malformed document (422), not a populated database (409)."""
    doc = _empty_db_export(client)
    doc[section].append(doc[section][0])

    resp = client.post("/api/import", json=doc)

    assert resp.status_code == 422, resp.text
    assert "share id" in resp.text
    assert _row_count(client) == 0


def test_import_accepts_a_0_1_0_export_with_an_empty_milestones_override(
    tmp_path: Path,
) -> None:
    """v0.1.0 wrote `"milestones": {}` into every scenario's overrides; import drops it."""
    src = make_engine(tmp_path / "src.db")
    create_all(src)
    dst = make_engine(tmp_path / "dst.db")
    create_all(dst)

    try:
        source = _client_on(src)
        _seed_rich_household(source)
        doc = source.get("/api/export").json()
        legacy = {
            **doc,
            "scenarios": [
                {**s, "overrides": {**s["overrides"], "milestones": {}}} for s in doc["scenarios"]
            ],
        }

        target = _client_on(dst)
        resp = target.post("/api/import", json=legacy)
        assert resp.status_code == 201, resp.json()
        assert target.get("/api/export").json() == doc
    finally:
        app.dependency_overrides.clear()


def test_import_refuses_a_non_empty_milestones_override(client: TestClient) -> None:
    """A per-milestone patch never ran, so import refuses it rather than drop it silently."""
    _seed_rich_household(client)
    doc = client.get("/api/export").json()
    doc["scenarios"][0]["overrides"]["milestones"] = {"1": {"on_date": "2030-01-01"}}
    client.delete(f"/api/households/{doc['household']['id']}/all")

    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 422


def test_import_renames_the_old_state_pension_assumption_and_projects(
    client: TestClient,
) -> None:
    """An export from before the rename imports, and its scenario still projects.

    Older exports also carry the dropped `base_currency` and `is_baseline` fields.
    """
    _seed_rich_household(client)
    doc = client.get("/api/export").json()
    doc["household"]["base_currency"] = "EUR"
    scenario = doc["scenarios"][0]
    scenario["is_baseline"] = False
    scenario["overrides"]["assumptions"] = {"aow_growth_months_per_decade": 6}
    client.delete(f"/api/households/{doc['household']['id']}/all")

    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 201, resp.json()
    stored = client.get("/api/export").json()["scenarios"][0]["overrides"]["assumptions"]
    assert stored == {"state_pension_growth_months_per_decade": 6}
    projected = client.post(
        "/api/project",
        json={"start": "2026-01-01", "n_runs": 1, "scenario_id": scenario["id"]},
    )
    assert projected.status_code == 200, projected.text


def test_import_drops_the_removed_flat_pension_rate_and_projects(client: TestClient) -> None:
    """A v0.1.1 export may override `pension_withdrawal_rate`; it imports and projects."""
    _seed_rich_household(client)
    doc = client.get("/api/export").json()
    scenario = doc["scenarios"][0]
    scenario["overrides"]["tax"] = {
        "NL": {
            "2026": {"pension_withdrawal_rate": "0.40", "box3_rate": "0.37"},
            "2027": {"pension_withdrawal_rate": "0.41"},
        },
        "AT": {"2026": {"pension_withdrawal_rate": "0.40"}},
    }
    client.delete(f"/api/households/{doc['household']['id']}/all")

    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 201, resp.json()
    stored = client.get("/api/export").json()["scenarios"][0]["overrides"]["tax"]
    assert stored == {"NL": {"2026": {"box3_rate": "0.37"}}}
    projected = client.post(
        "/api/project",
        json={"start": "2026-01-01", "n_runs": 1, "scenario_id": scenario["id"]},
    )
    assert projected.status_code == 200, projected.text


def test_the_retired_state_pension_assumption_name_is_a_422(client: TestClient) -> None:
    """`aow_growth_months_per_decade` was renamed; sent now, it is refused, not ignored."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/project",
        json={"start": "2026-01-01", "assumptions": {"aow_growth_months_per_decade": 6}},
    )
    assert resp.status_code == 422


def test_deleting_a_household_with_everything_empties_the_database_for_import(
    client: TestClient,
) -> None:
    """The way out of the example household: delete it and all it holds, then restore.

    The plain household DELETE refuses while rows still reference it, so this route
    removes the dependants too, and an import into the emptied database then succeeds.
    """
    hh_id = _seed_rich_household(client)
    doc = client.get("/api/export").json()

    resp = client.delete(f"/api/households/{hh_id}/all")
    assert resp.status_code == 204
    for path in ("households", "people", "accounts", "cash-flows", "milestones", "scenarios"):
        assert client.get(f"/api/{path}").json() == [], path
    assert client.get("/api/price-points").json() == []

    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 201
    assert client.get("/api/export").json() == doc


# An EQUITY account on the Box 1 pension treatment is taxed on its owner's income and
# AOW date just as a PENSION account is, so it needs an owner too.
_PENSION_KINDS = pytest.mark.parametrize("kind", ["pension", "equity"])


def _export_with_an_ownerless_pension(client: TestClient) -> dict[str, Any]:
    """An export of the one-person household plus a PENSION account saved with no owner."""
    _seed_projectable_household(client)
    doc = client.get("/api/export").json()
    cash = doc["accounts"][0]
    pension = {
        **cash,
        "id": cash["id"] + 100,
        "name": "Pension pot",
        "kind": "pension",
        "tax_treatment": "nl.box1_pension",
        "owner_person_id": None,
        "liquid_from": "2057-01-01",
    }
    doc["accounts"].append(pension)
    client.delete(f"/api/households/{doc['household']['id']}/all")
    return doc


@_PENSION_KINDS
def test_import_gives_an_ownerless_pension_the_only_person(client: TestClient, kind: str) -> None:
    """An export from before every pension needed an owner still imports.

    In a one-person household the pension can only be that person's, as the migration
    decides for a stored database.
    """
    doc = _export_with_an_ownerless_pension(client)
    doc["accounts"][-1]["kind"] = kind

    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 201, resp.json()
    pension = next(a for a in client.get("/api/accounts").json() if a["name"] == "Pension pot")
    assert pension["owner_person_id"] == doc["people"][0]["id"]


@_PENSION_KINDS
def test_import_refuses_an_ownerless_pension_when_the_owner_is_unknown(
    client: TestClient, kind: str
) -> None:
    """With two people the import cannot guess whose pension it is, so it names the account.

    The file is all the user has (the browser build keeps nothing else), so the 422 says
    what to change in it rather than sending them to an Accounts page they cannot reach.
    """
    doc = _export_with_an_ownerless_pension(client)
    doc["accounts"][-1]["kind"] = kind
    alex = doc["people"][0]
    doc["people"].append({**alex, "id": alex["id"] + 1, "name": "Sam"})

    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 422
    detail = str(resp.json()["detail"])
    assert "'Pension pot'" in detail
    assert "set its owner_person_id in the file" in detail


def test_deleting_an_unknown_household_with_everything_is_a_404(client: TestClient) -> None:
    """An unknown id is a 404, not a silent no-op."""
    assert client.delete("/api/households/999/all").status_code == 404


def test_import_rejects_an_unknown_version(client: TestClient) -> None:
    """A document from a future format is refused rather than half-read."""
    _seed_projectable_household(client)
    doc = client.get("/api/export").json()
    doc["version"] = 999
    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 422


def test_refresh_prices_reports_per_account_outcomes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route wires prices.refresh_prices to HTTP.

    Outcomes serialise with Decimal as a string, and a failed account is reported
    rather than failing the request. The refresh logic itself is covered in
    test_prices.py with injected fetchers.
    """
    _make_household(client)

    def fake_refresh(
        _session: object, _household_id: int, **_kw: object
    ) -> list[prices.RefreshOutcome]:
        return [
            prices.RefreshOutcome(1, "ETF", ok=True, value_eur=Decimal("1234.56")),
            prices.RefreshOutcome(2, "Fund", ok=False, error="Stooq is down"),
        ]

    monkeypatch.setattr(prices, "refresh_prices", fake_refresh)
    resp = client.post("/api/refresh-prices")
    assert resp.status_code == 200
    body = resp.json()
    assert body[0] == {
        "account_id": 1,
        "account_name": "ETF",
        "ok": True,
        "value_eur": "1234.56",
        "error": None,
    }
    assert body[1]["ok"] is False
    assert "Stooq" in body[1]["error"]


def test_refresh_prices_needs_a_household(client: TestClient) -> None:
    """/api/refresh-prices 404s when no household exists yet."""
    assert client.post("/api/refresh-prices").status_code == 404


def test_manual_price_value_upserts_and_serializes(client: TestClient) -> None:
    """The route wires record_manual_price to HTTP and upserts on a same-day re-post."""
    hh_id = _make_household(client)
    account = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Savings",
            "kind": "cash",
            "tax_treatment": "nl.box3_bank",
            "manual_value": "100.00",
        },
    ).json()
    resp = client.post(
        "/api/price-points/manual",
        json={"account_id": account["id"], "date": "2026-07-24", "value": "12345.67"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["value_eur"] == "12345.67"
    assert body["source"] == "manual"
    # same-day re-post upserts rather than duplicating (UNIQUE constraint path)
    resp = client.post(
        "/api/price-points/manual",
        json={"account_id": account["id"], "date": "2026-07-24", "value": "200.00"},
    )
    assert resp.status_code == 201
    points = [p for p in client.get("/api/price-points").json() if p["account_id"] == account["id"]]
    assert len(points) == 1
    assert points[0]["value_eur"] == "200.00"


def test_manual_price_requires_exactly_one_of_price_or_value(client: TestClient) -> None:
    """Both, neither, and an unknown account_id are rejected with 400/400/404."""
    hh_id = _make_household(client)
    account = client.post(
        "/api/accounts",
        json={"household_id": hh_id, "name": "S", "kind": "cash", "tax_treatment": "nl.box3_bank"},
    ).json()
    both = client.post(
        "/api/price-points/manual",
        json={"account_id": account["id"], "date": "2026-07-24", "price": "1", "value": "1"},
    )
    neither = client.post(
        "/api/price-points/manual", json={"account_id": account["id"], "date": "2026-07-24"}
    )
    assert both.status_code == 400
    assert neither.status_code == 400
    missing = client.post(
        "/api/price-points/manual", json={"account_id": 9999, "date": "2026-07-24", "value": "1"}
    )
    assert missing.status_code == 404


def test_manual_price_foreign_currency_converts_server_side(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A USD per-unit price posted through the route converts to EUR at the ECB rate."""
    monkeypatch.setattr("vuurtoren.prices.fetch_ecb_feed", lambda: ECB_XML_USD)
    hh_id = _make_household(client)
    account = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "World ETF",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "price_source": "stooq",
            "isin": "VT",
            "currency": "USD",
            "units": "10",
        },
    ).json()
    resp = client.post(
        "/api/price-points/manual",
        json={"account_id": account["id"], "date": "2026-07-24", "price": "98.90"},
    )
    assert resp.status_code == 201
    assert resp.json()["value_eur"] == "911.52"


def test_manual_price_returns_502_when_ecb_feed_is_down(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A foreign-currency manual price 502s with an ECB-mentioning detail when the feed is down."""

    def _dead_feed() -> str:
        msg = "connection refused"
        raise OSError(msg)

    monkeypatch.setattr("vuurtoren.prices.fetch_ecb_feed", _dead_feed)
    hh_id = _make_household(client)
    account = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "World ETF",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "currency": "USD",
            "units": "10",
        },
    ).json()
    resp = client.post(
        "/api/price-points/manual",
        json={"account_id": account["id"], "date": "2026-07-24", "price": "98.90"},
    )
    assert resp.status_code == 502
    assert "ECB" in resp.json()["detail"]


def test_project_applies_scenario_overrides_when_building_the_plan(client: TestClient) -> None:
    """The scenario seam: /api/project routes non-tax override groups through apply_scenario.

    Otherwise the engine would reject them.
    """
    hh_id = _seed_projectable_household(client)
    flow_id = client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "rent",
            "amount_monthly": "1000.00",
            "kind": "expense",
            "inflation_linked": False,
        },
    ).json()["id"]
    scenario_id = client.post(
        "/api/scenarios",
        json={
            "household_id": hh_id,
            "name": "Rent nicer",
            "overrides": {"cash_flows": {str(flow_id): {"amount_monthly": "2000.00"}}},
        },
    ).json()["id"]
    base = client.post("/api/project", json={"start": "2026-01-01"}).json()
    alt = client.post(
        "/api/project", json={"start": "2026-01-01", "scenario_id": scenario_id}
    ).json()
    assert float(alt["net_worth"][0][-1]) < float(base["net_worth"][0][-1])


def test_project_applies_a_per_account_override(client: TestClient) -> None:
    """A per-account override reaches the projection instead of 400-ing (2026-07-28).

    The group that gates both the sensitivity tornado's return row and the allocation
    comparison; a higher assumed return must raise ending net worth.
    """
    hh_id = _seed_projectable_household(client)
    account_id = client.get("/api/accounts").json()[0]["id"]
    scenario_id = client.post(
        "/api/scenarios",
        json={
            "household_id": hh_id,
            "name": "Per-account tweak",
            "overrides": {"accounts": {str(account_id): {"return_assumption": 0.12}}},
        },
    ).json()["id"]

    base = client.post("/api/project", json={"start": "2026-01-01"})
    tweaked = client.post("/api/project", json={"start": "2026-01-01", "scenario_id": scenario_id})
    assert tweaked.status_code == 200
    assert tweaked.json()["net_worth"][0][-1] > base.json()["net_worth"][0][-1]


def test_project_rejects_a_per_account_override_for_an_unknown_id(client: TestClient) -> None:
    """An accounts override naming an id outside the plan is a 400, not a silent no-op.

    A saved scenario is checked at save; this is the unsaved one a drawer previews.
    """
    _seed_projectable_household(client)
    overrides = {"accounts": {"9999": {"return_assumption": 0.1}}}
    resp = client.post("/api/project", json={"start": "2026-01-01", "overrides": overrides})
    assert resp.status_code == 400
    assert "unknown id" in resp.json()["detail"]


def test_project_rejects_an_account_override_with_an_unknown_treatment(
    client: TestClient,
) -> None:
    """A typo'd tax_treatment in an override is a 400, as it is on the account itself.

    Unchecked, it taxed the account under no rule at all: Box 3 silently fell to zero.
    """
    hh_id = _seed_projectable_household(client)
    account_id = client.get("/api/accounts").json()[0]["id"]
    resp = client.post(
        "/api/project",
        json={
            "start": "2026-01-01",
            "household_id": hh_id,
            "overrides": {"accounts": {str(account_id): {"tax_treatment": "nl.box3_investmnet"}}},
        },
    )
    assert resp.status_code == 400
    assert "nl.box3_investmnet" in resp.json()["detail"]


def _post_typo_account(client: TestClient, hh_id: int, _db: Path) -> Response:
    return client.post(
        "/api/accounts",
        json={"household_id": hh_id, "name": "Typo", "tax_treatment": "nl.box3_investmnet"},
    )


def _put_typo_account(client: TestClient, _hh_id: int, _db: Path) -> Response:
    account = client.get("/api/accounts").json()[0]
    return client.put(
        f"/api/accounts/{account['id']}", json={**account, "tax_treatment": "nl.box3_investmnet"}
    )


def _import_typo_account(client: TestClient, _hh_id: int, _db: Path) -> Response:
    doc = client.get("/api/export").json()
    doc["accounts"][0]["tax_treatment"] = "nl.box3_investmnet"
    return client.post("/api/import", json=doc)


def _apply_actual_typo_account(client: TestClient, hh_id: int, _db: Path) -> Response:
    new = {"household_id": hh_id, "name": "Typo", "tax_treatment": "nl.box3_investmnet"}
    return client.post("/api/import/actual/apply", json={"new_accounts": [new]})


def _project_typo_override(client: TestClient, hh_id: int, _db: Path) -> Response:
    account_id = client.get("/api/accounts").json()[0]["id"]
    overrides = {"accounts": {str(account_id): {"tax_treatment": "nl.box3_investmnet"}}}
    return client.post(
        "/api/project", json={"start": "2026-01-01", "household_id": hh_id, "overrides": overrides}
    )


def _project_stored_typo(client: TestClient, _hh_id: int, db: Path) -> Response:
    with make_engine(db).begin() as connection:
        connection.execute(text("UPDATE account SET tax_treatment = 'nl.box3_investmnet'"))
    return client.post("/api/project", json={"start": "2026-01-01", "n_runs": 1})


@pytest.mark.parametrize(
    ("send", "status"),
    [
        (_post_typo_account, 422),
        (_put_typo_account, 422),
        (_import_typo_account, 422),
        (_apply_actual_typo_account, 422),
        (_project_typo_override, 400),
        (_project_stored_typo, 400),
    ],
    ids=["create", "update", "import", "actual import", "scenario override", "stored row"],
)
def test_every_entry_point_refuses_the_same_unknown_treatment(
    client: TestClient,
    tmp_path: Path,
    send: Callable[[TestClient, int, Path], Response],
    status: int,
) -> None:
    """Every way an account reaches the regime asks `tax.registry.check_treatments`.

    A save is a 422 and a projection a 400, each naming the key; none of them lets the
    account through to be taxed as nothing.
    """
    hh_id = _seed_projectable_household(client)
    resp = send(client, hh_id, tmp_path / "test.db")
    assert resp.status_code == status
    assert "nl.box3_investmnet" in resp.json()["detail"]


def test_a_household_stored_on_an_unregistered_country_refuses_saves_and_projections(
    client: TestClient, tmp_path: Path
) -> None:
    """A household row from before the country was checked is refused, not waved through.

    Saving an account to it used to pass unchecked (no regime to ask), and projecting it
    raised a bare KeyError, a 500.
    """
    hh_id = _seed_projectable_household(client)
    with make_engine(tmp_path / "test.db").begin() as connection:
        connection.execute(text("UPDATE household SET tax_country = 'XX'"))
    saved = _post_typo_account(client, hh_id, tmp_path / "test.db")
    assert saved.status_code == 422
    assert saved.json()["detail"] == "no tax regime for country 'XX'"
    projected = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 1})
    assert projected.status_code == 400
    assert projected.json()["detail"] == "no tax regime for country 'XX'"


@pytest.mark.parametrize("n_runs", [0, -1, 10_001])
def test_project_rejects_an_out_of_range_run_count(client: TestClient, n_runs: int) -> None:
    """n_runs=0 divided by zero (a 500) and an unbounded one could exhaust memory."""
    _seed_projectable_household(client)
    resp = client.post("/api/project", json={"start": "2026-01-01", "n_runs": n_runs})
    assert resp.status_code == 422


def test_a_monte_carlo_projection_returns_bands_and_success_probability(
    client: TestClient,
) -> None:
    """n_runs > 1 responds with p10/p50/p90 bands and a success probability.

    It also reports the seed actually used — not 10,000 full rows of JSON.
    """
    _seed_projectable_household(client)
    resp = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 64, "seed": 42})
    assert resp.status_code == 200
    data = resp.json()
    assert "net_worth" not in data
    assert set(data["bands"]) == {"p10", "p50", "p90"}
    assert len(data["bands"]["p50"]) == len(data["months"])
    assert 0.0 <= data["success_probability"] <= 1.0
    assert data["seed"] == 42
    again = client.post(
        "/api/project", json={"start": "2026-01-01", "n_runs": 64, "seed": 42}
    ).json()
    assert again["bands"]["p50"] == data["bands"]["p50"]


def test_a_monte_carlo_projection_without_a_seed_gets_one_assigned(client: TestClient) -> None:
    """A Monte Carlo run with no seed given still gets one assigned in the response."""
    _seed_projectable_household(client)
    data = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 8}).json()
    assert isinstance(data["seed"], int)


def test_a_deterministic_projection_includes_flow_totals(client: TestClient) -> None:
    """A deterministic projection includes a total for each cash-flow kind."""
    _seed_projectable_household(client)
    data = client.post("/api/project", json={"start": "2026-01-01"}).json()
    assert set(data["flow_totals"]) == {"income", "expenses", "contributions", "housing"}


def test_the_tax_config_endpoint_serves_resolved_values_with_provenance(
    client: TestClient,
) -> None:
    """/api/tax-config serves resolved rates alongside their provenance status."""
    _make_household(client)
    resp = client.get("/api/tax-config", params={"year": 2026})
    assert resp.status_code == 200
    data = resp.json()
    assert data["country"] == "NL"
    box3 = data["fields"]["box3_rate"]
    assert box3["value"] == "0.36"
    assert box3["status"] == "final"
    assert box3["source"].startswith("http")
    assert data["fields"]["box3_forfait_bank"]["status"] == "provisional"
    assert data["fields"]["wwr_rate"]["status"] == "proposed"


def test_the_tax_config_endpoint_distinguishes_field_source_years(client: TestClient) -> None:
    """Each figure carries the year of the source the projection uses."""
    _make_household(client)
    data = client.get("/api/tax-config", params={"year": 2027}).json()
    assert data["fields"]["starter_exemption_value_cap"]["source_year"] == 2027
    assert data["fields"]["box3_allowance_per_person"]["source_year"] == 2027
    assert data["fields"]["box3_rate"]["source_year"] == 2026
    assert data["fields"]["box1_rate_1"]["source_year"] == 2027
    assert data["fields"]["regime_switch_year"]["source_year"] == 2026


def test_the_tax_config_endpoint_keeps_an_edited_figures_source_year(
    client: TestClient,
) -> None:
    """An edit applies to its year only and keeps the figure's source year."""
    household_id = _make_household(client)
    response = client.post(
        "/api/scenarios",
        json={
            "household_id": household_id,
            "name": "Edited rate",
            "overrides": {"tax": {"NL": {"2030": {"box3_rate": "0.40"}}}},
        },
    )
    assert response.status_code == 201
    scenario_id = response.json()["id"]
    edited = client.get("/api/tax-config", params={"year": 2030, "scenario_id": scenario_id}).json()
    assert edited["fields"]["box3_rate"]["source_year"] == 2026
    assert edited["fields"]["box3_rate"]["status"] == "user"
    later = client.get("/api/tax-config", params={"year": 2031, "scenario_id": scenario_id}).json()
    assert later["fields"]["box3_rate"]["source_year"] == 2026
    assert later["fields"]["box3_rate"]["value"] == "0.36"


def test_the_tax_config_endpoint_ships_each_figure_s_unit(client: TestClient) -> None:
    """The panel formats and range-checks from the `Money`/`Rate`/`Year` annotation.

    Re-deriving "is this a rate?" from field names in the client is what this avoids:
    the declaration next to the field already drives indexing and the range validator.
    """
    _make_household(client)
    data = client.get("/api/tax-config", params={"year": 2026}).json()
    assert data["currency"] == "EUR"
    assert data["fields"]["box3_rate"]["unit"] == "/1"
    assert data["fields"]["box3_allowance_per_person"]["unit"] == "currency"
    assert data["fields"]["regime_switch_year"]["unit"] == "year"


def test_meta_names_the_model_s_limits_for_the_household_s_country(client: TestClient) -> None:
    """/api/meta carries what the Plan surface needs to be judged honestly.

    Each limitation says which way it bends the answer, because a reader who knows the
    model omits something still cannot tell whether the omission flatters them.
    """
    _make_household(client)
    data = client.get("/api/meta").json()
    assert data["tax_country"] == "NL"
    assert len(data["limitations"]) >= 3
    for lim in data["limitations"]:
        assert lim["direction"] in {"understates", "overstates", "either"}
        assert lim["nl"]
        assert lim["en"]
        # Both locales written out, not one echoed into the other: these are tax terms
        # ("heffingskorting", "lijfrente") that stay Dutch inside otherwise-English prose.
        assert lim["nl"] != lim["en"]


def test_meta_adds_the_us_overlay_limits_for_a_us_person(client: TestClient) -> None:
    """A US person's Plan lists what the US overlay leaves out, not only the Dutch list."""
    hh_id = _make_household(client)
    dutch_only = client.get("/api/meta").json()["limitations"]
    client.post(
        "/api/people",
        json={
            "household_id": hh_id,
            "name": "Sam",
            "birth_date": "1990-01-01",
            "us_person": True,
            "us_filing_status": "single",
        },
    )
    meta = client.get("/api/meta").json()
    assert meta["overlay_countries"] == ["US"]
    with_us = meta["limitations"]
    assert with_us[: len(dutch_only)] == dutch_only
    assert any("NIIT" in lim["en"] for lim in with_us[len(dutch_only) :])


def test_meta_marks_a_household_as_example_data_only_while_it_still_is(
    client: TestClient,
) -> None:
    """The "not your numbers" marker follows the data, not the build.

    It was gated on the Pyodide flag, so a visitor to a hosted server build read a
    stranger's figures with nothing saying so. Matching on names means it also switches
    off the moment they put their own in — which is when it should.
    """
    spec = load_household_spec(EXAMPLE_HOUSEHOLD_PATH)
    hh_id = client.post("/api/households", json={"name": spec.household.name}).json()["id"]
    # One person short of the example: the marker must not fire on a partial match.
    for person in spec.people[:-1]:
        client.post(
            "/api/people",
            json={
                "household_id": hh_id,
                "name": person.name,
                "birth_date": person.birth_date.isoformat(),
            },
        )
    assert client.get("/api/meta").json()["example_data"] is False

    last = spec.people[-1]
    client.post(
        "/api/people",
        json={
            "household_id": hh_id,
            "name": last.name,
            "birth_date": last.birth_date.isoformat(),
        },
    )
    assert client.get("/api/meta").json()["example_data"] is True

    # Renaming the household is a visitor making it theirs, and the marker goes.
    renamed = client.put(
        f"/api/households/{hh_id}",
        json={"name": "Our Household", "tax_country": "NL"},
    )
    assert renamed.status_code == 200
    assert client.get("/api/meta").json()["example_data"] is False


def test_the_tax_country_list_offers_residences_not_every_config(client: TestClient) -> None:
    """/api/tax-countries lists regimes, not `TAX_CONFIG`.

    The US figures are registered as a citizenship overlay's parameters. Offering "US"
    as a place to live would have handed the household editor an option that 404s the
    projection — which is the failure the select exists to prevent.
    """
    resp = client.get("/api/tax-countries")
    assert resp.status_code == 200
    assert resp.json() == ["AT", "NL"]


def test_project_accepts_live_tax_overrides(client: TestClient) -> None:
    """The tax panel's live editing path: `overrides.tax` without saving a scenario."""
    _seed_projectable_household(client)
    base = client.post("/api/project", json={"start": "2026-01-01"}).json()
    edited = client.post(
        "/api/project",
        json={
            "start": "2026-01-01",
            "overrides": {"tax": {"NL": {"2026": {"box3_allowance_per_person": "0"}}}},
        },
    ).json()
    assert edited["tax_paid"]["investment_tax"][0][0] > base["tax_paid"]["investment_tax"][0][0]


def test_a_plan_request_with_an_unknown_field_is_a_422(client: TestClient) -> None:
    """A stray field is refused, not ignored: `tax_overrides` would drop the tax edits."""
    _seed_projectable_household(client)
    tax = {"NL": {"2026": {"box3_rate": "0.40"}}}
    for path, extra in [
        ("/api/project", {}),
        ("/api/sensitivity", {}),
        ("/api/solve", {"knob": "monthly_spending", "goal": {"type": "fire_by", "year": 2050}}),
    ]:
        body = {"start": "2026-01-01", "tax_overrides": tax, **extra}
        assert client.post(path, json=body).status_code == 422, path


def test_inline_overrides_change_projection_without_persisting(client: TestClient) -> None:
    """A drafted milestone previews through /api/project and saves nothing."""
    hh_id = _seed_projectable_household(client)
    base = client.post("/api/project", json={"start": "2026-08-01"}).json()
    preview = client.post(
        "/api/project",
        json={
            "start": "2026-08-01",
            "overrides": {
                "added_milestones": [
                    {
                        "id": 0,
                        "household_id": hh_id,
                        "label": "windfall",
                        "on_date": "2027-01-01",
                        "params": {"type": "lump_sum_in", "amount": "100000"},
                    }
                ]
            },
        },
    ).json()
    assert preview["net_worth"][0][-1] > base["net_worth"][0][-1]
    assert client.get("/api/milestones").json() == []


def test_inline_overrides_are_mutually_exclusive_with_a_scenario(client: TestClient) -> None:
    """/api/project rejects overrides combined with scenario_id."""
    hh_id = _seed_projectable_household(client)
    scenario_id = client.post("/api/scenarios", json={"household_id": hh_id, "name": "S"}).json()[
        "id"
    ]
    resp = client.post(
        "/api/project",
        json={"start": "2026-08-01", "overrides": {}, "scenario_id": scenario_id},
    )
    assert resp.status_code == 400


def test_startup_migrates_before_the_first_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lifespan hook leaves a migrated database behind before any request arrives.

    Migrating on demand instead puts `alembic upgrade` on the request path, where
    concurrent first requests each run one and corrupt alembic's process-global state.
    """
    db_path = tmp_path / "startup.db"
    monkeypatch.setenv("VUURTOREN_DB", str(db_path))
    _engine.cache_clear()
    try:
        with TestClient(app):  # entering runs lifespan; no request is made inside
            tables = inspect(make_engine(db_path)).get_table_names()
    finally:
        _engine.cache_clear()

    assert "alembic_version" in tables
    assert "household" in tables


def test_sensitivity_ranks_the_assumptions(client: TestClient) -> None:
    """/api/sensitivity returns one bar per knob, widest first, each stating its delta."""
    _seed_projectable_household(client)
    resp = client.post("/api/sensitivity", json={"start": "2026-01-01", "metric": "end_net_worth"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["metric"] == "end_net_worth"
    assert body["baseline"] is not None
    knobs = [r["knob"] for r in body["rows"]]
    assert "inflation" in knobs
    assert all(r["delta"] > 0 for r in body["rows"])
    widths = [abs(r["high"] - r["low"]) for r in body["rows"] if r["low"] is not None]
    assert widths == sorted(widths, reverse=True)


def test_sensitivity_baseline_end_worth_is_in_real_terms(client: TestClient) -> None:
    """The zero line is the projection's last net worth in today's euros, like the bars."""
    _seed_projectable_household(client)
    req = {"start": "2026-01-01", "assumptions": {"inflation": 0.03}}
    projection = client.post("/api/project", json=req).json()
    real_end = projection["net_worth"][0][-1] / projection["inflation_factor"][-1]
    body = client.post("/api/sensitivity", json={**req, "metric": "end_net_worth"}).json()
    assert body["baseline"] == pytest.approx(real_end)


# --- FBAR / FATCA worksheet ---


def test_the_fbar_worksheet_is_empty_for_a_household_with_no_us_person(
    client: TestClient,
) -> None:
    """Not a 404 and not an error: "nobody here files" is an answer worth rendering."""
    _seed_projectable_household(client)

    resp = client.post(
        "/api/reporting/fbar",
        json={"start": "2026-01-01", "year": 2026, "usd_per_eur_override": "0.851"},
    )

    assert resp.status_code == 200
    assert resp.json()["worksheets"] == []


def test_the_fbar_worksheet_reports_a_us_persons_accounts_in_dollars(
    client: TestClient,
) -> None:
    """The whole worksheet end to end: peak during the year, at the year-end rate.

    The override stands in for the Treasury fetch, which no projected year has published —
    that is the normal case here, not a fault, and the endpoint says so when it is absent.
    """
    hh_id = _seed_projectable_household(client)
    person = client.post(
        "/api/people",
        json={
            "household_id": hh_id,
            "name": "Sam",
            "birth_date": "1990-01-01",
            "us_person": True,
            "us_filing_status": "single",
        },
    ).json()
    client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Dutch savings",
            "kind": "cash",
            "tax_treatment": "nl.box3_bank",
            "manual_value": "250000.00",
            "owner_person_id": person["id"],
        },
    )

    data = client.post(
        "/api/reporting/fbar",
        json={"start": "2026-01-01", "year": 2026, "usd_per_eur_override": "0.851"},
    ).json()

    assert data["rate"]["exchange_rate"] == "0.851"
    [sheet] = data["worksheets"]
    assert sheet["person_name"] == "Sam"
    # €250,000 divided by 0.851, not multiplied: dollars are the larger number.
    assert Decimal(sheet["aggregate_peak_usd"]) > Decimal(250_000)
    assert sheet["fbar_triggered"] is True
    assert sheet["fatca_triggered"] is True


def test_the_fbar_worksheet_refuses_a_year_outside_the_horizon(client: TestClient) -> None:
    """Reporting every threshold as uncrossed would be the worst possible answer."""
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/people",
        json={
            "household_id": hh_id,
            "name": "Sam",
            "birth_date": "1990-01-01",
            "us_person": True,
        },
    )

    resp = client.post(
        "/api/reporting/fbar",
        json={"start": "2026-01-01", "year": 1999, "usd_per_eur_override": "0.851"},
    )

    assert resp.status_code == 400
    assert "1999" in resp.json()["detail"]


@pytest.mark.parametrize("rate", ["0", "-1"])
def test_the_fbar_override_rate_must_be_positive(client: TestClient, rate: str) -> None:
    """Zero divided by nothing with a 500; a negative rate reported negative dollars."""
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/people",
        json={"household_id": hh_id, "name": "Sam", "birth_date": "1990-01-01", "us_person": True},
    )
    resp = client.post(
        "/api/reporting/fbar",
        json={"start": "2026-01-01", "year": 2026, "usd_per_eur_override": rate},
    )
    assert resp.status_code == 422


# --- early retirement ---


def _seed_retirable_household(client: TestClient) -> tuple[int, int]:
    """A projectable household plus a salary and living costs — retirement needs both."""
    hh_id = _seed_projectable_household(client)
    person_id = client.get("/api/people").json()[0]["id"]
    client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "owner_person_id": person_id,
            "label": "salary",
            "amount_monthly": "5000.00",
            "kind": "income",
        },
    )
    client.post(
        "/api/cash-flows",
        json={
            "household_id": hh_id,
            "label": "living",
            "amount_monthly": "2500.00",
            "kind": "expense",
        },
    )
    return hh_id, person_id


def test_retirement_solves_for_a_date(client: TestClient) -> None:
    """Mode 1: give a target probability, get the earliest date that clears it."""
    _, person_id = _seed_retirable_household(client)
    resp = client.post(
        "/api/retirement",
        json={
            "start": "2026-01-01",
            "person_ids": [person_id],
            "residual_monthly": "0",
            "probability": 0.85,
            "n_runs": 100,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["converged"] is True
    assert data["retire_date"] is not None
    # The 4%-rule date rides along so the UI can show both; they answer different
    # questions and are not required to agree.
    assert "fi_date" in data


def test_retirement_reports_odds_for_a_named_date(client: TestClient) -> None:
    """Mode 2: give the date, get the probability."""
    _, person_id = _seed_retirable_household(client)
    resp = client.post(
        "/api/retirement",
        json={
            "start": "2026-01-01",
            "person_ids": [person_id],
            "residual_monthly": "0",
            "at_date": "2040-01-01",
            "n_runs": 100,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["retire_date"] == "2040-01-01"
    assert 0.0 <= data["achieved"] <= 1.0


def test_a_projection_can_retire_people_on_a_date(client: TestClient) -> None:
    """`retire` runs the plan the retirement solver tests, so a report can print it.

    Before the date the two runs agree; from the month after it the salary stops, so the
    retired run ends poorer. A person or date the plan cannot retire is a 400.
    """
    _, person_id = _seed_retirable_household(client)
    base = {"start": "2026-01-01"}
    retire = {"person_ids": [person_id], "residual_monthly": "0", "at_date": "2040-01-01"}
    plan = client.post("/api/project", json=base).json()
    retired = client.post("/api/project", json={**base, "retire": retire}).json()
    stop = plan["months"].index("2040-01-01")
    assert retired["net_worth"][0][: stop + 1] == plan["net_worth"][0][: stop + 1]
    assert retired["net_worth"][0][-1] < plan["net_worth"][0][-1]
    for bad in ({**retire, "person_ids": [9999]}, {**retire, "at_date": "2300-01-01"}):
        assert client.post("/api/project", json={**base, "retire": bad}).status_code == 400


def test_retiring_after_a_stored_retire_revives_no_income(client: TestClient) -> None:
    """A `retire` after a stored Retire has no salary left to cut; one before it does.

    After it, the plan is unchanged, not paid the residual again, so its odds are the
    plan's own. Before it, the salary drops to the residual until the stored stop, so the
    odds can only be lower, and with a volatile pot they are strictly lower.
    """
    hh_id, person_id = _seed_retirable_household(client)
    client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Big equity",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "300000.00",
            "return_assumption": 0.05,
            "volatility_assumption": 0.2,
        },
    )
    client.post(
        "/api/milestones",
        json={
            "household_id": hh_id,
            "label": "Retire",
            "on_date": "2040-01-01",
            "params": {"type": "retire", "person_id": person_id},
        },
    )
    base = {"start": "2026-01-01"}
    after = {"person_ids": [person_id], "residual_monthly": "1000", "at_date": "2045-01-01"}
    plan = client.post("/api/project", json=base).json()
    retired = client.post("/api/project", json={**base, "retire": after}).json()
    assert retired["net_worth"] == plan["net_worth"]
    odds = {**base, **after, "n_runs": 200}
    late = client.post("/api/retirement", json=odds).json()["achieved"]
    early = client.post("/api/retirement", json={**odds, "at_date": "2035-01-01"}).json()[
        "achieved"
    ]
    assert 0 < early < late < 1


def test_the_retirement_fi_date_is_the_expected_path_the_report_prints(
    client: TestClient,
) -> None:
    """The solver's FI date is the retired plan's deterministic one, as /api/project has it.

    Not one random Monte Carlo path's.
    """
    hh_id, person_id = _seed_retirable_household(client)
    # A volatile pot, so one random path reaches FI in another month than the expected one.
    client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Big equity",
            "kind": "equity",
            "tax_treatment": "nl.box3_investment",
            "manual_value": "300000.00",
            "return_assumption": 0.05,
            "volatility_assumption": 0.2,
        },
    )
    retire = {"person_ids": [person_id], "residual_monthly": "0", "at_date": "2045-06-01"}
    solved = client.post(
        "/api/retirement", json={"start": "2026-01-01", **retire, "n_runs": 50}
    ).json()
    projected = client.post("/api/project", json={"start": "2026-01-01", "retire": retire}).json()
    assert solved["fi_date"] == projected["fire"]["fi_dates"][0]


@pytest.mark.parametrize("path", ["/api/project", "/api/retirement"])
def test_a_negative_residual_income_is_a_422(client: TestClient, path: str) -> None:
    """Earning less than nothing after stopping is a typo, not a plan."""
    _, person_id = _seed_retirable_household(client)
    retire = {"person_ids": [person_id], "residual_monthly": "-100", "at_date": "2040-01-01"}
    body = (
        {"start": "2026-01-01", "retire": retire}
        if path == "/api/project"
        else {"start": "2026-01-01", **retire, "n_runs": 10}
    )
    assert client.post(path, json=body).status_code == 422


@pytest.mark.parametrize("path", ["/api/project", "/api/retirement"])
def test_a_residual_share_is_a_fraction_and_not_beside_an_amount(
    client: TestClient, path: str
) -> None:
    """A share replaces the amount: both at once, or a share above 1, is a 422."""
    _, person_id = _seed_retirable_household(client)
    retire = {"person_ids": [person_id], "at_date": "2040-01-01"}

    def post(residual: dict[str, str]) -> int:
        fields = {**retire, **residual}
        body = (
            {"start": "2026-01-01", "retire": fields}
            if path == "/api/project"
            else {"start": "2026-01-01", **fields, "n_runs": 10}
        )
        return client.post(path, json=body).status_code

    assert post({"residual_share": "0.5"}) == 200
    assert post({"residual_share": "0.5", "residual_monthly": "100"}) == 422
    assert post({"residual_share": "1.5"}) == 422


def test_the_fbar_worksheet_refuses_a_retire_field(client: TestClient) -> None:
    """`retire` belongs to /api/project; the worksheet would ignore it silently."""
    _, person_id = _seed_retirable_household(client)
    retire = {"person_ids": [person_id], "at_date": "2040-01-01"}
    resp = client.post(
        "/api/reporting/fbar", json={"start": "2026-01-01", "year": 2026, "retire": retire}
    )
    assert resp.status_code == 422


def test_retirement_needs_exactly_one_of_date_or_probability(client: TestClient) -> None:
    """Both or neither is a caller error, not a silently-picked default."""
    _, person_id = _seed_retirable_household(client)
    base = {"start": "2026-01-01", "person_ids": [person_id], "residual_monthly": "0"}
    assert client.post("/api/retirement", json=base).status_code == 400
    both = {**base, "at_date": "2040-01-01", "probability": 0.85}
    assert client.post("/api/retirement", json=both).status_code == 400


def test_retirement_barista_residual_beats_full_stop(client: TestClient) -> None:
    """A residual income makes the same date easier — the baristaFIRE claim, on the wire."""
    _, person_id = _seed_retirable_household(client)
    base = {
        "start": "2026-01-01",
        "person_ids": [person_id],
        "at_date": "2040-01-01",
        "n_runs": 100,
    }
    full = client.post("/api/retirement", json={**base, "residual_monthly": "0"}).json()
    barista = client.post("/api/retirement", json={**base, "residual_monthly": "1500"}).json()
    assert barista["achieved"] >= full["achieved"]


def test_the_monte_carlo_response_carries_the_mortality_overlay(client: TestClient) -> None:
    """Solvency and survival ride the same month grid, or the overlay cannot stack them.

    "Rich, broke or dead" needs both: how many runs are still solvent each
    month, and how likely the household is to be alive to see it.
    """
    _seed_projectable_household(client)
    data = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 32, "seed": 3}).json()
    months = len(data["months"])
    assert len(data["solvent_fraction"]) == months
    assert len(data["survival"]) == months
    assert data["survival"][0] == pytest.approx(1.0)
    assert data["survival"][-1] < data["survival"][0]
    assert all(0.0 <= v <= 1.0 for v in data["solvent_fraction"])


def test_a_milestone_targeting_an_unknown_account_is_a_422(client: TestClient) -> None:
    """A bad target_account_id is refused at save, not a KeyError halfway through the run."""
    hh_id = _seed_projectable_household(client)
    resp = client.post(
        "/api/milestones",
        json={
            "household_id": hh_id,
            "label": "Inheritance",
            "on_date": "2030-01-01",
            "params": {"type": "lump_sum_in", "amount": "50000", "target_account_id": 999},
        },
    )
    assert resp.status_code == 422
    assert "999" in resp.json()["detail"]


def test_an_account_treatment_the_regime_does_not_know_is_rejected(client: TestClient) -> None:
    """A typo'd tax_treatment must fail at the boundary, not silently tax nothing."""
    hh_id = _make_household(client)
    body = {
        "household_id": hh_id,
        "name": "Brokerage",
        "kind": "equity",
        "tax_treatment": "nl.typo",
        "manual_value": "1000.00",
    }
    resp = client.post("/api/accounts", json=body)
    assert resp.status_code == 422
    assert "nl.typo" in resp.json()["detail"]

    good = client.post("/api/accounts", json={**body, "tax_treatment": "nl.box3_investment"})
    assert good.status_code == 201
    bad_update = client.put(f"/api/accounts/{good.json()['id']}", json=body)
    assert bad_update.status_code == 422


def test_an_account_without_a_tax_treatment_names_the_field(client: TestClient) -> None:
    """The field has no default: an omitted treatment is a field error, not an empty string.

    It used to default to `""`, which no regime lists, so every client that forgot the
    field got the regime's "not one the NL regime knows: [...]" sentence about a value it
    never sent. Required means pydantic names `tax_treatment` instead.
    """
    resp = client.post(
        "/api/accounts",
        json={
            "household_id": _make_household(client),
            "name": "Brokerage",
            "kind": "equity",
            "manual_value": "1000.00",
        },
    )
    assert resp.status_code == 422
    # A pydantic field error, not the regime's sentence about a value nobody sent.
    assert [d["loc"] for d in resp.json()["detail"]] == [["body", "tax_treatment"]]


def test_import_rejects_an_account_treatment_the_regime_does_not_know(client: TestClient) -> None:
    """Import writes accounts straight to the table, so it needs the same gate as create.

    Without it a typo'd treatment could not be saved through the drawer but could be
    restored from a document — and then taxed nothing at all.
    """
    _seed_projectable_household(client)
    doc = client.get("/api/export").json()
    doc["accounts"][0]["tax_treatment"] = "nl.typo"
    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 422
    assert "nl.typo" in resp.json()["detail"]


@pytest.mark.parametrize(("kind", "value"), [("debt", "50000.00"), ("equity", "-1.00")])
def test_an_account_balance_with_the_wrong_sign_is_rejected(
    client: TestClient, kind: str, value: str
) -> None:
    """Debts are stored negative and everything else not, on create, update and import.

    The rule was checked only when seeding, so a loan entered as a positive amount
    saved, then failed Box 3 under NL and added to net worth under AT.
    """
    hh_id = _seed_projectable_household(client)
    account = {
        "household_id": hh_id,
        "name": "Loan",
        "kind": kind,
        "tax_treatment": "nl.box3_debt" if kind == "debt" else "nl.box3_investment",
        "manual_value": value,
    }
    assert client.post("/api/accounts", json=account).status_code == 422
    first = client.get("/api/accounts").json()[0]
    assert client.put(f"/api/accounts/{first['id']}", json=account).status_code == 422

    doc = client.get("/api/export").json()
    doc["accounts"][0] |= {"kind": kind, "manual_value": value}
    resp = client.post("/api/import", json=doc)
    assert resp.status_code == 422
    assert "Cash buffer" in str(resp.json()["detail"])


@_PENSION_KINDS
def test_a_pension_with_no_owner_is_rejected_even_with_an_unlock_date(
    client: TestClient, kind: str
) -> None:
    """Pension and lijfrente rights are personal, so a PENSION account needs an owner.

    Without one it counted as liquid from the first month, and with a date its payouts
    were taxed on nobody's income and on the below-AOW schedule.
    """
    hh_id = _seed_projectable_household(client)
    person_id = client.get(f"/api/people?household_id={hh_id}").json()[0]["id"]
    pension = {
        "household_id": hh_id,
        "name": "Pension pot",
        "kind": kind,
        "tax_treatment": "nl.box1_pension",
        "manual_value": "50000.00",
    }
    for body in (pension, {**pension, "liquid_from": "2057-01-01"}):
        resp = client.post("/api/accounts", json=body)
        assert resp.status_code == 422
        assert "needs an owner" in str(resp.json()["detail"])
    owned = client.post("/api/accounts", json={**pension, "owner_person_id": person_id})
    assert owned.status_code == 201


@_PENSION_KINDS
def test_a_stored_ownerless_pension_refuses_to_project(
    client: TestClient, tmp_path: Path, kind: str
) -> None:
    """A pension saved before the owner rule, in a two-person household, is a 400 naming it.

    The migration cannot guess its owner, and projected anyway its payouts were taxed on
    zero income and below AOW age.
    """
    hh_id = _seed_projectable_household(client)
    client.post(
        "/api/people", json={"household_id": hh_id, "name": "Sam", "birth_date": "1958-03-01"}
    )
    person_id = client.get(f"/api/people?household_id={hh_id}").json()[0]["id"]
    pension = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Pension pot",
            "kind": kind,
            "tax_treatment": "nl.box1_pension",
            "manual_value": "50000.00",
            "owner_person_id": person_id,
        },
    ).json()
    with make_engine(tmp_path / "test.db").begin() as connection:
        connection.execute(
            text("UPDATE account SET owner_person_id = NULL WHERE id = :id"), {"id": pension["id"]}
        )

    resp = client.post("/api/project", json={"start": "2026-01-01", "n_runs": 1})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "'Pension pot'" in detail
    assert "pick an owner in Accounts" in detail


@_PENSION_KINDS
def test_a_scenario_that_removes_a_pensions_owner_is_named_as_the_cause(
    client: TestClient, kind: str
) -> None:
    """The stored pension is owned; the scenario's patch takes the owner away.

    Sending the user to Accounts would not help, so the 400 points at the scenario.
    """
    hh_id = _seed_projectable_household(client)
    person_id = client.get(f"/api/people?household_id={hh_id}").json()[0]["id"]
    pension = client.post(
        "/api/accounts",
        json={
            "household_id": hh_id,
            "name": "Pension pot",
            "kind": kind,
            "tax_treatment": "nl.box1_pension",
            "manual_value": "50000.00",
            "owner_person_id": person_id,
        },
    ).json()
    overrides = {"accounts": {str(pension["id"]): {"owner_person_id": None}}}

    resp = client.post(
        "/api/project", json={"start": "2026-01-01", "n_runs": 1, "overrides": overrides}
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "'Pension pot'" in detail
    assert "the scenario that removes it" in detail


def test_a_contribution_with_no_target_account_is_rejected(client: TestClient) -> None:
    """A contribution moves cash into an account; with none named the money vanished."""
    hh_id = _seed_projectable_household(client)
    flow = {"household_id": hh_id, "label": "Invest", "amount_monthly": "500.00"}
    resp = client.post("/api/cash-flows", json={**flow, "kind": "contribution"})
    assert resp.status_code == 422
    assert "target_account_id" in str(resp.json()["detail"])
    assert client.post("/api/cash-flows", json={**flow, "kind": "expense"}).status_code == 201


def test_the_tax_config_of_a_country_with_no_residence_regime_is_a_404(
    client: TestClient,
) -> None:
    """The US has a tax config but no residence regime: a 404 naming it, not a 500."""
    _make_household(client)
    resp = client.get("/api/tax-config", params={"year": 2026, "country": "US"})
    assert resp.status_code == 404
    assert "US" in resp.json()["detail"]


def test_the_tax_config_endpoint_names_the_treatments_and_describes_each_field(
    client: TestClient,
) -> None:
    """The panel and the account drawer both read the country off one response.

    Without `valid_treatments` the drawer hardcodes an `nl.*` list, which is wrong the
    moment the household is Austrian; without `description` an ungrouped field has no
    label and is dropped from the panel entirely.
    """
    _make_household(client)
    for country, expected in (("NL", "nl.box3_investment"), ("AT", "at.investment_nonreporting")):
        data = client.get("/api/tax-config", params={"year": 2026, "country": country}).json()
        assert expected in data["valid_treatments"]
        assert data["valid_treatments"] == sorted(data["valid_treatments"])
        assert all(f["description"] for f in data["fields"].values())


# --- local-server hardening ---


def test_a_foreign_host_header_is_refused(client: TestClient) -> None:
    """A DNS-rebound name reaching the loopback server gets 400, not the household."""
    resp = client.get("/api/households", headers={"Host": "attacker.example"})
    assert resp.status_code == 400
    assert client.get("/api/households", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    assert client.get("/api/households", headers={"Host": "localhost:5173"}).status_code == 200


def test_a_cross_origin_write_is_refused(client: TestClient) -> None:
    """Another site's page cannot POST to the local server; the app's own origin can."""
    body = {"name": "From elsewhere"}
    foreign = client.post(
        "/api/households", json=body, headers={"Origin": "http://attacker.example"}
    )
    assert foreign.status_code == 403
    assert client.get("/api/households").json() == []
    own = client.post("/api/households", json=body, headers={"Origin": "http://testserver"})
    assert own.status_code == 201
    # Reads are not state-changing, and a request without Origin is not from a browser page.
    assert (
        client.get("/api/households", headers={"Origin": "http://attacker.example"}).status_code
        == 200
    )
    assert client.post("/api/households", json=body).status_code == 201


# --- save-time validation: a bad value is a 422 on save, never a 500 later ---


def _account_body(hh_id: int, **extra: object) -> dict[str, Any]:
    return {"household_id": hh_id, "tax_treatment": "nl.box3_investment", **extra}


@pytest.mark.parametrize(
    "extra",
    [
        {"return_assumption": 1e308},
        {"volatility_assumption": 5},
        {"expense_ratio": 5},
        {"manual_value": "1e30"},
        {"cost_basis": "1e30"},
        {"units": "1e400"},
        {"manual_value": "NaN"},
        {"units": "Infinity"},
    ],
)
def test_account_extremes_are_422(client: TestClient, extra: dict[str, Any]) -> None:
    """An absurd rate or amount is refused on save."""
    hh_id = _make_household(client)
    resp = client.post("/api/accounts", json=_account_body(hh_id, **extra))
    assert resp.status_code == 422


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_float_is_422_not_a_409(client: TestClient, literal: str) -> None:
    """NaN and inf are a validation error, not the database's NOT NULL text."""
    hh_id = _make_household(client)
    body = json.dumps(_account_body(hh_id, return_assumption=0.0)).replace(
        '"return_assumption": 0.0', f'"return_assumption": {literal}'
    )
    resp = client.post("/api/accounts", content=body, headers={"content-type": "application/json"})
    assert resp.status_code == 422


def test_cash_flow_and_price_extremes_are_422(client: TestClient) -> None:
    """Cash-flow and manual-price amounts are bounded too."""
    hh_id = _make_household(client)
    flow = {"household_id": hh_id, "amount_monthly": "1e30"}
    assert client.post("/api/cash-flows", json=flow).status_code == 422
    acc = client.post("/api/accounts", json=_account_body(hh_id)).json()["id"]
    price = {"account_id": acc, "date": "2026-01-01", "value": "1e30"}
    assert client.post("/api/price-points/manual", json=price).status_code == 422


def test_import_refuses_an_extreme_value(client: TestClient) -> None:
    """Import shares the account bounds."""
    hh_id = _make_household(client)
    doc = client.get("/api/export").json()
    client.delete(f"/api/households/{hh_id}")
    doc["accounts"] = [
        {
            "id": 1,
            "household_id": hh_id,
            "name": "x",
            "kind": "cash",
            "tax_treatment": "nl.box3_investment",
            "return_assumption": 1e308,
        }
    ]
    assert client.post("/api/import", json=doc).status_code == 422


def test_household_life_expectancy_is_bounded(client: TestClient) -> None:
    """A negative life expectancy never saves."""
    resp = client.post("/api/households", json={"life_expectancy_age": -5})
    assert resp.status_code == 422


@pytest.mark.parametrize("extra", [{"tax_residence": "ZZ"}, {"pension_age_override": "garbage"}])
def test_person_residence_and_pension_age_are_checked_on_save(
    client: TestClient, extra: dict[str, Any]
) -> None:
    """An unknown country or a malformed pension age is a 422 on save."""
    hh_id = _make_household(client)
    body = {"household_id": hh_id, "name": "A", "birth_date": "1990-01-01", **extra}
    assert client.post("/api/people", json=body).status_code == 422
    ok = {**body, "tax_residence": "NL", "pension_age_override": "67y3m"}
    assert client.post("/api/people", json=ok).status_code == 201


def test_milestone_with_an_unknown_person_is_422(client: TestClient) -> None:
    """A milestone naming a person outside its household never saves."""
    hh_id = _make_household(client)
    retire = {"type": "retire", "person_id": 999}
    body = {"household_id": hh_id, "on_date": "2030-01-01", "params": retire}
    assert client.post("/api/milestones", json=body).status_code == 422
    aged = {
        "household_id": hh_id,
        "age_person_id": 999,
        "age_years": 60,
        "params": {"type": "sell_property"},
    }
    assert client.post("/api/milestones", json=aged).status_code == 422


def test_the_api_refuses_a_rebalance_without_a_bond_account(client: TestClient) -> None:
    """Refused on save (422) and, for a scenario's added milestone, on projection (400)."""
    hh_id = client.post("/api/households", json={"name": "T"}).json()["id"]
    person = client.post(
        "/api/people", json={"household_id": hh_id, "name": "A", "birth_date": "1990-01-01"}
    ).json()["id"]
    for kind, treatment in (("cash", "nl.box3_bank"), ("equity", "nl.box3_investment")):
        account = {
            "household_id": hh_id,
            "name": kind,
            "kind": kind,
            "tax_treatment": treatment,
            "manual_value": "10000",
        }
        assert client.post("/api/accounts", json=account).status_code == 201
    milestone = {
        "household_id": hh_id,
        "on_date": "2030-01-01",
        "params": {"type": "rebalance", "equity_share": "0.6"},
    }
    saved = client.post("/api/milestones", json=milestone)
    assert saved.status_code == 422
    assert (
        saved.json()["detail"] == "a rebalance to 0.6 equity needs a bond account outside a pension"
    )
    all_in = {**milestone, "params": {"type": "rebalance", "equity_share": "1"}}
    assert client.post("/api/milestones", json=all_in).status_code == 201

    # A bond account in a lijfrente is outside the sweep, so it is no bond to rebalance into.
    lijfrente = {
        "household_id": hh_id,
        "owner_person_id": person,
        "name": "lijfrente",
        "kind": "bond",
        "tax_treatment": "nl.box1_pension",
        "manual_value": "10000",
    }
    assert client.post("/api/accounts", json=lijfrente).status_code == 201
    in_pension = client.post("/api/milestones", json=milestone)
    assert in_pension.status_code == 422
    assert in_pension.json()["detail"].endswith("needs a bond account outside a pension")

    other = client.post("/api/households", json={"name": "U"}).json()["id"]
    bond = {
        "household_id": other,
        "name": "b",
        "kind": "bond",
        "tax_treatment": "nl.box3_investment",
    }
    assert client.post("/api/accounts", json={**bond, "manual_value": "1"}).status_code == 201
    bonds_only = client.post("/api/milestones", json={**milestone, "household_id": other})
    assert bonds_only.json()["detail"] == (
        "a rebalance to 0.6 equity needs an equity account outside a pension"
    )

    added = {"added_milestones": [{"id": 0, "label": "glide", **milestone}]}
    resp = client.post("/api/project", json={"start": "2026-01-01", "overrides": added})
    assert resp.status_code == 400
    assert "bond" in resp.json()["detail"]


def test_a_rebalance_after_a_move_saves_on_the_treatments_the_move_sets(
    client: TestClient,
) -> None:
    """Save checks the account kinds only; the treatments are the projection's to judge.

    A lijfrente bond account is outside the NL sweep, but after a move to Austria that
    retags it to `at.investment` it is one the rebalance may use. Checked on the
    starting country's treatments, the save refused a plan the projection accepts.
    """
    hh_id = _make_household(client)
    person = client.post(
        "/api/people", json={"household_id": hh_id, "name": "A", "birth_date": "1990-01-01"}
    ).json()["id"]
    ids = {}
    for kind, treatment in (
        ("cash", "nl.box3_bank"),
        ("equity", "nl.box3_investment"),
        ("bond", "nl.box1_pension"),
    ):
        account = {
            "household_id": hh_id,
            "owner_person_id": person,
            "name": kind,
            "kind": kind,
            "tax_treatment": treatment,
            "manual_value": "10000",
        }
        resp = client.post("/api/accounts", json=account)
        assert resp.status_code == 201
        ids[kind] = resp.json()["id"]
    retag = {
        str(ids["cash"]): "at.bank",
        str(ids["equity"]): "at.investment",
        str(ids["bond"]): "at.investment",
    }
    move = {
        "household_id": hh_id,
        "on_date": "2030-01-01",
        "params": {"type": "change_tax_residence", "country": "AT", "retag": retag},
    }
    assert client.post("/api/milestones", json=move).status_code == 201
    glide = {
        "household_id": hh_id,
        "on_date": "2031-01-01",
        "params": {"type": "rebalance", "equity_share": "0.6"},
    }
    assert client.post("/api/milestones", json=glide).status_code == 201
    assert client.post("/api/project", json={"start": "2026-01-01"}).status_code == 200


def test_retirement_refuses_unknown_people_and_bad_probability(client: TestClient) -> None:
    """Nonsense input is a 422, not a plausible answer."""
    _, person_id = _seed_retirable_household(client)
    base = {"start": "2026-01-01", "residual_monthly": "0", "n_runs": 10}
    unknown = {**base, "person_ids": [9999], "probability": 0.85}
    assert client.post("/api/retirement", json=unknown).status_code == 422
    empty = {**base, "person_ids": [], "probability": 0.85}
    assert client.post("/api/retirement", json=empty).status_code == 422
    for p in (5, 0, 1):
        bad = {**base, "person_ids": [person_id], "probability": p}
        assert client.post("/api/retirement", json=bad).status_code == 422


def test_solve_refuses_a_probability_outside_the_open_unit_interval(client: TestClient) -> None:
    """A probability of 2 is a 422."""
    _make_household(client)
    goal = {"type": "success_at_least", "probability": 2}
    body = {"start": "2026-01-01", "knob": "monthly_spending", "goal": goal}
    assert client.post("/api/solve", json=body).status_code == 422


@pytest.mark.parametrize("at_date", ["2025-01-01", "2300-01-01"])
def test_retirement_refuses_a_date_outside_the_projection(client: TestClient, at_date: str) -> None:
    """An out-of-window date is a 400, not a clamped answer reported as converged (issue 86)."""
    _, person_id = _seed_retirable_household(client)
    resp = client.post(
        "/api/retirement",
        json={
            "start": "2026-01-01",
            "person_ids": [person_id],
            "residual_monthly": "0",
            "at_date": at_date,
            "n_runs": 10,
        },
    )
    assert resp.status_code == 400


def test_import_takes_the_write_lock_before_checking_the_target_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second writer is blocked by import's check, so two imports cannot both pass it."""
    engine = make_engine(tmp_path / "race.db")
    create_all(engine)
    doc = ImportDocument.model_validate(demo_document(date(2026, 1, 1)))
    with sessionmaker(bind=engine)() as importer, engine.connect() as other:
        # busy_timeout is per connection: 0 makes the refusal immediate.
        other.exec_driver_sql("PRAGMA busy_timeout=0")
        other.commit()
        original = importer.add

        def add_then_probe(instance: object) -> None:
            # The check has passed by now. Without the lock the file is still writable.
            with pytest.raises(OperationalError, match="locked"):
                other.exec_driver_sql("DELETE FROM household WHERE 0")
            other.rollback()
            monkeypatch.undo()
            original(instance)

        monkeypatch.setattr(importer, "add", add_then_probe)
        import_document(importer, doc)


# --- input bounds ---

_BIG_ID = 2**53  # one past what JSON.parse in the browser reads exactly


def _id_cases() -> list[tuple[str, str, dict[str, Any]]]:
    """Every id path and query parameter; `test_every_request_int_is_bounded` covers bodies."""
    cases: list[tuple[str, str, dict[str, Any]]] = []
    for path, ops in app.openapi()["paths"].items():
        for method, op in ops.items():
            for param in op.get("parameters", []):
                name = param["name"]
                if not (name == "item_id" or name.endswith("_id")):
                    continue
                if param["in"] == "path" and method in {"delete", "put"}:
                    url = path.replace(f"{{{name}}}", str(_BIG_ID))
                    body = {} if method == "delete" else {"json": _VALID_BODIES[path.split("/")[2]]}
                    cases.append((method, url, body))
                elif param["in"] == "query":
                    query = {name: _BIG_ID, **({"year": 2026} if "tax-config" in path else {})}
                    cases.append((method, path, {"params": query}))
    return cases


_VALID_BODIES: dict[str, dict[str, Any]] = {
    "households": {"name": "H"},
    "people": {"household_id": 1, "name": "Sam", "birth_date": "1990-01-01"},
    "accounts": {"household_id": 1, "name": "A", "kind": "cash", "tax_treatment": "nl.box3_bank"},
    "cash-flows": {"household_id": 1, "label": "Rent", "kind": "expense", "amount_monthly": "100"},
    "milestones": {
        "household_id": 1,
        "label": "M",
        "on_date": "2030-01-01",
        "params": {"type": "retire", "person_id": 1},
    },
    "scenarios": {"household_id": 1, "name": "S"},
    "price-points": {
        "account_id": 1,
        "date": "2026-01-01",
        "price_native": "1",
        "currency": "EUR",
        "fx_rate_to_eur": "1",
        "value_eur": "1",
        "source": "manual",
    },
}


@pytest.mark.parametrize(("method", "url", "kwargs"), _id_cases())
def test_an_id_past_2_53_is_a_422(
    client: TestClient, method: str, url: str, kwargs: dict[str, Any]
) -> None:
    """Past 2**63 SQLite cannot bind it (a 500), and past 2**53 the browser rounds it."""
    _seed_projectable_household(client)
    resp = client.request(method, url, **kwargs)
    assert resp.status_code == 422, resp.text


@pytest.mark.parametrize("section", ["accounts", "price_points", "scenarios"])
def test_import_refuses_an_id_past_2_53(client: TestClient, section: str) -> None:
    """An import file is a client too: past 2**53 a row id is a 422 with nothing written.

    2**63 - 1 fits SQLite, but then SQLite hands out random rowids to later rows.
    """
    hh_id = _seed_rich_household(client)
    doc = client.get("/api/export").json()
    doc[section][0]["id"] = 2**63 - 1
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
    assert client.post("/api/import", json=doc).status_code == 422
    assert client.get("/api/households").json() == []


def _request_models() -> list[Any]:
    """Every request body model the app serves, from `app.routes`."""
    from fastapi.routing import APIRoute  # noqa: PLC0415

    def walk(routes: list[Any]) -> Iterator[APIRoute]:
        for r in routes:
            if isinstance(r, APIRoute):
                yield r
            elif included := getattr(r, "original_router", None):  # an included APIRouter
                yield from walk(included.routes)

    models = {b.field_info.annotation for r in walk(app.routes) for b in r.dependant.body_params}
    assert len(models) > 10, "no routes found: did FastAPI change how it includes routers?"
    return sorted(models, key=str)


def _non_finite_numbers(schema: object, path: str = "", *, model_allows: bool = True) -> list[str]:
    """Paths in a pydantic core schema to a float or Decimal that would take NaN or inf.

    A model's `allow_inf_nan` config covers its own fields, not a nested model's. Values
    typed `dict[str, object]` (the scenario's assumption overrides) are not floats here:
    `ASSUMPTION_RANGES` covers them, and `test_scenarios` checks every field has one.
    """
    found: list[str] = []
    if isinstance(schema, dict):
        kind = schema.get("type")
        if kind == "model":
            model_allows = schema.get("config", {}).get("allow_inf_nan", True)
        if kind == "float" and schema.get("allow_inf_nan", model_allows):
            found.append(path)
        if kind == "decimal" and schema.get("allow_inf_nan", False):
            found.append(path)
        for key, value in schema.items():
            found += _non_finite_numbers(value, f"{path}.{key}", model_allows=model_allows)
    elif isinstance(schema, list):
        for i, value in enumerate(schema):
            found += _non_finite_numbers(value, f"{path}[{i}]", model_allows=model_allows)
    return found


def _unbounded_ints(schema: object, owner: str = "", field: str = "") -> set[str]:
    """`Model.field` for each int in a pydantic core schema without both a floor and a ceiling.

    A dict's int keys are `Model.field{key}`. Past 2**63 SQLite cannot bind an int (a
    500), past 2**53 the browser rounds it, and a year past 9999 breaks date maths.
    """
    found: set[str] = set()
    if isinstance(schema, list):
        for value in schema:
            found |= _unbounded_ints(value, owner, field)
    if not isinstance(schema, dict):
        return found
    kind = schema.get("type")
    if kind == "model":
        owner = schema["cls"].__name__
    if kind == "int" and not ({"ge", "gt"} & schema.keys() and {"le", "lt"} & schema.keys()):
        found.add(f"{owner}.{field}")
    for key, value in schema.items():
        if kind == "model-fields" and key == "fields":
            for name, sub in value.items():
                found |= _unbounded_ints(sub, owner, name)
        elif kind == "dict" and key == "keys_schema":
            found |= _unbounded_ints(value, owner, f"{field}{{key}}")
        else:
            found |= _unbounded_ints(value, owner, field)
    return found


# Unbounded in the schema, and checked where the reason says.
_INTS_CHECKED_ELSEWHERE = {
    "AssumptionsIn.state_pension_growth_months_per_decade": "check_assumption_overrides",
    "ImportDocument.version": "the import refuses any version but 1 and 2",
    "ScenarioOverrides.tax{key}": "a tax year: check_tax_overrides resolves any year",
    "ScenarioOverrides.accounts{key}": "an id: checked against the plan's rows",
    "ScenarioOverrides.cash_flows{key}": "an id: checked against the plan's rows",
    "ChangeTaxResidence.retag{key}": "an id: checked against the household at save",
    "Milestone.age_years": (
        "loose so an old export imports; MilestoneIn bounds a save, the engine refuses a year"
        " outside the calendar"
    ),
    "BuyProperty.term_months": "MilestoneIn bounds it at save, so a stored row reads back",
}


@pytest.mark.parametrize("model", _request_models(), ids=lambda m: m.__name__)
def test_every_request_int_is_bounded(model: type[Any]) -> None:
    """An id such as `account_id: int` took 2**63 and answered 500; an age of 10**12 saved."""
    unchecked = _unbounded_ints(model.__pydantic_core_schema__) - _INTS_CHECKED_ELSEWHERE.keys()
    assert unchecked == set()


def test_every_path_and_query_int_is_bounded() -> None:
    """`/api/tax-config?year=10**12` answered 200 with a config for no real year."""
    unbounded = [
        f"{method} {path} {param['name']}"
        for path, ops in app.openapi()["paths"].items()
        for method, op in ops.items()
        for param in op.get("parameters", [])
        for schema in param["schema"].get("anyOf", [param["schema"]])
        if schema.get("type") == "integer" and not ("minimum" in schema and "maximum" in schema)
    ]
    assert unbounded == []


type Write = tuple[str, dict[str, Any]]


def _refused_writes(
    hh_id: int, person_id: int, cash_id: int, equity_id: int
) -> dict[str, list[Write]]:
    """Each case's writes: every one but the last saves, and the last is refused."""
    retire = {"type": "retire", "person_id": person_id}
    buy = {"type": "buy_property", "price": "300000", "mortgage": "200000", "annual_rate": "0.04"}
    on = {"household_id": hh_id, "label": "m", "on_date": "2027-01-01"}
    age = {"household_id": hh_id, "label": "m", "age_person_id": person_id, "params": retire}

    def move(retag: dict[int, str], country: str = "AT") -> dict[str, Any]:
        return {"type": "change_tax_residence", "country": country, "retag": retag}

    def added(*milestones: dict[str, Any], accounts: dict[int, Any] | None = None) -> Write:
        overrides: dict[str, Any] = {
            "added_milestones": [{"id": -i, **m} for i, m in enumerate(milestones, 1)]
        }
        if accounts:
            overrides["accounts"] = accounts
        return ("/api/scenarios", {"household_id": hh_id, "overrides": overrides})

    to_at = {**on, "params": move({cash_id: "at.bank", equity_id: "at.investment"})}
    back = {**on, "on_date": "2035-01-01", "params": move({}, "NL")}
    rebalance = {**on, "params": {"type": "rebalance", "equity_share": "0.6"}}
    cases: dict[str, Write | list[Write]] = {
        "age-1e12": ("/api/milestones", {**age, "age_years": 10**12}),
        "age-10000": ("/api/milestones", {**age, "age_years": 10_000}),
        "age-negative": ("/api/milestones", {**age, "age_years": -1}),
        "term-0": ("/api/milestones", {**on, "params": {**buy, "term_months": 0}}),
        "term-1e12": ("/api/milestones", {**on, "params": {**buy, "term_months": 10**12}}),
        "retag-unknown-account": ("/api/milestones", {**on, "params": move({999: "at.bank"})}),
        "retag-unknown-treatment": (
            "/api/milestones",
            {**on, "params": move({cash_id: "at.nonsense", equity_id: "at.investment"})},
        ),
        "move-leaves-an-account-untagged": (
            "/api/milestones",
            {**on, "params": move({cash_id: "at.bank"})},
        ),
        "scenario-unknown-account": (
            "/api/scenarios",
            {"household_id": hh_id, "overrides": {"accounts": {"999": {}}}},
        ),
        "scenario-unknown-cash-flow": (
            "/api/scenarios",
            {"household_id": hh_id, "overrides": {"cash_flows": {"999": {}}}},
        ),
        "added-age-1e12": added({**age, "age_years": 10**12}),
        "added-term-0": added({**on, "params": {**buy, "term_months": 0}}),
        "added-retag-unknown-account": added({**on, "params": move({999: "at.bank"})}),
        "added-without-an-id": (
            "/api/scenarios",
            {"household_id": hh_id, "overrides": {"added_milestones": [age | {"age_years": 60}]}},
        ),
        "apply-account-id-2-63": (
            "/api/import/actual/apply",
            {"updates": [{"account_id": 2**63, "manual_value": "1"}]},
        ),
        # A return trip is checked against the treatments its first leg set.
        "return-trip-unretagged": [("/api/milestones", to_at), ("/api/milestones", back)],
        "scenario-added-return-unretagged": added(to_at, back),
        "pension-retag-without-an-owner": (
            "/api/milestones",
            {**on, "params": move({cash_id: "at.bank", equity_id: "at.pension"})},
        ),
        "override-kind-not-a-string": added(rebalance, accounts={equity_id: {"kind": []}}),
        "override-treatment-not-a-string": added(
            to_at, accounts={equity_id: {"tax_treatment": []}}
        ),
        # All equity, so the rebalance needs no bond side and only the number is wrong.
        "override-treatment-a-number": added(
            {**rebalance, "params": {"type": "rebalance", "equity_share": "1"}},
            accounts={equity_id: {"tax_treatment": 5}},
        ),
        "override-kind-nonsense": added(to_at, accounts={equity_id: {"kind": "nonsense"}}),
    }
    return {k: v if isinstance(v, list) else [v] for k, v in cases.items()}


@pytest.mark.parametrize("case", list(_refused_writes(1, 1, 1, 2)))
def test_a_write_no_projection_could_run_is_a_422(client: TestClient, case: str) -> None:
    """Each once saved with a 201 and then made every projection a 400 or a 500."""
    hh_id = _seed_projectable_household(client)
    person_id = client.get("/api/people").json()[0]["id"]
    cash_id, equity_id = (a["id"] for a in client.get("/api/accounts").json())
    *saved, (url, body) = _refused_writes(hh_id, person_id, cash_id, equity_id)[case]
    for before_url, before in saved:
        assert client.post(before_url, json=before).status_code == 201
    resp = client.post(url, json=body)
    assert resp.status_code == 422, resp.text
    assert client.post("/api/project", json={"start": "2026-01-01"}).status_code == 200


def test_a_complete_move_and_an_added_milestone_still_save(client: TestClient) -> None:
    """The control for the refusals above: the same writes, valid, save and project."""
    hh_id = _seed_projectable_household(client)
    person_id = client.get("/api/people").json()[0]["id"]
    cash_id, equity_id = (a["id"] for a in client.get("/api/accounts").json())
    retag = {cash_id: "at.bank", equity_id: "at.investment"}
    params = {"type": "change_tax_residence", "country": "AT", "retag": retag}
    move = {"household_id": hh_id, "label": "move", "on_date": "2030-01-01", "params": params}
    retire = {"type": "retire", "person_id": person_id}
    added = {"id": 0, "household_id": hh_id, "label": "stop", "age_person_id": person_id}
    overrides = {"added_milestones": [added | {"age_years": 60, "params": retire}]}
    scenario = client.post("/api/scenarios", json={"household_id": hh_id, "overrides": overrides})
    assert scenario.status_code == 201, scenario.text
    assert client.post("/api/milestones", json=move).status_code == 201
    plan = {"start": "2026-01-01", "scenario_id": scenario.json()["id"]}
    assert client.post("/api/project", json=plan).status_code == 200
    # A return trip that retags back, and an edit of the first leg, both still save.
    home = {cash_id: "nl.box3_bank", equity_id: "nl.box3_investment"}
    back = {**move, "on_date": "2035-01-01", "params": {**params, "country": "NL", "retag": home}}
    assert client.post("/api/milestones", json=back).status_code == 201
    first_id = client.get("/api/milestones").json()[0]["id"]
    edited = client.put(f"/api/milestones/{first_id}", json={**move, "label": "moving"})
    assert edited.status_code == 200, edited.text
    # The edit replaces the stored row in the check: an emptied retag is refused.
    emptied = {**move, "params": {**params, "retag": {}}}
    assert client.put(f"/api/milestones/{first_id}", json=emptied).status_code == 422
    assert client.post("/api/project", json=plan).status_code == 200


@pytest.mark.parametrize("via", ["added-move-retags-a-pension-bond", "kind-override"])
def test_a_scenario_rebalance_counts_the_scenarios_own_changes(
    client: TestClient, via: str
) -> None:
    """The bond side may come from the scenario itself: its own move or an account override."""
    hh_id = _seed_projectable_household(client)
    person_id = client.get("/api/people").json()[0]["id"]
    cash_id, equity_id = (a["id"] for a in client.get("/api/accounts").json())
    bond = {"household_id": hh_id, "name": "Bonds", "manual_value": "5000.00"}
    if via == "kind-override":
        bond |= {"kind": "equity", "tax_treatment": "nl.box3_investment"}
    else:
        bond |= {"kind": "bond", "tax_treatment": "nl.box1_pension"}
        bond |= {"owner_person_id": person_id, "liquid_from": "2026-01-01"}
    bond_id = client.post("/api/accounts", json=bond).json()["id"]

    def milestone(i: int, on: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"id": -i, "household_id": hh_id, "label": f"m{i}", "on_date": on, "params": params}

    rebalance = milestone(2, "2031-01-01", {"type": "rebalance", "equity_share": "0.6"})
    overrides: dict[str, Any] = {"added_milestones": [rebalance]}
    if via == "kind-override":
        overrides["accounts"] = {bond_id: {"kind": "bond"}}
    else:
        retag = {cash_id: "at.bank", equity_id: "at.investment", bond_id: "at.investment"}
        move = {"type": "change_tax_residence", "country": "AT", "retag": retag}
        overrides["added_milestones"] = [milestone(1, "2030-01-01", move), rebalance]
    resp = client.post("/api/scenarios", json={"household_id": hh_id, "overrides": overrides})
    assert resp.status_code == 201, resp.text
    plan = {"start": "2026-01-01", "scenario_id": resp.json()["id"]}
    projected = client.post("/api/project", json=plan)
    assert projected.status_code == 200, projected.text


@pytest.mark.parametrize("via", ["live-overrides", "scenario", "import"])
def test_an_age_past_the_calendar_never_reaches_date_maths(client: TestClient, via: str) -> None:
    """An age of 10**12 overflowed `date()`, a 500, on every way a milestone gets in."""
    hh_id = _seed_projectable_household(client)
    person_id = client.get("/api/people").json()[0]["id"]
    milestone = {
        "id": 0,
        "household_id": hh_id,
        "label": "far",
        "age_person_id": person_id,
        "age_years": 10**12,
        "params": {"type": "retire", "person_id": person_id},
    }
    plan: dict[str, Any] = {"start": "2026-01-01"}
    if via == "live-overrides":
        plan["overrides"] = {"added_milestones": [milestone]}
    elif via == "scenario":
        body = {"household_id": hh_id, "overrides": {"added_milestones": [milestone]}}
        assert client.post("/api/scenarios", json=body).status_code == 422
        return
    else:
        # Import stays loose so an older export loads; the projection names the milestone.
        doc = client.get("/api/export").json()
        doc["milestones"] = [{**milestone, "id": 1}]
        assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
        assert client.post("/api/import", json=doc).status_code == 201
    resp = client.post("/api/project", json=plan)
    assert resp.status_code == 400, resp.text
    assert "'far' fires at age" in resp.json()["detail"]


def _mutating_request(  # noqa: PLR0911 -- one return per case
    client: TestClient, case: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, dict[str, Any]]:
    """Seed what `case` needs and return its request: (method, url, kwargs)."""
    hh_id = _seed_projectable_household(client)
    person_id = client.get("/api/people").json()[0]["id"]
    cash_id = client.get("/api/accounts").json()[0]["id"]
    flow = {"household_id": hh_id, "label": "Rent", "kind": "expense", "amount_monthly": "900"}
    retire = {"type": "retire", "person_id": person_id}
    milestone = {"household_id": hh_id, "label": "m", "on_date": "2030-01-01", "params": retire}
    point = {"account_id": cash_id, "date": "2026-01-01", "price_native": "1", "currency": "EUR"}
    point |= {"fx_rate_to_eur": "1", "value_eur": "1", "source": "manual"}
    bodies: dict[str, dict[str, Any]] = {
        "households": {"name": "Other"},
        "people": {"household_id": hh_id, "name": "Sam", "birth_date": "1990-01-01"},
        "accounts": {**_VALID_BODIES["accounts"], "household_id": hh_id},
        "cash-flows": flow,
        "milestones": milestone,
        "scenarios": {"household_id": hh_id, "name": "s"},
        "price-points": point,
    }
    table, _, verb = case.partition(":")
    if verb == "create":
        return "post", f"/api/{table}", {"json": bodies[table]}
    if verb in {"update", "delete"}:
        row_id = client.post(f"/api/{table}", json=bodies[table]).json()["id"]
        # A changed field, or the ORM writes nothing.
        field = {"cash-flows": "label", "milestones": "label", "price-points": "value_eur"}
        changed = {**bodies[table], field.get(table, "name"): "2"}
        kwargs = {"json": changed} if verb == "update" else {}
        return ("put" if verb == "update" else "delete"), f"/api/{table}/{row_id}", kwargs
    if case == "actual-apply":
        update = {"account_id": cash_id, "manual_value": "1"}
        return "post", "/api/import/actual/apply", {"json": {"updates": [update]}}
    if case == "manual-price":
        body = {"account_id": cash_id, "date": "2026-02-01", "value": "1"}
        return "post", "/api/price-points/manual", {"json": body}
    if case == "refresh-prices":
        fund = {**bodies["accounts"], "name": "VT", "kind": "equity", "isin": "VT"}
        fund |= {"tax_treatment": "nl.box3_investment", "price_source": "stooq", "units": "2"}
        assert client.post("/api/accounts", json=fund).status_code == 201
        quote = '{"chart":{"result":[{"meta":{"currency":"EUR","symbol":"VT",'
        quote += '"regularMarketPrice":98.90,"regularMarketTime":1784836800}}],"error":null}}'
        monkeypatch.setattr(prices, "http_get", lambda _url: quote)
        return "post", "/api/refresh-prices", {}
    if case == "delete-all":
        return "delete", f"/api/households/{hh_id}/all", {}
    if case == "import":
        doc = client.get("/api/export").json()
        assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
        return "post", "/api/import", {"json": doc}
    raise AssertionError(case)


_MUTATING = [
    f"{table}:{verb}"
    for table in (
        "households",
        "people",
        "accounts",
        "cash-flows",
        "milestones",
        "scenarios",
        "price-points",
    )
    for verb in ("create", "update", "delete")
] + ["actual-apply", "manual-price", "refresh-prices", "delete-all", "import"]


@pytest.mark.parametrize("case", _MUTATING)
def test_every_write_takes_the_lock_before_it_reads(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """No transaction reads and then writes.

    The session's BEGIN is deferred, so a transaction that reads first holds a snapshot,
    and once another request commits, the write fails at once with "database is locked".
    Two scenarios the client saves at once did. Read-only transactions are fine.
    """
    method, url, kwargs = _mutating_request(client, case, monkeypatch)
    late_writes: list[str] = []
    state = {"read": False, "wrote": False}

    def watch(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        verb = statement.lstrip().split(" ", 1)[0].upper()
        if verb == "BEGIN":
            state.update(read=False, wrote=False)
        elif verb == "SELECT" and not state["wrote"]:
            state["read"] = True
        elif verb in {"INSERT", "UPDATE", "DELETE"}:
            if state["read"] and not state["wrote"]:
                late_writes.append(statement.strip()[:80])
            state["wrote"] = True

    # On the class: every engine, and only the request's runs while it is listening.
    event.listen(Engine, "before_cursor_execute", watch)
    try:
        resp = client.request(method, url, **kwargs)
    finally:
        event.remove(Engine, "before_cursor_execute", watch)
    assert resp.status_code < 400, resp.text
    assert late_writes == []


def test_a_missing_row_is_named_in_plain_words(client: TestClient) -> None:
    """The 404 names the table in words, not the ORM class."""
    resp = client.delete("/api/cash-flows/12345")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "cash flow 12345 not found"


@pytest.mark.parametrize("model", _request_models(), ids=lambda m: m.__name__)
def test_no_request_model_takes_nan_or_inf(model: type[Any]) -> None:
    """A NaN floor read as "every run fails" with a 200; any non-finite number is a 422."""
    assert _non_finite_numbers(model.__pydantic_core_schema__) == []


@pytest.mark.parametrize(
    "body",
    [
        {"start": "0001-01-01"},
        {"start": "9999-01-01"},
        {
            "start": "2026-01-01",
            "assumptions": {"state_pension_growth_months_per_decade": 999999999},
        },
        {"start": "2026-01-01", "assumptions": {"state_pension_growth_months_per_decade": -1}},
        {"start": "2026-01-01", "min_end_net_worth": float("nan")},
    ],
    ids=[
        "start-year-1",
        "start-year-9999",
        "pension-growth-huge",
        "pension-growth-negative",
        "nan-floor",
    ],
)
def test_an_out_of_range_plan_is_a_422(client: TestClient, body: dict[str, Any]) -> None:
    """Year 1 projected 25 000 months in seconds; a huge pension drift crashed date maths."""
    _seed_projectable_household(client)
    resp = client.post(
        "/api/project",
        content=json.dumps({"n_runs": 1, **body}),
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 422, resp.text


def test_a_quote_symbol_past_32_characters_is_refused_on_save_only(client: TestClient) -> None:
    """The symbol goes into the quote URL; an ISIN is 12 characters, a ticker fewer.

    An export from before the bound still imports: it may be the only copy.
    """
    hh_id = _seed_rich_household(client)
    body = {**_VALID_BODIES["accounts"], "household_id": hh_id, "isin": "X" * 33}
    assert client.post("/api/accounts", json=body).status_code == 422
    doc = client.get("/api/export").json()
    doc["accounts"][0]["isin"] = "X" * 33
    assert client.delete(f"/api/households/{hh_id}/all").status_code == 204
    assert client.post("/api/import", json=doc).status_code == 201
