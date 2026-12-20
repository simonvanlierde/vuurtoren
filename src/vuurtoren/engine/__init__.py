"""The projection engine.

One code path: the deterministic projection is the Monte Carlo run with n_runs=1 and a
constant returns provider. Every balance is an array of shape (n_runs,).

`run` holds the loop `project` walks; each month's steps live in `month` (flows, growth,
housing, the cash sweep), `milestones` (step 4) and `tax_year` (the December close and the
withdrawal tax), all reading and writing the run state in `state`. `metrics` derives the
FIRE figures from the finished run, and `calendar` holds the month arithmetic.
"""

from vuurtoren.engine.calendar import (
    closing_year,
    flow_active,
    pays_before,
    projection_months,
    year_close_indices,
)
from vuurtoren.engine.metrics import FireMetrics
from vuurtoren.engine.milestones import flow_amounts_after
from vuurtoren.engine.run import Projection, monthly_inflation_rate, project

__all__ = [
    "FireMetrics",
    "Projection",
    "closing_year",
    "flow_active",
    "flow_amounts_after",
    "monthly_inflation_rate",
    "pays_before",
    "project",
    "projection_months",
    "year_close_indices",
]
