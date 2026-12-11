"""The FI/FIRE figures read off a finished projection."""

from dataclasses import dataclass
from datetime import date

import numpy as np

from vuurtoren.domain import AccountKind, CashFlowKind, PlanInput
from vuurtoren.engine.calendar import flow_active


@dataclass(frozen=True)
class FireMetrics:
    """The FI/FIRE figures derived from a finished projection."""

    fire_number: float
    fi_dates: list[date | None]
    """Per run, the month FI is first reached — None if this run never gets there.

    Plural and per-run deliberately: with n_runs > 1 there is no single FI date, and
    reporting run 0's as the household's would hide the spread the Monte Carlo exists
    to show.
    """
    coast_fire_dates: list[date | None]
    """Per run, the month today's capital would coast to FI unaided. See `fi_dates`."""
    savings_rate: float
    fire_usable: np.ndarray
    """Capital that can actually fund retirement, shape (n_runs, n_months)."""
    net_swr: float
    """Gross SWR minus the Box 3 drag on a pure investment portfolio in the FI year — the
    honest "4% after Box 3". Isolated from bank/debt/mortgage, which the
    question excludes; forfaitair pre-2028, WWR after. The FI year (not year 0) so the drag
    is on the retirement-sized pot, not a still-accumulating one below the allowance.
    Equals `swr` when the plan holds no Box 3 investments."""


def _first_hit(mask: np.ndarray, months: list[date]) -> list[date | None]:
    """Per run, the month where `mask` first holds — None where it never does.

    `argmax` on a boolean row returns 0 both for "first column" and for "no True at
    all", so the `any` result is what distinguishes them.
    """
    ever = mask.any(axis=1)
    first = mask.argmax(axis=1)
    return [months[int(i)] if hit else None for i, hit in zip(first, ever, strict=True)]


def _fire_metrics(
    plan: PlanInput,
    months: list[date],
    balances_history: dict[int, np.ndarray],
    components: dict[str, np.ndarray],
    n_runs: int,
    investment_drag: np.ndarray,
    year_index: dict[int, int],
    price_level: np.ndarray,
) -> FireMetrics:
    n_months = len(months)
    usable = components["liquid_investments"] + components["cash"]

    # Pension counts only once it has unlocked: the classic bug in this class of tool.
    for account in plan.accounts:
        if account.kind is not AccountKind.PENSION or account.id is None:
            continue
        unlocked = np.array(
            [
                1.0 if account.liquid_from is None or m >= account.liquid_from else 0.0
                for m in months
            ]
        )
        usable = usable + balances_history[account.id] * unlocked

    # Only flows active at the projection start: the FIRE number and savings rate are
    # point-in-time figures, and a flow that already ended (or has not started yet)
    # would distort them for the whole projection.
    active = [f for f in plan.cash_flows if flow_active(f, plan.start)]
    monthly_expenses = sum(
        float(f.amount_monthly) for f in active if f.kind is CashFlowKind.EXPENSE
    )
    monthly_income = sum(float(f.amount_monthly) for f in active if f.kind is CashFlowKind.INCOME)
    monthly_saved = monthly_income - monthly_expenses
    fire_number = monthly_expenses * 12 / plan.assumptions.swr
    savings_rate = monthly_saved / monthly_income if monthly_income > 0 else 0.0

    fi_dates: list[date | None] = [None] * n_runs
    coast_dates: list[date | None] = [None] * n_runs
    if fire_number > 0:
        # The FIRE number is in `plan.start` euros and `usable` is nominal, so the pot is
        # deflated to the same euros first. Compared nominally, more inflation would reach
        # FI sooner: it inflates the pot and leaves the target where it was.
        real_usable = usable / price_level
        # An expense that is not inflation-linked stays flat in nominal euros, so in
        # start-year euros its share of the target shrinks with the price level.
        unlinked = sum(
            float(f.amount_monthly)
            for f in active
            if f.kind is CashFlowKind.EXPENSE and not f.inflation_linked
        )
        real_target = fire_number - unlinked * 12 / plan.assumptions.swr * (1 - 1 / price_level)
        fi_dates = _first_hit(real_usable >= real_target, months)
        # The coasting runway ends at the coast target age, not at life expectancy:
        # capital that only reaches the FIRE number by compounding to age 95 is not
        # "stop saving today and still retire on time". Anchored to the youngest
        # person, the same convention the horizon uses; from the target month on the
        # factor is 1 and coasting degenerates into plain FI.
        birth = max(p.birth_date for p in plan.people)
        target = date(birth.year + plan.assumptions.coast_target_age, birth.month, 1)
        target_idx = (target.year - months[0].year) * 12 + (target.month - months[0].month)
        years_left = np.maximum(0, target_idx - np.arange(n_months)) / 12
        # `coast_return` is nominal, so the real growth to the target date nets out the
        # inflation over the same years — the same price level the pot was deflated by.
        coast_factor = (
            (1.0 + plan.assumptions.coast_return) / (1.0 + plan.assumptions.inflation)
        ) ** years_left
        # Coasting is judged against the target as it stands at the coast target month.
        coast_month = np.clip(np.maximum(np.arange(n_months), target_idx), 0, n_months - 1)
        coast_dates = _first_hit(real_usable * coast_factor >= real_target[coast_month], months)

    # Net SWR = gross SWR minus the Box 3 drag on the *retirement* portfolio, i.e. the drag
    # in the year FI is reached (run 0's, or the last year if FI never comes). Year 0's drag
    # would read ~0 while the pot still sits under the Box 3 allowance — true today but not
    # the honest "4% after Box 3" for a pot that will be taxed once it is large enough.
    fi = fi_dates[0]
    drag_year = year_index[fi.year] if fi is not None and fi.year in year_index else -1
    net_swr = plan.assumptions.swr - float(np.mean(investment_drag[:, drag_year]))

    return FireMetrics(
        fire_number=fire_number,
        fi_dates=fi_dates,
        coast_fire_dates=coast_dates,
        savings_rate=savings_rate,
        fire_usable=usable,
        net_swr=net_swr,
    )
