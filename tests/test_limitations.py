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


def _limits(client: TestClient, *, country: str, us_person: bool = False) -> list[dict[str, str]]:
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
    return client.get("/api/meta").json()["limitations"]


def _direction(limits: list[dict[str, str]], phrase: str) -> str:
    """The direction of the one limit whose English text holds `phrase`.

    `understates` means the plan reads better than reality, `overstates` worse.
    """
    (match,) = [lim for lim in limits if phrase in lim["en"]]
    return match["direction"]


def test_the_dutch_list_opens_with_aow_and_names_each_gap(client: TestClient) -> None:
    """AOW comes first: leaving it out moves the FI date more than any other gap."""
    limits = _limits(client, country="NL")
    assert limits[0]["en"].startswith("AOW is not added for you.")
    # A forgotten AOW leaves income out, so the plan reads worse than it is.
    expected = {
        "AOW is not added": "overstates",
        "lijfrente premium": "overstates",
        "1 January": "either",
        "home you live in": "either",
        "Nabestaandenpensioen": "understates",
        "werkelijk rendement (WWR)": "either",
    }
    for phrase, direction in expected.items():
        assert _direction(limits, phrase) == direction, phrase
    assert any(lim["en"].startswith("Box 3 from 2028") for lim in limits)
    # AOW has its own line now, so the payout-tax line no longer repeats it.
    assert not any("AOW counts only" in lim["en"] for lim in limits)


def test_the_austrian_list_names_what_the_pension_tax_leaves_out(client: TestClient) -> None:
    """Pension payouts are taxed now; the list names each gap left in that tax.

    No Austrian line may claim a wage tariff the projection never applies, nor say a
    pension goes untaxed.
    """
    limits = _limits(client, country="AT")
    assert _direction(limits, "Pensionistenabsetzbetrag") == "either"
    assert _direction(limits, "before 2021") == "either"
    assert _direction(limits, "two kinds of pension") == "understates"
    assert _direction(limits, "12 instalments") == "understates"
    assert not any("not taxed" in lim["en"] and "ension" in lim["en"] for lim in limits)
    assert _direction(limits, "take-home pay") == "either"
    assert _direction(limits, "§ 27 Abs 8") == "understates"
    assert not any("tariff is modelled" in lim["en"] for lim in limits)


def test_a_us_person_sees_the_earned_income_limit(client: TestClient) -> None:
    """Every income flow is § 911 earned income to the overlay, pensions included."""
    limits = _limits(client, country="NL", us_person=True)
    assert _direction(limits, "Every income flow counts as earned income") == "understates"


def test_a_us_person_sees_that_the_exclusion_is_not_a_choice(client: TestClient) -> None:
    """Without a residence wage tax to credit, the exclusion cannot be compared with the credit."""
    limits = _limits(client, country="NL", us_person=True)
    assert _direction(limits, "wage tax") == "overstates"
    assert _direction(limits, "Income with no owner") == "understates"
    assert not any("spouse" in lim["en"] for lim in limits)
