"""Tests for the MCP tool functions, called in-process against a seeded temp database."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from sqlalchemy.orm import sessionmaker

from vuurtoren import mcp_server
from vuurtoren.api import compute
from vuurtoren.api.deps import _engine
from vuurtoren.api.schemas import AssumptionsIn
from vuurtoren.db import alembic_config, make_engine
from vuurtoren.seed import EXAMPLE_HOUSEHOLD_PATH, load_household_spec, seed_household
from vuurtoren.solve import FireBy, Knob, SolveResult

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from vuurtoren.domain import PlanInput

START = "2026-01-01"
BASE_FI, NO_GROWTH_FI, NO_GROWTH_DELTA = "2041-06-01", "2053-03-01", 141


@pytest.fixture(autouse=True)
def seeded_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Point the app's default database at a seeded temp file, as the server would see it."""
    monkeypatch.setenv("VUURTOREN_DB", str(tmp_path / "mcp.db"))
    _engine.cache_clear()
    with sessionmaker(bind=_engine())() as session:
        seed_household(session, load_household_spec(EXAMPLE_HOUSEHOLD_PATH))
        session.commit()
    yield
    _engine.cache_clear()


def test_read_tools_return_the_seeded_household() -> None:
    """Each read tool answers with the rows the seed wrote."""
    assert len(mcp_server.get_households()) == 1
    assert mcp_server.get_people()
    assert mcp_server.get_accounts()
    assert isinstance(mcp_server.get_cash_flows(), list)
    assert isinstance(mcp_server.get_milestones(), list)
    assert mcp_server.get_scenarios()


def test_tax_config_reads_the_household_country() -> None:
    """Without a country the household's own is used; an unknown one is a tool error."""
    assert mcp_server.get_tax_config(2026)["fields"]
    with pytest.raises(ToolError, match="XX"):
        mcp_server.get_tax_config(2026, country="XX")


def test_project_inflation_override_moves_the_fi_date() -> None:
    """Higher inflation changes the answer; the headline numbers come back, not matrices."""
    baseline = mcp_server.project(start=START)
    high = mcp_server.project(start=START, inflation=0.06)
    assert baseline["fi_date"] != high["fi_date"]
    assert "net_worth" not in baseline


def test_project_equity_return_override_moves_end_net_worth() -> None:
    """An equity return override reaches the equity accounts."""
    baseline = mcp_server.project(start=START)
    low = mcp_server.project(start=START, equity_return=0.01)
    assert low["end_net_worth"] < baseline["end_net_worth"]


def test_project_rejects_a_bad_scenario() -> None:
    """An API error surfaces as the tool error carrying its detail."""
    with pytest.raises(ToolError, match="not found"):
        mcp_server.project(start=START, scenario_id=999)


def _save_scenario(name: str, overrides: dict[str, object]) -> int:
    with TestClient(mcp_server.app) as client:
        household_id = client.get("/api/households").json()[0]["id"]
        response = client.post(
            "/api/scenarios",
            json={"household_id": household_id, "name": name, "overrides": overrides},
        )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _no_equity_growth() -> int:
    with TestClient(mcp_server.app) as client:
        equity = next(a for a in client.get("/api/accounts").json() if a["kind"] == "equity")
    return _save_scenario(
        "No equity growth", {"accounts": {str(equity["id"]): {"return_assumption": "0"}}}
    )


def test_compare_scenarios_uses_one_start_and_reports_fi_delta() -> None:
    """Compare the base plan to a saved change in the example household."""
    scenario_id = _no_equity_growth()
    result = mcp_server.compare_scenarios(scenario_id, start=date.fromisoformat(START))
    baseline = mcp_server.project(start=START)
    scenario = mcp_server.project(start=START, scenario_id=scenario_id)
    assert result["start"] == START
    assert result["baseline"]["fi_date"] == baseline["fi_date"]
    assert result["scenario"]["fi_date"] == scenario["fi_date"]
    assert result["scenario"]["cash_shortfall"] == scenario["cash_shortfall"]
    # Pinned for the example household, so a wrong month formula cannot agree with itself.
    assert (baseline["fi_date"], scenario["fi_date"]) == (BASE_FI, NO_GROWTH_FI)
    assert result["fi_months_delta"] == NO_GROWTH_DELTA


