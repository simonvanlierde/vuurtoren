"""Caller-side scenario application.

A `Scenario` is a sparse typed diff against the baseline. Only its `tax` group is read
by `engine.project`, as `tax_overrides`; every other group is applied *here*, when
building the `PlanInput` the engine runs. `apply_scenario` does that and hands back the
applied plan plus the `tax` group, so the engine's interface cannot be handed a group it
would ignore.

Nothing is mutated in place: the baseline plan, its rows and the shared defaults are
untouched, so two scenarios projected back-to-back cannot leak into each other.
"""

import dataclasses
from decimal import Decimal

from pydantic import BaseModel

from vuurtoren.domain import (
    Account,
    Assumptions,
    CashFlow,
    Milestone,
    PlanInput,
    Scenario,
    TaxOverrides,
    needs_owner,
    pension_label,
)
from vuurtoren.tax.registry import check_treatments


def _patch_model[M: BaseModel](model: M, patch: dict[str, object]) -> M:
    """A validated copy of a frozen model with `patch` applied over its fields.

    Revalidates from a dump so a bad value (or the wrong type) fails here, at the API
    boundary, rather than 30 years into a projection. Unknown fields are rejected rather
    than silently dropped — a typo must not become a no-op.
    """
    cls = type(model)
    unknown = set(patch) - set(cls.model_fields)
    if unknown:
        msg = f"unknown {cls.__name__} override field(s): {sorted(unknown)}"
        raise ValueError(msg)
    return cls.model_validate(model.model_dump() | patch)


def _check_ids(known: set[int], patches: dict[int, dict[str, object]], group: str) -> None:
    """Fail on an override aimed at a row that is not in the plan.

    Shared by `accounts` and `cash_flows` so the two cannot drift into disagreeing about
    what an unknown id does. The patching itself stays per-group: `_patch_model` is
    generic over the model, but `Account` and `CashFlow` have no common id-bearing base
    to write one loop against, and inventing one to restructure six entities would cost
    far more than four lines of repetition.
    """
    unknown = set(patches) - known
    if unknown:
        msg = f"{group} override references unknown id(s): {sorted(unknown)}"
        raise ValueError(msg)


def _unowned(a: Account) -> bool:
    return needs_owner(a.kind, a.tax_treatment) and a.owner_person_id is None


def _apply_accounts(
    accounts: list[Account], patches: dict[int, dict[str, object]], tax_country: str
) -> list[Account]:
    _check_ids({a.id for a in accounts}, patches, "accounts")
    patched = [_patch_model(a, patches[a.id]) if a.id in patches else a for a in accounts]
    for before, after in zip(accounts, patched, strict=True):
        # The engine refuses an ownerless pension too, but would send the user to Accounts,
        # where this one still has its owner.
        if _unowned(after) and not _unowned(before):
            msg = (
                f"{pension_label(after.name, after.kind, after.tax_treatment)} has no owner: "
                "pick an owner in Accounts, or in the scenario that removes it"
            )
            raise ValueError(msg)
    # Every account, not only the patched ones: a scenario that changes `tax_country`
    # leaves the untouched accounts on the old country's keys.
    check_treatments(patched, tax_country)
    return patched


def _apply_cash_flows(
    flows: list[CashFlow], patches: dict[int, dict[str, object]]
) -> list[CashFlow]:
    _check_ids({f.id for f in flows}, patches, "cash_flows")
    return [_patch_model(f, patches[f.id]) if f.id in patches else f for f in flows]


ASSUMPTION_RANGES: dict[str, tuple[float, float]] = {
    "inflation": (-0.5, 1.0),
    "swr": (0.001, 1.0),
    "coast_return": (-0.99, 1.0),
    "house_appreciation": (-0.99, 1.0),
    "usd_to_eur": (0.01, 100.0),
    "guardrail_band": (0.0, 1.0),
    "guardrail_cut": (0.0, 1.0),
    "state_pension_growth_months_per_decade": (0, 24),
    "coast_target_age": (0, 130),
    "cash_buffer_months": (0, 1200),
    "cash_buffer_deadband": (1, 100),
    "cash_buffer_fixed": (0, 1e13),
}
"""Inclusive bounds on every numeric `Assumptions` field (`test_scenarios` checks none is
missing). Wide on purpose: they exist to stop an absurd value (1e308) overflowing the
engine, not to second-guess a plan."""


