# Run `just` to list the available developer commands.

default:
    @just --list

# Install Python and frontend dependencies.
install:
    uv sync --extra mcp
    pnpm -C frontend install

# Start the API server at http://127.0.0.1:8000 (or $VUURTOREN_PORT).
api:
    uv run vuurtoren

# Start the Vite development server with API proxying and hot reload.
ui:
    pnpm -C frontend dev

# Start the API and hot-reloading UI together; Ctrl-C stops both.
dev:
    @uv run vuurtoren & backend_pid=$!; trap 'kill "$backend_pid" 2>/dev/null' EXIT INT TERM; pnpm -C frontend dev

# Build the frontend into the API's static mount.
build:
    pnpm -C frontend build

# Build the standalone, browser-only version.
build-browser:
    pnpm -C frontend build:browser

# Run the Python test suite.
test:
    uv run pytest

# Run the frontend test suite.
test-ui:
    pnpm -C frontend test

# Run Python formatting, linting, and type checks.
check-python:
    uv run ruff format --check .
    uv run ruff check .
    uv run ty check

# Run frontend checks.
check-ui:
    pnpm -C frontend check

# Run every pre-commit gate.
check: check-python check-ui test test-ui build

# Bring the local database schema to the latest revision.
migrate:
    uv run alembic upgrade head

# Create an Alembic migration from the current schema changes.
migration message:
    uv run alembic revision --autogenerate -m "{{message}}"

# Mutation testing over the Dutch tax code and solve.py (see [tool.mutmut]). Narrow it
# with mutant globs: `just mutation 'vuurtoren.solve*'`. Survivors never fail the run;
# it lists functions with more survivors than tests/mutation-baseline.txt.
[doc('Mutation testing over tax/nl and solve.py, reporting survivors beyond the baseline')]
mutation *mutants:
    #!/usr/bin/env bash
    set -euo pipefail
    # Mutant globs pass through to mutmut, not the shell.
    set -f
    # Low priority on half the cores by default, so the machine stays usable.
    nice -n 10 uv run --group mutation mutmut run --max-children "${MUTMUT_JOBS:-$(( ($(nproc) + 1) / 2 ))}" {{ mutants }}
    mkdir -p reports/mutation
    uv run --group mutation mutmut results | sed -n 's/^ *\(.*\): survived$/\1/p' | sort > reports/mutation/survivors.txt
    # Mutant numbers shift whenever a function changes, so compare survivor counts per function.
    sed 's/__mutmut_[0-9]*$//' reports/mutation/survivors.txt | sort | uniq -c \
        | awk 'FILENAME == ARGV[1] { base[$2] = $1; next } $1 > base[$2] { print $2, base[$2] + 0, "->", $1 }' \
            tests/mutation-baseline.txt - > reports/mutation/new-survivors.txt
    echo "$(wc -l < reports/mutation/survivors.txt) survivors; functions above baseline:"
    cat reports/mutation/new-survivors.txt

# The same run for the functions this branch changed since it split off a git ref, in
# minutes. Unlike `mutation` it fails when a function is above the baseline; CI runs it
# on pull requests as an advisory check. Survivors in unchanged code need the full run.
[doc('Mutation testing over the functions changed since a git ref; fails above the baseline')]
mutation-diff base='origin/main':
    #!/usr/bin/env bash
    set -euo pipefail
    patterns=$(uv run python {{ justfile_directory() }}/scripts/mutation_diff.py "$(git merge-base {{ base }} HEAD)")
    if [ -z "$patterns" ]; then echo "no changed function in a mutated module"; exit 0; fi
    set -f
    {{ just_executable() }} --justfile {{ justfile() }} mutation $patterns
    [ ! -s reports/mutation/new-survivors.txt ]

# Rebaseline after triaging survivors. Only from a full run: it replaces the whole file,
# so a narrowed run would drop every other function.
[doc('Rewrite tests/mutation-baseline.txt from the last full mutation run')]
mutation-baseline:
    sed 's/__mutmut_[0-9]*$//' reports/mutation/survivors.txt | sort | uniq -c | awk '{ print $1, $2 }' > tests/mutation-baseline.txt

# Rebuild the social card (frontend/public/og.png) from the browser demo household's Plan.
og-card:
    pnpm -C frontend build
    @port="${E2E_PORT:-8123}"; VUURTOREN_SMOKE_EMPTY=1 VUURTOREN_SMOKE_PORT="$port" uv run python scripts/smoke_server.py >/dev/null 2>&1 & server=$!; trap 'kill "$server" 2>/dev/null' EXIT INT TERM; VUURTOREN_URL="http://127.0.0.1:$port" node scripts/og-card.mjs

# Re-capture docs/assets/plan.png (the README hero: 1280x920, the browser demo's household) with Playwright Chromium.
screenshot:
    cd frontend && SCREENSHOT=1 pnpm exec playwright test screenshot --project=chromium

# Build the optional native core and compare every ported kernel with Python.
core-native:
    CARGO_BUILD_JOBS=4 uv run --project core --locked --group build --python 3.14 maturin build --manifest-path core/Cargo.toml --release --out dist/native
    CARGO_BUILD_JOBS=4 uv run --with ./dist/native/*.whl pytest core/tests

# Build for the installed Pyodide release, then run the same generated comparisons in wasm.
core-pyodide:
    uv run python scripts/build_core_wasm.py
    uv build --out-dir dist/app
    node core/tests/pyodide.mjs

# Check the crate the way core.yml does, on the toolchain core/rust-toolchain.toml pins.
[working-directory: 'core']
core-check:
    CARGO_BUILD_JOBS=4 cargo fmt -- --check
    CARGO_BUILD_JOBS=4 cargo clippy -- -D warnings
    CARGO_BUILD_JOBS=4 cargo test
    CARGO_BUILD_JOBS=4 cargo test --doc
