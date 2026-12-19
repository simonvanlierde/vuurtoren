# Contributing to Vuurtoren

How to work on the code: the gates every commit passes, the architectural invariants, and
the conventions that are easy to get wrong.

## Questions and scope

Each kind of issue has a form: a bug, a feature request, an accessibility problem, or a
comparison of Box 3 or AOW with an official calculation. There is no discussion board, so
a question the docs leave open is a bug in the docs. Before proposing a feature, read the
[decision log](docs/decisions.md): it lists what the project chose not to build, and why.

## The gates

Both must exit 0 before every commit. CI (`.github/workflows/ci.yml`) runs the same
commands in one job. The Playwright suites run after them on main, on a manual run, on a
pull request labelled `e2e`, and on a pull request that touches the browser surface (`index.html`,
`vite.config.ts`, the frontend's package and lock files, the Playwright configs and suites,
`src/pyodide/`, `build_browser_assets.mjs`, `smoke_server.py`, `ci.yml`); other pull requests run
`tsc -b` in their place.

```bash
# Python (the mcp extra, or ty cannot resolve mcp_server.py's imports)
uv sync --extra mcp
uv run ruff format --check . && uv run ruff check . && uv run ty check && uv run pytest

# Frontend
pnpm -C frontend install
pnpm -C frontend run check && pnpm -C frontend test && pnpm -C frontend build
```

Playwright serves on `E2E_PORT` (default 8123) and the next two ports; give each worktree its
own, and set `E2E_REUSE=1` to reuse a server already there. `VUURTOREN_PORT` (default 8000)
moves `uv run vuurtoren` and the `/api` proxy of `pnpm -C frontend dev`.

`uv run ruff format .` and `pnpm -C frontend fix` write the fixes; the gate uses
`ruff format --check` so it reports unformatted code instead of rewriting your tree.

The frontend's API types are generated, and `lib/api.ts` names them: every route declares
a response model, so none needs a hand-written type. After changing a request or response
model in `api/schemas.py` or `domain.py`, run `pnpm -C frontend run gen:api` and commit the
two files it writes (`frontend/src/lib/openapi.json` and `api.gen.ts`); a test in each gate
fails while either is stale. A field's docstring becomes its description in the schema.

