"""The model limits `/api/meta` lists for each country, as the Plan shows them."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from vuurtoren.api import app, get_session
from vuurtoren.db import create_all, make_engine

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """A TestClient on a temp SQLite file, so the real database is never touched."""
    engine = make_engine(tmp_path / "test.db")
    create_all(engine)
    session_factory = sessionmaker(bind=engine)

    def _session() -> Iterator[object]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _limits(client: TestClient, *, country: str, us_person: bool = False) -> list[str]:
    hh = client.post("/api/households", json={"name": "T", "tax_country": country}).json()
    if us_person:
        client.post(
            "/api/people",
            json={
                "household_id": hh["id"],
                "name": "Sam",
                "birth_date": "1990-01-01",
                "us_person": True,
                "us_filing_status": "single",
            },
        )
    return [lim["en"] for lim in client.get("/api/meta").json()["limitations"]]


def test_the_dutch_list_opens_with_aow_and_names_each_gap(client: TestClient) -> None:
    """AOW comes first: leaving it out moves the FI date more than any other gap."""
    limits = _limits(client, country="NL")
    assert limits[0].startswith("AOW is not added for you.")
    for phrase in (
        "lijfrente premium",
        "1 January",
        "home you live in",
        "Nabestaandenpensioen",
    ):
        assert sum(phrase in lim for lim in limits) == 1, phrase
    assert any(
        lim.startswith("Box 3 from 2028") and "werkelijk rendement (WWR)" in lim for lim in limits
    )
    # AOW has its own line now, so the payout-tax line no longer repeats it.
    assert not any("AOW counts only" in lim for lim in limits)


def test_the_austrian_list_names_the_untaxed_pension(client: TestClient) -> None:
    """No Austrian line may claim a wage tariff the projection never applies."""
    limits = _limits(client, country="AT")
    assert any("at.pension" in lim for lim in limits)
    assert not any("tariff is modelled" in lim for lim in limits)


def test_a_us_person_sees_the_earned_income_limit(client: TestClient) -> None:
    """Every income flow is § 911 earned income to the overlay, pensions included."""
    limits = _limits(client, country="NL", us_person=True)
    assert any("§ 911" in lim and "pension" in lim for lim in limits)