def check_assumption_overrides(patch: dict[str, object]) -> None:
    """Refuse an unknown field, an out-of-range rate, or a value `Assumptions` refuses.

    The ranges are `ASSUMPTION_RANGES`; `Assumptions.__post_init__` refuses an unknown choice.
    """
    unknown = set(patch) - {f.name for f in dataclasses.fields(Assumptions)}
    if unknown:
        msg = f"unknown assumptions override field(s): {sorted(unknown)}"
        raise ValueError(msg)
    defaults = Assumptions()
    for name, (lo, hi) in ASSUMPTION_RANGES.items():
        if name not in patch:
            continue
        value = float(_coerce(name, getattr(defaults, name), patch[name]))  # ty: ignore[invalid-argument-type]
        # `not lo <= v <= hi` also refuses NaN, which compares false to everything.
        if not lo <= value <= hi:
            msg = f"{name} must be between {lo} and {hi}, got {patch[name]}"
            raise ValueError(msg)
    # Building the patched dataclass runs its own checks, so a choice no projection
    # accepts (`pension_draw: "never"`) is refused here, at save or import, not on every run.
    _apply_patch(defaults, patch)


def _apply_assumptions(assumptions: Assumptions, patch: dict[str, object]) -> Assumptions:
    check_assumption_overrides(patch)
    return _apply_patch(assumptions, patch)


def _apply_patch(assumptions: Assumptions, patch: dict[str, object]) -> Assumptions:
    # Assumptions is a plain dataclass of float/int/bool/str/Decimal; the override group
    # arrives untyped from JSON. Coerce each value to the field's existing type so
    # the engine's float arithmetic never meets a Decimal.
    #
    # Via `str` for a Decimal target: `Decimal(0.86)` reads the float's binary expansion
    # and yields 0.8599999999999999866773237045... — the exact loss of precision
    # invariant #4 exists to prevent, on a field (`usd_to_eur`) that translates every US
    # figure in the projection.
    coerced = {k: _coerce(k, getattr(assumptions, k), v) for k, v in patch.items()}
    return dataclasses.replace(assumptions, **coerced)


def _coerce(name: str, current: object, value: object) -> object:
    """Cast override `name` to the type the assumption already holds. See `_apply_patch`.

    A bool takes only a real bool: `bool("false")` is True, so casting would invert it.
    """
    target = type(current)
    if target is bool:
        if not isinstance(value, bool):
            msg = f"{name} must be true or false, got {value!r}"
            raise ValueError(msg)
        return value
    try:
        return target(str(value)) if target is Decimal else target(value)
    except (ValueError, TypeError, ArithmeticError) as exc:
        msg = f"{name} must be a {target.__name__}, got {value!r}"
        raise ValueError(msg) from exc


def apply_scenario(plan: PlanInput, scenario: Scenario) -> tuple[PlanInput, TaxOverrides]:
    """Apply a scenario's v1 override groups to `plan`.

    Returns `(applied_plan, tax_overrides)`. Hand both straight to `engine.project`
    (`tax_overrides=`): the engine reads the `tax` group itself.

    Raises `ValueError` (a 4xx at the API boundary) for an unknown override id or an
    unknown/ill-typed field — never a silent no-op.
    """
    o = scenario.overrides
    household = _patch_model(plan.household, o.household) if o.household else plan.household
    applied = PlanInput(
        household=household,
        people=plan.people,
        accounts=_apply_accounts(plan.accounts, o.accounts, household.tax_country),
        cash_flows=_apply_cash_flows(plan.cash_flows, o.cash_flows),
        milestones=plan.milestones + [Milestone.model_validate(m) for m in o.added_milestones],
        start=plan.start,
        assumptions=(
            _apply_assumptions(plan.assumptions, o.assumptions)
            if o.assumptions
            else plan.assumptions
        ),
    )
    return applied, o.tax
