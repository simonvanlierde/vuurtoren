# Test fixtures

## `actual-lighthouse-keepers.zip`

A real Actual Budget export of a fictional budget, read by `tests/test_import_actual.py`.
Every name in it is made up.

| Account | Kind | Balance |
| --- | --- | --- |
| Harbour Current | on budget | 18,518.82 |
| Gull Savings | on budget | 10,500.00 |
| Tidewater Index Fund | off budget | 25,750.50 |
| Old Rowing Club | on budget, closed | 0.00 |

Harbour Current gets a salary of 3,123.45, pays rent of 1,250.00 (Housing) and groceries of
412.34 (Food, in Usual Expenses) each month of 2026. It also has a refund of 20.50 in March,
a 300.00 split across Food and General in May, transfers to Gull Savings and the fund, and
one 999.99 transaction that was deleted, so it is a tombstoned row. Each account starts
with a starting balance.

### How it was made

`make-actual-fixture.mjs` builds the budget through the web app's `window.$send` bridge
and saves Actual's own export. It ran once, in throwaway containers on a Docker network
with no internet access:

1. `actualbudget/actual-server` 26.12.0
   (`sha256:8d54b6672b0f006b24280899baa16feb84f68b4e79b14040aaaed4227ebe3316`), run as
   the host user with its data on a tmpfs, serving the web app on port 5006.
2. `mcr.microsoft.com/playwright:v1.65.2-noble`
   (`sha256:d25b33f3d4d72b7cdc149823ebe8ced8df5d9cd2ceb543cfc92e1bfac071d2e5`), with the
   script and the frontend's `node_modules/.pnpm` mounted read-only at `/gen` and `/pnpm`,
   and `ACTUAL_URL=http://<server container>:5006` and `OUT=<zip path>` set.

Both containers were removed afterwards. A regenerated file gets new ids and dates its
starting balances on the day it was made; the tests read neither.

## `sure-lighthouse-keepers.zip`

A Sure export of a fictional household, in the shape Sure's `Family::DataExporter` writes.
`all.ndjson` holds the records the import reads; the CSV files hold only their headers.
It is `_members()` in `tests/test_import_sure.py`, which also checks the two still match;
after changing `_members()`, rewrite it with that module's `_write_fixture()`. Every name
in it is made up. The browser tests pick it in Settings.

## `export_demo.json`, `export_rich_v2.json`

`GET /api/export` as the route wrote it before it had a response model, read by
`test_export_document_bytes`. They were written by the test's own seeding run against
that earlier commit: the demo document for 2026-01-01, and `_seed_rich_household` plus a
version 2 tax override and an account with an expense ratio of 0.00001. Each has one
newline appended, which the response does not have. Regenerate them
only for a deliberate change to the export format, which also needs a new export version.
