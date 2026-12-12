"""The committed OpenAPI schema matches the app, so the generated frontend types do too.

`frontend/src/lib/api.gen.ts` is generated from `frontend/src/lib/openapi.json`; a vitest
test checks that step. This one checks the step before it. On failure, run
`pnpm -C frontend run gen:api` and commit both files.
"""

import runpy
from pathlib import Path

import pytest
from pydantic import BaseModel, PastDate

from vuurtoren import domain
from vuurtoren.api import schemas

_ROOT = Path(__file__).resolve().parent.parent


def test_the_committed_openapi_schema_is_current() -> None:
    """A changed request or response model without a re-run of gen:api fails here."""
    schema_text = runpy.run_path(str(_ROOT / "scripts" / "dump_openapi.py"))["schema_text"]
    committed = (_ROOT / "frontend" / "src" / "lib" / "openapi.json").read_text(encoding="utf-8")
    assert committed == schema_text(), "stale: run `pnpm -C frontend run gen:api`"


# Where a write model is stricter than the stored row on purpose.
_NARROWED = {
    ("PersonIn", "birth_date"): PastDate,
    ("MilestoneIn", "age_years"): schemas.MilestoneAge | None,
}


@pytest.mark.parametrize(
    ("api_model", "domain_model"),
    [
        (schemas.HouseholdIn, domain.Household),
        (schemas.PersonIn, domain.Person),
        (schemas.AccountIn, domain.Account),
        (schemas.CashFlowIn, domain.CashFlow),
        (schemas.MilestoneIn, domain.Milestone),
        (schemas.ScenarioIn, domain.Scenario),
    ],
)
def test_write_models_match_the_domain(
    api_model: type[BaseModel], domain_model: type[BaseModel]
) -> None:
    """Each `*In` model has the domain type's fields, less `id`, with the same types.

    A field added on one side only is either unsavable or never read back.
    """
    api_fields = api_model.model_fields
    domain_fields = {k: v for k, v in domain_model.model_fields.items() if k != "id"}
    assert api_fields.keys() == domain_fields.keys()
    for name, field in api_fields.items():
        expected = _NARROWED.get((api_model.__name__, name), domain_fields[name].annotation)
        assert field.annotation == expected, name