On a pull request, CI's "API breaking changes" job runs
[oasdiff](https://github.com/oasdiff/oasdiff) `breaking` on the base branch's
`openapi.json` against the pull request's, and fails on an error-level change: a removed
route or response field, a request field that became required, a changed field type. The only
client is this frontend, which changes in the same pull request, so a break can be
intended. Then add the `api-break` label to the pull request and say in it what breaks:
the job still lists every break but no longer fails, so check that list for one you did
not mean. Removing the label makes it fail again. `ExportDocument` is the exception: users keep
export files, so a change that breaks old exports needs a new export `version` and an
upgrade on import, not a label.

`ty` is [Astral's type checker](https://github.com/astral-sh/ty). Its suppression comment
is `# ty: ignore[rule]`, not mypy's `# type: ignore[rule]`, which `ty` ignores. Ruff runs
`select = ["ALL"]`: five rules are ignored globally in `pyproject.toml`, and every other
exception is an inline `# noqa: RULE  # reason`. Fix a finding rather than suppress it,
and if you do suppress one, say why on the same line.

Code style is what ruff, ty and biome enforce. There is no separate style guide.

Install the git hooks to run the gates on the files you touch:

```bash
uv tool install prek   # a drop-in pre-commit replacement, once per machine
prek install
```

Mutation testing is not a gate. `just mutation` runs mutmut over the modules `only_mutate`
lists in `[tool.mutmut]` (the Dutch tax code, `tax/registry.py`, the engine package,
`tax/household.py`, `returns.py` and `solve.py`; over an hour with eight workers, most of
it engine mutants that survive the whole suite) and lists functions with more surviving mutants than
`tests/mutation-baseline.txt` records. Narrow it with mutant globs while you work:
`just mutation 'vuurtoren.engine.month*'`. A new survivor is a change the tests cannot
see: add the test that kills it, or, if the mutant changes nothing a caller can observe,
run `just mutation-baseline` to accept it. `just mutation-diff` runs only the functions your
branch changed and fails above the baseline; a pull request that touches a mutated module
gets that run in CI as an advisory check, not a required one. A function missing from the
baseline counts as zero survivors, so when you widen `only_mutate`, run the new modules
(`just mutation 'vuurtoren.<module>*'`) and add their counts to the baseline in the same
pull request; `just mutation-baseline` rewrites the whole file, so use it only after a
full run. Keep the paths in `.github/workflows/mutation.yml` in step with `only_mutate`.

## What to test

Every change comes with a test that fails without it: a feature with the behaviour it adds,
a bug fix with its repro, written through the same entry point before the code changes. A
docs-only change needs none.

Put tax calculations and engine behavior in pytest. Use Vitest for frontend logic and
Playwright for behavior that depends on the browser, such as navigation, keyboard controls
or worker startup. Use the fictional example household or a small fixture.

## The social card

`frontend/public/og.png` is the link-preview image. `just og-card` rebuilds it: it imports
the browser demo's household (`src/vuurtoren/demo.json`) into an empty server, reads the
Plan's series and FI date from the running app into `docs/og-card.html`, and renders that page with Playwright's Chromium. Rerun it after a
change to the demo household or the tax figures.

## Benchmarks

`tests/benchmarks/` holds [CodSpeed](https://codspeed.io) benchmarks for the projection
engine, its solvers, and Box 3. Under a plain `uv run pytest` they run
once as ordinary tests. `.github/workflows/codspeed.yml` runs them under CodSpeed's CPU
simulation on every push to main and on each ready pull request that touches `src/`, the
benchmarks or their inputs (the list is in the workflow), and reports regressions on the PR.
To run them locally with the CodSpeed CLI:

```bash
codspeed run --mode simulation -- uv run pytest tests/benchmarks --codspeed
```

## Layout

```text
core/             Rust crate (PyO3 extension), built and checked by core.yml
src/vuurtoren/
  domain.py       frozen value objects — the projection engine's only input
  tables.py       SQLAlchemy 2.0 storage, mapped to domain objects
  db.py           SQLite engine (WAL, foreign keys) and migration to head
  migrations/     Alembic revisions, shipped in the wheel
  seed.py         loads a household from TOML
  mortgage.py     annuity maths (country-neutral)
  mortality.py    Dutch life table: the survival half of the projection
  engine/         month-by-month projection, FIRE metrics
    run.py        `project`: opens the run and walks the months
    month.py      monthly steps: flows, growth, housing, the cash sweep
    milestones.py milestone scheduling and firing
    tax_year.py   December tax close, cost basis, withdrawal tax
    state.py      the run's mutable state
    metrics.py    FIRE metrics from a finished run
    calendar.py   month arithmetic
  returns.py      monthly-return providers: fixed, Gaussian, bootstrap, backtest
  returns_data.py historical global-equity returns for the bootstrap and backtest
  sweep.py        holds the cash account inside its buffer; sells to raise a shortfall
  prices.py       fetches quotes and exchange rates
  scenarios.py    applies scenario overrides before a projection
  solve.py        solves for the input that hits a goal
  api/            the FastAPI app, one module per route group
  reporting/      read-only reports (US FBAR filing check)
  imports/        readers for other apps' exports (Actual Budget, Sure)
  mcp_server.py   MCP server that reads your plan through the API (`mcp` extra)
  tax/
    regime.py     the TaxRegime protocol — the residence-country seam
    overlay.py    the citizenship seam, for a US person living elsewhere
    registry.py   which regime, overlay and explanation each country code means
    household.py  one residence regime plus any citizenship overlays
    config.py     tax-parameter schema and per-scenario resolution
    explanation.py records one year's tax as rules, figures and sources (NL only)
    parameters.py loads each country's parameters.yaml
    nl/           Dutch rules and figures, behind the protocol
    at/           Austrian rules and figures, behind the protocol
    us/           US federal rules, applied as a citizenship overlay
```

## Architectural invariants

These keep the engine correct and portable. Breaking one is a correctness or portability
bug, not a matter of style, and tests in `tests/test_golden.py` enforce several of them.
Code comments cite them by number.

1. **The engine knows no country.** No module in `engine/` imports from `tax/nl/`, and all
   tax goes through the `TaxRegime` protocol. An AST test walks every module outside `tax/nl/`
   (relative imports included) and fails the build otherwise; the country registry in
   `tax/registry.py` is its one allowed exception, so the seam modules `tax/regime.py`
   and `tax/overlay.py` are proven free of Dutch law. `tax/config.py` (schema and resolution)
   and `mortgage.py` (annuity maths) are country-neutral and fine to import; `tax/nl/`
   holds only Dutch figures and rules.
2. **Three classifications on an `Account`, one reader each.** `kind` is the account's
   economic nature, the same in every country (`CASH|EQUITY|BOND|REAL_ESTATE|PENSION|DEBT`),
   and is for the engine. `tax_treatment` is scoped to the country of residence
   (`"nl.box3_investment"`, `"at.investment"`) and is for the regime. `overlay_treatment`
   is scoped to a citizenship (`"us.non_pfic"`) and is for a `CitizenshipOverlay`. The
   engine never branches on a treatment string to decide what it means, the regime never
   branches on `kind`, and the two treatment namespaces never read each other: a US
   overlay reading an `nl.*` key is the coupling the split exists to prevent.
3. **No tax rate is ever written inline.** Every figure comes from a tax-config field that
   carries its `Provenance`: a `status`, a source URL, and the date it was verified. A
   field without provenance fails a test. Rates the government has not fixed yet are
   `provisional`, and the future WWR assumption's are `proposed`. Any figure can be overridden per
   scenario, so "what if Box 3 goes to 40%?" is a scenario, not a code change.
4. **Money never round-trips through a float.** Use `Money` (integer eurocents, 2dp) for
   balances and amounts, and `ExactDecimal` (stored as text) for FX rates, unit prices and
   fractional unit counts. Never use `Numeric` or `Float` for money: SQLite turns those into a C
   double. Plain model assumptions (returns, volatility, expense ratios) are `float` columns
   on purpose. Do not swap `ExactDecimal` for `Money` either: `Money` rounds to 2dp and would
   destroy an FX rate like `0.923456`. Use `Decimal` at every boundary; `float64` numpy
   lives inside the engine only.
5. **`domain.py` imports nothing from SQLAlchemy, `db.py`, or the rest of the project.** It
   is the engine's only input, and portability depends on it staying pure.
6. **The engine is `(n_runs,)` numpy arrays throughout**, and the deterministic projection
   is `n_runs=1`. There is no scalar code path. Monte Carlo is the same code with a
   different returns provider.
7. **`YearState.investment_gain` is `np.ndarray | None`, and the difference matters.**
   `None` means no actual return is available, so the forfaitair rule applies. A value is
   a *proven* actual return, so the tegenbewijs may be elected. Passing a zero array where
   you mean "unknown" elects a proven-zero return and zeroes the wealth tax.
8. **No personal data in tracked files.** Seeding reads a gitignored `data/household.toml`.
   The committed `household.example.toml` is fictional, and the tests and the golden
   baselines run against it.

## Two kinds of rate — do not unify them

- *Nominal* rates (the portfolio `return_assumption`, deliberately, and the mortgage rate)
  convert to monthly as `annual / 12`, so twelve months compound past the headline figure
  (6% becomes 6.17%). That is what "nominal" means, and a lender's annuity schedule does
  exactly this, so `mortgage.py` and `fixed_returns` agree because both inputs are nominal.
- *Price-level* rates (`inflation`, `house_appreciation`) convert as
  `(1 + annual) ** (1/12) - 1`, so a 2% assumption delivers exactly 2% over a year. These
  are year-on-year changes of the kind CBS and the ECB publish; converting them with `/12`
  would quietly inflate them.

Rent-vs-buy compares house appreciation against portfolio return, so if you change one
conversion, state which kind of rate you claim the input is.

## Schema changes

Any edit to `tables.py` needs an Alembic migration in the same commit. Autogenerate it,
read what it produced, and commit both together:

```bash
uv run alembic revision --autogenerate -m "what changed"
```

The revisions live in `src/vuurtoren/migrations/`, inside the package, so an installed
wheel can migrate its own database. The app runs `upgrade_to_head` when it opens the
database, so nobody has to remember an upgrade step, and it backs up a file that is behind
head first (see the README). The tests build their schemas with `create_all`, because replaying
migrations per test is slow. `tests/test_migrations.py` stops the two drifting apart: it
fails on a mapping the migrations do not account for, which otherwise shows up as
`no such column` in a running server.

A database from before Alembic needs `uv run alembic stamp head` once. Until then the app
stops at startup with "table ... already exists", after saving a `pre-unversioned` copy.

## The golden baselines

There are two, and they prove opposite things. `tests/golden/baseline.json` locks a
projection of `household.example.toml`, which has **no** US person.
`tests/golden/us_baseline.json` locks one of `household.us.example.toml`, which does. A
diff in either means the engine's numbers moved, but only the second can ever see a change
to `tax/us/`, which is why it exists.

Regenerate them with `uv run python scripts/regenerate_golden.py [example|us]`, only when a
numeric change is intended, in a deliberate commit of its own that is reviewed separately.
Never use it to make a failing test pass. If a tax test disagrees with the implementation,
the implementation is wrong: figures are checked against Belastingdienst and Rijksoverheid
and dated, not adjusted to fit.

## Adding a country

A new country is a new `tax/<cc>/` package plus one registry entry, and nothing in the
engine changes. Austria (`tax/at/`) is the smaller worked example; the Dutch package
(`tax/nl/`) is the complete one.

1. **Figures.** Put every figure in `tax/<cc>/parameters.yaml`, in the
   [PolicyEngine](https://policyengine.org/) parameter shape, each value with its
   `status`, `verified_on` date and source URL (invariant 3). A new tax year is a new
   dated value, not an overwrite.
2. **Schema.** Declare a `TaxConfigBase` subclass in `tax/<cc>/config.py` with one
   field per figure, annotated `Money`, `Rate` or `Year` and given a `description` (the
   tax panel shows it). The module ends by registering the figures:
   `TAX_CONFIG["<CC>"] = load_country_parameters("vuurtoren.tax.<cc>", <CC>TaxConfig)`.
   `tax/<cc>/__init__.py` imports `config`, so the registration runs on first use.
3. **Rules.** Implement every method of the `TaxRegime` protocol (`tax/regime.py`) in
   `tax/<cc>/regime.py`, in `(n_runs,)` numpy (invariant 6). The regime names its own
   `<cc>.*` treatment keys in `valid_treatments()`, and its `state_pension_date` sets
   when a pension account unlocks. A set that has no meaning in the country can be
   empty: Austria returns no `actual_return_treatments`.
4. **Limits.** List what the regime does not model, and which way each gap bends the
   answer, in the module docstring and in `limitations` (Dutch and English). The app
   shows the second list next to the projection. `docs/tax-coverage.md` covers the
   Netherlands and Austrian pension payouts.
5. **Register it.** Add the regime to `_registry()` in `tax/registry.py`. That one entry
   makes the country a valid household tax country and a Move abroad target:
   `/api/tax-countries` and the frontend read the list from it, and every account save,
   scenario, projection and move checks treatment keys against it
   (`registry.check_treatments`).
6. **Account labels.** Add each treatment key to `TREATMENT_LABELS` in
   `frontend/src/components/editor/AccountDrawer.tsx`, or the account editor shows the raw
   key. A label the existing `treatment.*` messages do not cover goes into both `en.po`
   and `nl.po`. An owner-taxed wrapper whose account kind is not `PENSION` also goes in
   `domain.OWNER_TAXED_TREATMENTS`.
7. **Test it.** Test the rules against the published examples in
   `tests/test_<cc>_regime.py` (Austria: `test_at_regime.py`, `test_at_income.py`), and
   add the country to the tests that list countries by name: the registration and
   source-year tests in `tests/test_tax_config.py`, the tax-config endpoint test in
   `tests/test_api.py`, and a case for the country's list in `tests/test_limitations.py`. The provenance test reaches every registered country on its own.
   Austria has no golden baseline yet.

Some things stay Dutch-only until someone builds them for the new country. The tax
explanation (`registry.explanation_regime_for`) refuses any other residence. US treaty relief needs
an entry in `tax/us/residence/REGISTRY`; without one a US person there gets none, and the
overlay lists that as a limitation. A rule that reads a new `Person` field needs the editor
to ask for it: `PersonDrawer.tsx` asks for `sex` only when a household lives in Austria or
moves there. The Rust core does not need a port.

## Copy

Localised UI strings cover the chrome only: nav labels, buttons, headings. Domain tax terms
stay in their own language in every locale, because they are names ("Box 3", "lijfrente").
A new country brings its own untranslated terms the same way.

The frontend uses Lingui 6 PO catalogs in `frontend/src/locales/`. Edit both `en.po` and
`nl.po` by hand; the app's custom `useT` hook does not use message extraction.
`pnpm -C frontend i18n:compile` compiles them strictly, checks matching IDs and generates
`MsgKey`. Development, builds and tests run compilation first. Both catalogs ship together,
so changing language works offline.

Keep placeholders such as `{year}` literal: callers replace them after translation.
In a PO translation, write them as `'{'year'}'` using ICU quoting. Escape a literal
apostrophe as `''`. `pnpm -C frontend i18n:compare` checks every rendered template against
the migration baseline, including the existing punctuation and placeholders.

## Template maintenance

The repository adopts project-templates v0.15.0 as a Python application.
The existing application, README, license, hooks and CI gates take precedence over its starters.
Review a `copier update` diff before committing it, and retain these app-specific files.
The browser build remains on GitHub Pages and deploys with releases.

Commits use `git commit -s` to add the Developer Certificate of Origin sign-off.

[Browser previews](docs/previews.md) describe the preview setup and retirement checks.

[Browser startup](docs/browser-startup.md) explains how to measure boot stages and records
the current timing and snapshot limits.

## Compiled core under development

`core/` builds a separate `vuurtoren-core` wheel with PyO3 and maturin. The app still
ships a pure-Python wheel and uses the Python engine. No compiled kernel is selected
in a projection yet. The Python functions remain the reference for generated comparisons
on native Python and the installed Pyodide release.

The port currently covers the Box 1 income schedule, Box 3 income and tax, WWR loss
carry, Austrian income/SV/extra salary calculations, and US federal income, investment,
foreign-credit and PFIC calculations. It does not yet cover the monthly loop, solvers,
residence/treaty orchestration, Dutch housing tax or the inverse income schedule.

Parameters still come from the app's exact-decimal YAML loader. Array kernels enter
float64 arithmetic at the same boundary as NumPy. Austrian scalar income calculations
accept decimal strings and return decimal strings. Input amounts and monetary config
fields must be exact cents; amounts are limited to one trillion. Rates support four
decimal places, and the extra-salary share supports eighteen. Unsupported precision
raises an error instead of rounding. These limits apply only to the experimental core.
The kernels expect validated country config objects and finite arrays of equal length.
Array bindings currently copy inputs and return lists. Measure these conversions before
selecting them in the projection loop.

`just core-check` runs the crate checks `.github/workflows/core.yml` runs (rustfmt,
clippy with warnings as errors, tests and doctests) on the toolchain `core/rust-toolchain.toml`
pins. It and `just core-native` need [rustup](https://rustup.rs/), which installs that
toolchain on first use; add its linters once with `rustup component add clippy rustfmt`
from `core/`. `just core-pyodide` also needs Docker and the frontend
dependencies.

```bash
just core-check
just core-native
just core-pyodide
```

The Pyodide recipe downloads its SDK into a gitignored project directory inside the
build container. It does not install a target or SDK on the host. Both wheels stay
under `dist/`; neither enters the demo's manifest. CI runs both builds and the same
generated comparison suite. Switching the app waits for whole-projection parity,
golden baselines and mutation checks on the Rust implementation.
