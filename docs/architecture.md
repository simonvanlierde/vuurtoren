# How Vuurtoren works

Vuurtoren runs the same Python application in two places: a local server and a Pyodide browser worker.
The React interface calls the FastAPI routes in both builds.

```mermaid
flowchart LR
    UI[React interface] --> API[FastAPI routes]
    API --> DB[SQLite household]
    API --> Engine[Projection and solvers]
    Engine --> Tax[Residence tax regime and citizenship overlays]
    Tax --> Params[Dated YAML parameters]
```

The server stores SQLite on disk. The browser worker stores it in memory; export JSON keeps a plan between visits.
Only the server refreshes live prices. The browser downloads Python's compiled packages from jsDelivr and everything else, the Python runtime included, from the site.
The browser client queues requests because the worker runs Python on one thread.

`domain.py` holds the engine input and has no storage dependencies.
`tables.py` maps SQLite rows to those values, and Alembic upgrades stored schemas.
The engine handles monthly balances and returns without knowing the household's country.
The residence regime and citizenship overlays calculate tax using the dated parameter files.

[CONTRIBUTING.md](../CONTRIBUTING.md#architectural-invariants) defines the architecture rules and numeric boundaries.
[Tax coverage](tax-coverage.md) lists model limits and the source years of the shipped figures.

## A request, end to end

A Plan view calls `useProjection` (`frontend/src/lib/api.ts`), which posts to
`/api/project`; in the browser build `frontend/src/pyodide/client.ts` queues the same
request for the worker instead of the network. `api/compute.py` hands the body to
`api/deps.planned`, which reads the household from SQLite into a `PlanInput` and, when a
scenario is named, applies its overrides with `scenarios.apply_scenario`. Every override
group but `tax` changes the plan there; the tax figures travel on as `tax_overrides`.
`engine.run.project` opens the run, checks every account's treatment against the
residence regime (`tax.registry.check_treatments`), then walks the months. Each December
it charges the year through `HouseholdTax.close_year`. The finished `Projection` is
serialised back as arrays of shape `(n_runs, n_months)`, even for one run.
A refusal from the engine or a scenario is a `ValueError`, which `api/deps.plan_errors_as_400`
answers as a 400.

The order of the monthly steps is load-bearing and is written down once, in the
docstring of `engine.run.project`. Read it there before adding a step.

The solvers (`solve.py`, `/api/solve`, `/api/retirement`, `/api/sensitivity`) are
repeated projections: they rebuild the `PlanInput` and call `project` again, and never
reach inside the engine. Monte Carlo is the same projection with more runs and another
returns provider from `returns.py`. The MCP server (`mcp_server.py`) calls the same
FastAPI app in-process, read-only.

## Where things live

Each module's docstring holds its contract; this table says which one to open.

| Question | Start at |
| --- | --- |
| Loop order, the run's setup and its refusals | `engine/run.py` (`project`, `_open_run`) |
| A month's steps: flows, guardrail, growth, housing, cash sweep | `engine/month.py` |
| Milestone scheduling, firing, a move abroad | `engine/milestones.py` |
| The December close, cost basis, withdrawal tax | `engine/tax_year.py` |
| The country seam the engine holds | `tax/regime.py` (residence), `tax/overlay.py` (citizenship) |
| Which country code means which rules | `tax/registry.py`, the only module outside `tax/nl/` that may import it |
| Cross-year tax state (the US credit bank and PFIC pool, the WWR loss carry) | `tax/household.py` |
| Tax figures and their provenance | `tax/<cc>/parameters.yaml`, schema in `tax/<cc>/config.py` |
| Filing checks that disagree with the tax rules on purpose | `reporting/__init__.py`, `reporting/fbar.py` |
| Scenario overrides | `scenarios.py` |
| The browser build's two shims (schema, threadpool) | `frontend/src/pyodide/boot.py` |
| Request queueing in the browser | `frontend/src/pyodide/client.ts` |

`reporting/` and `tax/` answer different questions about the same account. Taxing a
share of a joint account is not reporting an interest in it, and the filing forms name
their own exchange rate. Do not route one through the other.
