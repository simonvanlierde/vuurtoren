"""The browser build's demo household: a fictional export document that keeps its story.

`demo.json` is an export document (the import format), written for `DEMO_YEAR`: two fiscal
partners who buy a house, stop working at 54 and 52, and live off their investments until
AOW. Its dates are absolute, so a copy read as-is would age: the people get older, and the
house purchase eventually falls before the projection start, which the engine refuses.
`demo_document` moves every date by the whole years between `DEMO_YEAR` and today, so
each year's visitor sees the same plan from the same ages.

AOW and the werkgeverspensioen are household-owned flows, so a `Retire` milestone does not
stop them: it stops only the income flows its person owns that first paid before its month.
The engine splits an unowned income flow equally between the partners. Each starts on its
person's AOW date, which `demo_document` recomputes through the tax regime after the
shift: the AOW age grows with the year it is reached, so whole years alone would drift
from it.
"""

import json
from datetime import date
from importlib.resources import files
from typing import Any

from vuurtoren.domain import Assumptions
from vuurtoren.tax.registry import regime_for

DEMO_YEAR = 2026
"""The year `demo.json`'s dates are written for."""

# Every date field the export format carries, at any depth (scenario overrides included).
_DATE_KEYS = frozenset({"birth_date", "start_date", "end_date", "on_date", "liquid_from", "date"})

# Cash-flow id -> person id, for the flows that start on that person's state pension date.
AOW_FLOWS = {5: 1, 6: 2, 7: 1}


def demo_document(today: date) -> dict[str, Any]:
    """The demo export document with every date moved by `today.year - DEMO_YEAR` years."""
    doc = json.loads(files("vuurtoren").joinpath("demo.json").read_text(encoding="utf-8"))
    doc = _shift(doc, today.year - DEMO_YEAR)
    for flow in doc["cash_flows"]:
        if flow["id"] in AOW_FLOWS:
            flow["start_date"] = state_pension_date(doc, AOW_FLOWS[flow["id"]]).isoformat()
    return doc


def state_pension_date(doc: dict[str, Any], person_id: int) -> date:
    """A person's state pension date, as the engine derives it at the default growth."""
    person = next(p for p in doc["people"] if p["id"] == person_id)
    return regime_for(doc["household"]["tax_country"]).state_pension_date(
        date.fromisoformat(person["birth_date"]),
        sex=person["sex"],
        growth=Assumptions().state_pension_growth_months_per_decade,
    )


def _shift(node: Any, years: int) -> Any:  # noqa: ANN401  (walks arbitrary JSON)
    if isinstance(node, dict):
        return {
            k: date.fromisoformat(v).replace(year=int(v[:4]) + years).isoformat()
            if k in _DATE_KEYS and isinstance(v, str)
            else _shift(v, years)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_shift(v, years) for v in node]
    return node
