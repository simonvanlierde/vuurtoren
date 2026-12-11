"""The browser build's demo household, projected natively.

The e2e-pyodide suite reads the same `demo_household.expected.json` and checks that the
browser build shows this FI month, so the two builds are held to one number.
"""

import json
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from vuurtoren.api import app
from vuurtoren.api.deps import get_session
from vuurtoren.db import create_all, make_engine
from vuurtoren.demo import DEMO_YEAR, demo_document

if TYPE_CHECKING:
    from collections.abc import Iterator

EXPECTED = json.loads((Path(__file__).parent / "demo_household.expected.json").read_text())
TODAY = date.fromisoformat(EXPECTED["today"])


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """A TestClient on an empty temp database, which import requires."""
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


def test_the_fixture_today_is_in_the_demo_year() -> None:
    """The e2e spec moves the fixture's day into the current year.

    That lands on this test's projection only when the fixture is in the demo year.
    """
    assert TODAY.year == DEMO_YEAR


@pytest.mark.parametrize("years", [0, 1, 3, 6, 10])
def test_the_demo_retires_and_draws_down_in_any_year(client: TestClient, years: int) -> None:
    """Shifted and projected `years` later, the demo tells the same story a year on."""
    today = TODAY.replace(year=TODAY.year + years)
    imported = client.post("/api/import", json=demo_document(today))
    assert imported.status_code == 201, imported.text
    assert len(client.get("/api/scenarios").json()) >= 2
    assert client.get("/api/meta").json()["example_data"] is True

    for scenario in client.get("/api/scenarios").json():
        body = {"start": today.isoformat(), "scenario_id": scenario["id"]}
        assert client.post("/api/project", json=body).json()["cash_shortfall"] == [None]

    plan = client.post("/api/project", json={"start": today.isoformat()}).json()
    fi_year, fi_month = map(int, EXPECTED["fi_month"].split("-"))
    assert plan["fire"]["fi_dates"][0] == date(fi_year + years, fi_month, 1).isoformat()
    # In start-date euros, as the e2e reads the chart: retirement spends the pot down.
    real = [v / f for v, f in zip(plan["net_worth"][0], plan["inflation_factor"], strict=True)]
    assert real[-1] < max(real)