def test_compare_scenarios_passes_both_ids_and_the_assumptions() -> None:
    """A saved baseline and shared assumptions reach both runs."""
    scenario_id = _no_equity_growth()
    other_id = _save_scenario("High SWR", {"assumptions": {"swr": "0.06"}})
    result = mcp_server.compare_scenarios(
        scenario_id,
        baseline_scenario_id=other_id,
        start=date.fromisoformat(START),
        assumptions=AssumptionsIn(inflation=0.04),
    )
    baseline = mcp_server.project(start=START, scenario_id=other_id, inflation=0.04)
    scenario = mcp_server.project(start=START, scenario_id=scenario_id, inflation=0.04)
    assert result["baseline"]["scenario_id"] == other_id
    assert result["baseline"]["fi_date"] == baseline["fi_date"]
    assert result["scenario"]["fi_date"] == scenario["fi_date"]
    assert baseline["fi_date"] != mcp_server.project(start=START, inflation=0.04)["fi_date"]
    assert (
        scenario["fi_date"] != mcp_server.project(start=START, scenario_id=scenario_id)["fi_date"]
    )


def test_compare_scenarios_has_no_delta_when_fi_is_never_reached() -> None:
    """A run that never reaches FI gives a null delta, not a number."""
    scenario_id = _no_equity_growth()
    result = mcp_server.compare_scenarios(
        scenario_id, start=date.fromisoformat(START), assumptions=AssumptionsIn(swr=0.001)
    )
    assert result["scenario"]["fi_date"] is None
    assert result["fi_months_delta"] is None


@pytest.mark.parametrize(("inflation", "reason"), [(float("nan"), "finite"), (1e308, "between")])
def test_compare_scenarios_refuses_an_absurd_rate_with_a_reason(
    inflation: float, reason: str
) -> None:
    """NaN or an overflowing rate would wreck every balance; the tool says why instead."""
    call = mcp_server.mcp.call_tool(
        "compare_scenarios",
        {"scenario_id": 1, "start": START, "assumptions": {"inflation": inflation}},
    )
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(call)
    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert reason in str(excinfo.value)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
@pytest.mark.parametrize("arg", ["inflation", "swr", "house_appreciation", "equity_return"])
def test_project_refuses_a_non_finite_rate_with_a_reason(arg: str, value: float) -> None:
    """NaN crashed the JSON encoder inside the tool, which the client saw with no reason."""
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(mcp_server.mcp.call_tool("project", {"start": START, arg: value}))
    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert "finite" in str(excinfo.value)


def test_solve_fi_target_matches_the_app() -> None:
    """A monthly spending target uses the same model and convergence flag as the app."""
    result = mcp_server.solve_fi_target(2045, start=date.fromisoformat(START))
    with TestClient(mcp_server.app) as client:
        expected = client.post(
            "/api/solve",
            json={
                "start": START,
                "knob": "monthly_spending",
                "goal": {"type": "fire_by", "year": 2045},
            },
        )
    assert expected.status_code == 200, expected.text
    amounts = expected.json()
    assert result.converged
    assert amounts["converged"]
    # Spending is reported to the cent.
    assert result.solved_monthly == pytest.approx(amounts["solved_monthly"], rel=0, abs=0.01)
    unreachable = mcp_server.solve_fi_target(2025, start=date.fromisoformat(START))
    assert not unreachable.converged
    assert unreachable.solved_monthly is None


