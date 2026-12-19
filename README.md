# Vuurtoren

[![CI](https://github.com/simonvanlierde/vuurtoren/actions/workflows/ci.yml/badge.svg)](https://github.com/simonvanlierde/vuurtoren/actions/workflows/ci.yml)
[![release](https://img.shields.io/github/v/release/simonvanlierde/vuurtoren)](https://github.com/simonvanlierde/vuurtoren/releases)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![CodSpeed](https://img.shields.io/endpoint?url=https://codspeed.io/badge.json)](https://app.codspeed.io/simonvanlierde/vuurtoren?utm_source=badge)

A self-hosted FIRE and net-worth planner with sourced Dutch tax calculations.

Most projection tools (ProjectionLab, Boldin) model US tax, and most portfolio trackers
(Ghostfolio) don't project. Vuurtoren does both, for a Dutch household: Box 3 under the
forfaitair regime, the *tegenbewijs*, and an earlier *Wet werkelijk rendement* proposal
modelled as a future assumption,
mortgage interest deduction net of the eigenwoningforfait and Wet Hillen, transfer tax with
the starter exemption, and Box 3 split across fiscal partners. Every tax figure is dated
and cites its source.

The sourced parameters include the 2027 provisional assessment figures for Box 1 and
Box 3. The tax panel marks proposed and provisional figures and shows the source year
for each. Amounts carried from earlier years follow the plan’s tax-indexing setting
where applicable. The plan still projects future Box 3 using the earlier WWR proposal.
See [tax coverage and assumptions](docs/tax-coverage.md).

![The Plan for the browser demo's household: its FI date, and net worth by asset class in today's euros, which peaks when the couple stops working and falls as they live off it](docs/assets/plan.png)

## Local-first

Your plan lives in a SQLite file on your machine. There is no account, no cloud and no
subscription. The same Python engine also compiles to WebAssembly, so there is a
zero-install browser build that runs entirely client-side: your household numbers never
leave the page. Its only outside requests are Python's compiled packages (numpy, pydantic, pyyaml),
downloaded once from cdn.jsdelivr.net and checked against pinned hashes; the Python runtime,
the engine and its other dependencies come from the site itself. You keep
your work by exporting a JSON file and importing it back. Live price refresh is the one
thing it can't do without a server.

**[Try it in your browser →](https://simonvanlierde.com/vuurtoren/)** Start from a made-up
example household, an empty one, or an Actual Budget export. The first start downloads
about 20 MB.

## Quick start

Requires [uv](https://docs.astral.sh/uv/), Python 3.14, Node 26 or newer, [pnpm](https://pnpm.io/)
and [just](https://just.systems/).

```bash
just install       # Python and frontend dependencies
just build         # build the UI into the app's static mount
uv run vuurtoren   # serves the app at http://127.0.0.1:8000
```

For a live-reloading UI, `just dev` runs the API and the Vite dev server together at
http://localhost:5173. Without just, `just install` is `uv sync --extra mcp` and
`pnpm -C frontend install`, and `just build` is `pnpm -C frontend build`. The browser build
is `just build-browser`, with static output in `src/vuurtoren/static`. `just --list` shows
the other commands.

Start empty and create your household in the UI, or seed it from a TOML file:

```bash
mkdir -p data && cp household.example.toml data/household.toml   # then add your holdings
uv run python -m vuurtoren.seed
```

`data/household.toml` is gitignored. Nothing about a real household is ever committed.
Before the app migrates its database after an update, it copies the file to
`<name>.pre-<revision>.bak` in the same folder and keeps the three newest copies.
`just migrate` (`alembic upgrade head`) makes no copy.

## MCP server

A read-only [MCP](https://modelcontextprotocol.io/) server lets your assistant ask questions
about your plan. It runs over stdio on the machine with the app's SQLite file
(`VUURTOREN_DB`, default `data/vuurtoren.db`). Open the app before connecting and again after
an update so it can create or migrate the database. MCP tools leave the plan as saved,
though opening the file does switch it to WAL mode.

A hosted assistant can send tool results to its model provider, including names, birth dates
and balances if it calls the household data tools.

Add this to your MCP client's configuration. The `mcp` extra installs the server.

```json
{
  "mcpServers": {
    "vuurtoren": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/vuurtoren", "--extra", "mcp", "vuurtoren-mcp"]
    }
  }
}
```

Try these questions with the fictional example household:

- “Starting in January 2026, compare the saved Baseline scenario with my base plan.
  When do I reach FI in each, and when does cash first go negative?”
  (`compare_scenarios`, `get_scenarios`)
- “Starting in January 2026, how much can I spend per month and still reach FI by
  December 2045?” (`solve_fi_target`)
- “Starting in January 2026, explain my projected Box 3 tax for 2030. Show the rates
  and their sources.” (`explain_tax`)

Use `project` for one projection with optional `start`, `inflation`, `swr`,
`house_appreciation`, `equity_return` or `scenario_id` inputs. Use `get_tax_config`
for a year's tax parameters, with an optional country. The household data tools read
people, accounts, cash flows and milestones from the saved plan.

## More

- [Community comparisons](docs/community-validation.md) (in Dutch): compare Box 3 and AOW using fictional cases.
- [Accessibility statement](docs/accessibility.md): automated coverage, and the checks on phones and assistive technology still to do.
- [CONTRIBUTING.md](CONTRIBUTING.md): the checks, the architecture rules, adding a country.
- [CHANGELOG.md](CHANGELOG.md): what each release changed.
- [docs/decisions.md](docs/decisions.md): what was decided and why, including what is deliberately not built. The Plan surface lists the tax engine's known gaps.
- [PRODUCT.md](PRODUCT.md) and [DESIGN.md](DESIGN.md): who it is for and how it looks.

## Licence

[MIT](LICENSE).