@pytest.mark.parametrize("knob", ["monthly_spending", "monthly_contributions"])
def test_solve_fi_target_passes_the_knob_and_scenario(
    knob: Literal["monthly_spending", "monthly_contributions"], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The knob and the saved scenario both reach the solver."""
    scenario_id = _save_scenario("Higher SWR", {"assumptions": {"swr": "0.05"}})
    calls: list[tuple[str, float, FireBy]] = []

    def recorder(plan: PlanInput, used: Knob, goal: FireBy, **_: object) -> SolveResult:
        calls.append((used, plan.assumptions.swr, goal))
        return SolveResult(used, Decimal(1000), Decimal(1234), 2040.0, converged=True)

    # The route imports `solve` by name; `matches_the_app` runs the real one.
    monkeypatch.setattr(compute, "solve", recorder)
    start = date.fromisoformat(START)
    result = mcp_server.solve_fi_target(2040, knob=knob, scenario_id=scenario_id, start=start)
    base = mcp_server.solve_fi_target(2040, knob=knob, start=start)
    assert calls == [(knob, 0.05, FireBy(2040)), (knob, 0.04, FireBy(2040))]
    assert result.solved_monthly == base.solved_monthly == 1234


def test_explain_tax_returns_dated_sources() -> None:
    """The tax steps carry the provenance that the assistant needs to cite."""
    result = mcp_server.explain_tax(2030, start=date.fromisoformat(START))
    assert result.year == 2030
    step = next(
        step
        for calculation in result.calculations
        for step in calculation.steps
        if step.rule == "Box 3-belasting"
    )
    assert all(p.source.startswith("https://") and p.verified_on for p in step.parameters.values())
    assert step.parameters
    with pytest.raises(ToolError, match="December"):
        mcp_server.explain_tax(2025, start=date.fromisoformat(START))


def test_explain_tax_applies_the_scenario() -> None:
    """A saved tax override shows up in the explained parameters."""
    scenario_id = _save_scenario("Box 3 at 40%", {"tax": {"NL": {"2030": {"wwr_rate": "0.40"}}}})
    result = mcp_server.explain_tax(2030, scenario_id=scenario_id, start=date.fromisoformat(START))
    rates = [
        p.value
        for calculation in result.calculations
        for step in calculation.steps
        for name, p in step.parameters.items()
        if name == "wwr_rate"
    ]
    assert rates
    assert all(float(r) == 0.40 for r in rates)


def test_the_server_registers_read_tools_only() -> None:
    """Exactly the reviewed read tools: a new tool fails here until someone adds it on purpose.

    A prefix denylist let any `import_x` or `run_x` through.
    """
    tools = mcp_server.mcp._tool_manager.list_tools()  # noqa: SLF001
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)
    names = {t.name for t in tools}
    assert names == {
        "compare_scenarios",
        "explain_tax",
        "get_households",
        "get_people",
        "get_accounts",
        "get_cash_flows",
        "get_milestones",
        "get_scenarios",
        "get_tax_config",
        "project",
        "solve_fi_target",
    }


def test_project_starts_this_local_month_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default start is the first of the local month, as the UI's.

    UTC was still the previous month for an hour or two after midnight on the 1st in
    Amsterdam.
    """

    class _March1(date):
        @classmethod
        def today(cls) -> _March1:
            return cls(2026, 3, 1)

    monkeypatch.setattr(mcp_server, "date", _March1, raising=False)
    assert mcp_server.project()["start"].startswith("2026-03")


def test_a_server_crash_reaches_the_client_as_a_tool_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 500 with a plain-text body is still a ToolError, not a re-raised exception."""
    broken = FastAPI()

    @broken.get("/api/households")
    def _crash() -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(mcp_server, "app", broken)
    with pytest.raises(ToolError, match="Internal Server Error"):
        mcp_server.get_households()


def test_a_locked_database_is_not_called_unmigrated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a missing alembic_version table means never migrated; other errors say what failed."""

    def _locked(*_args: object, **_kwargs: object) -> sqlite3.Connection:
        msg = "database is locked"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(mcp_server.sqlite3, "connect", _locked)
    with pytest.raises(ToolError, match="database is locked"):
        mcp_server.get_households()


def test_an_api_error_reaches_the_client_with_its_detail() -> None:
    """A refused request reads as the API's reason, not the SDK's masked crash text."""
    call = mcp_server.mcp.call_tool("get_tax_config", {"year": 2026, "country": "ZZ"})
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(call)
    assert not isinstance(excinfo.value, UnexpectedToolError)
    assert "ZZ" in str(excinfo.value)


def test_a_missing_database_is_not_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server refuses to start a database; opening the app is what creates one."""
    missing = tmp_path / "absent.db"
    monkeypatch.setenv("VUURTOREN_DB", str(missing))
    _engine.cache_clear()
    with pytest.raises(ToolError, match="no vuurtoren database"):
        mcp_server.get_households()
    assert not missing.exists()


def test_an_older_database_is_not_upgraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A database behind the script head stays at its revision, so v0.1.x can still open it."""
    old = tmp_path / "old.db"
    older = "7723b1f65327"  # the head v0.1.0 shipped
    engine = make_engine(old)
    config = alembic_config()
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, older)
    engine.dispose()
    monkeypatch.setenv("VUURTOREN_DB", str(old))
    _engine.cache_clear()
    with pytest.raises(ToolError, match="older vuurtoren"):
        mcp_server.get_households()
    with sqlite3.connect(old) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [(older,)]
