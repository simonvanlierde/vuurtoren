# Changelog

All notable changes to vuurtoren are listed here. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A decision report to print or save as PDF from the scenario comparison: the question, the
  two options, their net worth every ten years in today's euros, the assumptions and the
  limits the plan states, on one page with the date it was made. It uses the browser's print
  dialog, so it works in the browser build and nothing leaves the machine.
- The same report for early retirement: when can we stop working, the earliest date the
  solver found and its odds, and the plan as it is against stopping on that date, every ten
  years in today's euros. `/api/project` takes a `retire` field to run that second plan.

### Fixed

- Early retirement keeps a stored Retire milestone's stop: it pays no residual income from
  a salary that milestone already stopped, and a stored Retire after the retirement date
  ends the residual too, so retiring earlier can no longer read richer than the plan.
- The FI date shown beside the early-retirement answer is the retired plan's expected path,
  not one random simulated path, and names the plan's own withdrawal rate instead of 4%.
- A negative income after stopping (`residual_monthly`) is refused with a 422.
- The income kept after stopping early is read in today's euros when you stop, whether
  the income it replaces is inflation-linked or fixed. Before, a 50 % residual in 2036 was
  worth about 41 %.
- "% of salary" after stopping early is a share of what the stopping income actually pays
  then, with any raise or cut before it: an owned AOW that starts later no longer counts
  (50 % once paid 65 % of the salary), and a fixed salary is not inflated a second time.
  The field stops at 100 %, shows 100 when given more, and starts from zero when its
  unit changes.
- Early retirement during a pause (a salary cut to 0 that resumes later) now stops that
  salary for good and pays the income kept after stopping. Before, the salary came back
  after the pause, so the date found could be too early.

## [0.4.0] - 2026-12-12

### Upgrading

- **Austrian pension payouts are now taxed.** An `at.pension` account paid out untaxed in
  0.3.0, so an Austrian plan's numbers change. Such an account now needs an owner: without
  one it is refused at save and no longer projects. See
  [tax coverage](docs/tax-coverage.md#tax-on-an-austrian-pension-withdrawal).
- **v0.3.0 cannot import an export that holds a Rebalance milestone.** Import it into 0.4.0
  instead, or remove the milestone before you export.
- **An account on a household whose tax country has no regime is refused.** Saving one is a
  422 and projecting the household a 400, where it used to save silently or fail with a 500.
  Only a database edited by hand can hold such a household.
- **The API refuses more bad input with a 422:** an id outside ±(2^53 − 1), a NaN or
  infinite number, a projection start outside 1900–2200, a random seed outside 0 to
  2^53 − 1, and a report, goal or tax-config year outside 1–9999. Some of these used to
  answer a 500 or a wrong 200.
- **Some assumptions have ranges now:** pension-age drift 0–24 months a decade, Coast-FIRE age
  0–130, cash buffer 0–1200 months. A saved scenario outside them no longer projects, and a
  share link drops a slider value outside its range.
- **Milestones and scenarios are checked when you save them.** A milestone or scenario
  that names a missing account or cash flow, retags onto a treatment the new country does
  not know, or has an age outside 0–130 is refused with a 422. It used to save and then
  make every projection fail. A household that already holds such a row cannot save a new
  milestone or scenario until that row is fixed or deleted; the 422 names it.
- **Price fetching is capped** at 2 MB and 30 seconds per answer, and follows a redirect only
  to https on the same host.

### Added

- A Rebalance milestone moves your liquid investments to a chosen equity share, on a date
  or at an age. Pensions and locked accounts stay put.
- A Glidepath scenario template lowers your equity share a step a year and compares it with
  holding today's mix.
- Settings imports accounts and average monthly spending from an Actual Budget export. A
  preview shows what the export holds, and you choose what each account becomes before
  anything is written.
- Austrian pension payouts are taxed: Pensionskasse pensions with their own-contribution
  share (§ 25 EStG) and private annuities (§ 29 Z 1 EStG). See
  [tax coverage](docs/tax-coverage.md#tax-on-an-austrian-pension-withdrawal).
- Settings shows the app version, and `/api/meta` reports it.

### Changed

- The Dutch interface translates the remaining English labels, and the tax status chips no
  longer use amber. Error details from the server are still in English.
- The browser version no longer asks you to refresh prices it cannot fetch.

### Fixed

- The browser version no longer hangs when its Python worker throws an error: that request
  fails and the next one runs. A failed start can be retried without reloading the page.
- Two saves at the same moment no longer fail with "database is locked".
- Error text is readable in dark mode: it now meets the WCAG contrast minimum.

## [0.3.0] - 2026-12-11

### Upgrading

- **Copy `data/vuurtoren.db` before you upgrade if you might go back to v0.2.0.** 0.3.0
  makes no backup, and v0.2.0 cannot read a scenario tax amount saved in 0.3.0, from the
  database or from a version 2 export.
- **Future migrations back up the database first.** The copy sits beside the file as
  `<db>.pre-<rev>.bak`, and the three newest are kept. 0.3.0 adds no migration, so the
  upgrade from 0.2.0 makes no backup. The migrations now ship inside the package, so an
  installed wheel can create and upgrade its own database.
- **v0.2.0 cannot import some 0.3.0 exports.** A saved scenario's tax amount now keeps the
  price year it was entered in, and an export that holds such an amount is version 2.
  v0.2.0 reads only version 1. Version 1 exports still import into 0.3.0.
- **The scenarios API returns a tax amount as `{value, source_year}`**, not a bare number.
- **Import fills an empty database only.** Importing into a database that already holds a
  household is refused with a 409, and nothing is written. To restore an export, export the
  current household if you want to keep it, use **Start with an empty household** in
  Settings, then import.
- **Charts open in today's euros.** An old share link without `real` also opens in today's
  euros; add `real=0` to keep it nominal.
- **Chart CSV money columns are renamed.** They end in `_eur_real` or `_eur_nominal`, for
  example `net_worth_eur_real` where it was `net_worth_eur`.
- **A Retire milestone keeps income whose first payment falls in or after its month.** It
  stops only the person's own income that has already paid out, so a person-owned AOW or
  pension that starts later still pays out. A plan that used Retire to stop a future
  income now shows it.
- **Rate overrides in the tax panel are typed as percentages:** "36", not "0,36".
- **The API refuses out-of-range run and point counts.** Sweep, retirement and solve
  answer a 422 where they used to cap `n_runs` and `points` silently.
- The spending guardrail counts a realization tax that rises per withdrawn euro (Austrian
  KESt, as gains build up) in full, because it is money that leaves the portfolio. So a
  growing KESt bill can trigger a cut.

### Added

- A spending guardrail in the Plan's assumptions, based on Guyton-Klinger's
  capital-preservation rule. It cuts spending when the withdrawal rate rises past the band,
  or when the balance runs out while income falls short. Uncertainty shows how many runs cut
  and for how long. It is off by default.
- The MCP server answers three more questions: it compares scenarios by FI date and first
  cash shortfall, finds the spending or contributions that meet an FI deadline, and explains
  a Dutch tax year with its sources. See the [README](README.md#mcp-server).
- The cumulative-tax panel can explain one Dutch tax year, with the rules, figures and
  dated source links. See [tax coverage and limits](docs/tax-coverage.md).
- "What these terms mean" under the Plan's headline defines FI date, Coast-FIRE, crossover,
  FIRE number and savings rate.
- Getting started has a step to say when you stop working, which opens a new Retire milestone.
- Contributors can build experimental tax kernels for native Python and Pyodide and compare
  them with the Python engine, which the app still uses. See the
  [compiled-core guide](CONTRIBUTING.md#compiled-core-under-development).

### Changed

- Every money chart, table and CSV says whether it is in today's euros or in the euros of
  the year shown. Sensitivity is always in today's euros.
- When no scenario changes anything, the Scenarios lens offers the standard set.
- The browser demo is a Dutch household that buys a house, stops working at 54 and 52 and
  lives off its savings until AOW, with a second scenario to compare.
- The Dutch plan uses the published 2027 provisional-assessment figures for Box 1 credits,
  Box 3 and the eigenwoningforfait threshold, and the fixed AOW age covers 2032.
  [Tax coverage](docs/tax-coverage.md) shows which figures can still change.
- The Plan screen is quieter: sliders are thin lines, amber marks only the FI date, and
  today's euros, the bequest floor and Share sit under "Display and sharing".
- The browser version starts sooner: it loads its Python packages while Python starts, and
  the Plan no longer fetches data it already has. See
  [browser startup](docs/browser-startup.md).
- The link-preview image draws the Monte Carlo range as a lighthouse beam that reaches the
  FIRE number at the FI date.
- English and Dutch use strictly compiled Lingui catalogs, and switching language works
  offline.
- Contributor checks follow project-templates v0.15.0, and a ready pull request can publish
  a [browser preview](docs/previews.md).
- Python, frontend, GitHub Actions and git hook dependencies are updated.

### Fixed

- Box 3's actual return (the tegenbewijs) counts bank interest and subtracts interest on
  Box 3 debts. A savings-only household used to pay no Box 3 there.
- In a year you move country, the new country's tax counts only what built up after the
  move; Box 3 used to tax the whole year's growth.
- Austrian bank interest is taxed.
- The AOW age follows the statutory table for everyone born from 1948, including people
  born before 1957 and in late 1960.
- The spending guardrail counts unlocked pensions and the tax your portfolio pays, and
  retiring early no longer stops your own AOW before it starts, also when its start date
  falls mid-month.
- Solved spending scales milestone changes, net SWR counts the WWR loss carry, and a
  retirement month outside the plan is refused instead of moved to the edge.
- A December sale is taxed in its own year, and FBAR, `NetWorthAt` and `FireBy` read the
  31 December balance. A home bought late in the year pays eigenwoningforfait only for the
  months owned.
- The annual gift exemption adds up across gifts in one year. A derived pension unlocks in
  its first month, a down-year Austrian fund keeps its basis step-up, and a sale in the same
  month as a purchase runs first.
- Cumulative tax subtracts housing refunds, and annual explanations show the exact bracket
  amounts even when a scenario reverses the thresholds.
- Tax figures keep every amendment's source link.
- The Flows chart counts each December in its own year and marks partial years, and the
  crossover month is no longer one month late.
- An out-of-range or unknown value is refused with a 422 that names the field, when you
  save, import or project. An absurd return rate used to save and then break every
  projection.
- Import refuses a file whose rows point outside it, and writes nothing when it refuses. Two
  imports at once can no longer both succeed.
- Sweep, retirement and solve refuse out-of-range point and run counts with a 422.
- A household with no people says "add a person to the household before projecting"
  instead of failing with a server error.
- A failed price download no longer fails the whole refresh.
- Typing "140.000" saves € 140.000, not € 140, and an amount that could be read two ways is
  refused in English. Tax overrides read amounts the same way ("60.000" is € 60.000), and
  rate overrides are typed as percentages.
- The uncertainty CSV exports the bands the chart shows, in today's euros when the chart
  is.
- The fixed-return chart updates before Monte Carlo and sensitivity, also when you return to
  an earlier assumption, and its caption names the bequest floor when one is set.
- A new household shows the Getting started checklist, and balances and axis ticks use one
  number format.
- On phones, tax figures open by category, cash flows show the amount first, and the Save
  button stays visible while you scroll an editor. At high zoom the whole editor scrolls,
  and chart labels fit at narrow widths.
- Milestone labels on the Plan chart no longer print over each other or over the curve. A
  label with no room is left out; its marker stays.
- Sliders and chart legend keys stay visible in high-contrast mode, and sliders are easier
  to hit on a phone. Screen readers announce slider values as percentages, a mistyped
  percentage shows an error, and milestone markers are easier to click.
- The browser version asks before a reload or a closed tab throws away changes you have not
  exported.
- `just mutation-diff` no longer fails a pull request whose changed functions have no
  mutants.

### Security

- The browser version loads the Python runtime from its own site, and checks each compiled
  package it still fetches from jsDelivr against a pinned hash.
- The browser version's Python worker follows the page's Content Security Policy, so it
  cannot reach hosts the page does not allow.
- The browser build's telemetry package has the same security fix as the server's.

## [0.2.0] - 2026-11-11

### Upgrading

- **Back up your database first.** The first start of 0.2.0 upgrades `data/vuurtoren.db`,
  and 0.1.1 cannot open the upgraded file. Copy the file, or export your household, before
  you start the new version. An export from 0.1.1 still imports, except a two-person
  household's pension with no owner: set `owner_person_id` in the file first (the import's
  error says so). An export from 0.2.0 imports into 0.1.1.
- **Every pension account needs an owner.** In a household of one person, the upgrade
  makes that person the owner. In a household of two, the Plan asks you to pick an owner
  in Accounts before it projects.
- **A scenario that set the flat pension withdrawal rate loses that override.** The rate no
  longer exists (see Changed), so the upgrade drops it, and the scenario projects on the
  Box 1 brackets.

### Added

- **Austria's pension age for women.** When a household is taxed in Austria or moves there,
  the person editor asks for each person's sex. A woman taxed in Austria now gets her
  cohort's Regelpensionsalter instead of a flat 65: 60 if born before 1964, 60 to 65 by
  birth half-year for 1964 to mid-1968. Leaving it empty still gives 65.
- **An MCP server.** `vuurtoren-mcp` (the `mcp` extra) lets an AI assistant read your
  household and run projections over stdio. It never writes, and it refuses a database
  that the app has not created or upgraded. See the README.
- **What the US overlay leaves out.** A US person's Plan lists what the US overlay does not
  model.
- **More context in the tax panel.** Each figure shows its source year, an amount says
  which year's prices it is in, a note says which year an edit applies to, and the Box 1
  income figures are listed.
- **2027 figures**, as far as they are published: the proposed Box 1 rates and the maximum
  hypotheekrenteaftrek rate, the top-rate threshold (frozen at €78,426), the provisional
  Box 3 bank and debt forfaits, the €615,000 startersvrijstelling cap and the 7% transfer
  tax on a home the buyer will not live in. [docs/tax-coverage.md](docs/tax-coverage.md)
  lists what is still carried from 2026.
- **A link preview.** A shared link to the demo shows a card.
- **`overlay_countries` in `/api/meta`**, the countries that have a citizenship overlay.

### Changed

- **Pension and lijfrente payouts are taxed on the Box 1 brackets.** A withdrawal is added
  to its owner's other income for the year and taxed through the brackets, the AOW-age
  rates and the heffingskortingen, instead of at one flat rate of 37.56%. Most plans pay
  less tax on payouts after the AOW age. The AOW-age rates follow the statutory AOW date,
  even when you set an earlier pension age.
- **The Plan reads more easily.** The tabs under the chart sit in two groups, Decisions and
  Evidence, that fit on a phone. The headline leads with the FI date, with the Coast-FIRE
  and crossover dates under it. Every chart uses the same legend.
- **A pension account needs an owner.** Saving or importing one without an owner answers
  422, and so does an account with the `nl.box1_pension` tax treatment.
- **An unknown assumption name in a request or a saved scenario answers 422** instead of being ignored.
- **The demo moved** to [simonvanlierde.com/vuurtoren](https://simonvanlierde.com/vuurtoren/).

### Removed

- `household.base_currency` and `scenario.is_baseline`, from the API and the export file.
  Neither did anything.
- The assumption name `aow_growth_months_per_decade`. Stored scenarios and imported
  exports are renamed to `state_pension_growth_months_per_decade`.
- The tax field `pension_withdrawal_rate`, replaced by the Box 1 brackets.
- The top-level `source_year` in `/api/tax-config`. Each figure now carries its own.

### Fixed

- **`/api/tax-config?country=US` answers 404** instead of a server error.
- **After a move from Austria back to the Netherlands,** payouts use the Dutch AOW date
  again.
- **A Box 3 loss survives a move abroad and back.** Under the Wet werkelijk rendement, a
  resident who left and returned lost the loss they carried forward.
- **Settings no longer overwrites newer household values with stale ones.** "Saved" shows
  only after the save succeeds, and an empty "Plan until age" cannot be saved.
- **The FI-date and early-retirement solvers** stay inside the range where an answer
  exists.
- **A failed solve, Monte Carlo run or early-retirement check says why.** These panels
  showed only "failed: 400" and now show the reason the server gave.
- **The English tax panel labels every figure in English.** Some read in Dutch ("Eigenwoningforfait drempel"); the Dutch tax names themselves stay Dutch.
- **Accessibility.** The lens panel stays in place while it loads, the chart image no longer
  holds buttons, and focus returns where it was after a drawer closes.

## [0.1.1] - 2026-10-21

### Fixed

- **The 2026 arbeidskorting.** Its maximum was €5,712 where the Belastingdienst's table gives
  €5,685. Every tax figure now cites the official page that states it, and the Tax figures
  tab shows the corrected value.
- **The projection's last month.** It stopped in January of the life-expectancy year
  whatever the youngest person's birth month; it now runs to their birthday month, so a
  household born later in the year gains up to eleven months at the end.
- **The Dutch interface.** Tax figure labels, status chips, the US filing status, milestone
  markers and the number of runs are translated, the crossover and milestone dates read as
  months, and chart legends leave out series that stay at zero.
- **Milestone details are in your language.** The detail panel under the Composition chart
  named each parameter by its stored key in English ("New amount monthly"), also in the
  Dutch UI. It now uses the same labels as the milestone editor. Its values show the
  person, account or cash flow by name instead of by id, a move lists each account's new
  tax treatment instead of "[object Object]", and yes/no settings read as words.
- **Box 3 losses under the Wet werkelijk rendement carry forward.** From 2028 a loss year
  was taxed as zero and the loss was gone. As the bill sets out, a loss above €500 now
  offsets later years' income without a time limit, after the heffingsvrij resultaat.
  A move abroad still drops it, which overstates tax only for someone who returns.

### Changed

- **A scenario with an unknown override group is refused.** Saving or previewing one now
  answers 422 instead of storing the stray key and ignoring it. The `milestones` group,
  which v0.1.0 accepted but refused to project, is gone. Your database upgrades on its
  own, and a v0.1.0 export still imports. If a scenario carries a non-empty `milestones`
  override, the upgrade stops and names it: remove that override in v0.1.0 first.

## [0.1.0] - 2026-10-21

The first public release, and a beta: the export format and the API may still change before
1.0, and the Plan surface lists what the tax engine does not model yet.

### Added

- **Projection.** Month-by-month net worth, taxes and cash flow for a household of one or
  two people, over their whole lives. The FI and coast-FI dates are in today's euros.
- **Dutch tax engine.** Box 1 with the heffingskortingen and the hypotheekrenteaftrek net of
  the eigenwoningforfait and Wet Hillen. Box 3 under the forfaitair regime, with the
  tegenbewijs and the *Wet werkelijk rendement* scheduled for 2028, split across fiscal
  partners or with an allowance per person. Transfer tax with the starter exemption, the
  annual and one-time gift exemptions, and the AOW age. Every figure is dated and cites its
  source, and you can override any of them per scenario.
- **Austria and moving abroad.** An Austrian regime, and a milestone that changes tax
  residence partway through a plan, where you pick each account's tax treatment in the
  new country.
- **US person overlay.** For US citizens living in the Netherlands: federal income tax with
  the foreign tax credit, PFIC treatment of non-US funds, and FBAR and FATCA reporting
  thresholds.
- **Milestones.** Buy or sell a home with an annuity mortgage, extra repayments, retire,
  change an income, expense or contribution, and one-off sums in or out.
- **Plan.** Three lenses (Composition, Uncertainty with a Monte Carlo range, and Scenarios
  side by side), a sensitivity view of what moves your FIRE date most, and a solver for the
  spending or contributions that reach a goal: FIRE by a year, deplete to zero by a year, or
  hold a success rate, counting a bequest floor when you set one.
- **Today, Flows and Settings.** Accounts with a manual or fetched price (Yahoo Finance for
  listed funds, ECB rates for currency) that also opens the plan, cash flows, display
  currency, light and dark theme, English and Dutch, and a way to start over with an empty
  household.
- **Local-first.** Your plan lives in a SQLite file on your machine, with JSON export and
  import. The browser build runs the same engine in WebAssembly, so nothing leaves the page;
  it cannot refresh prices.

[Unreleased]: https://github.com/simonvanlierde/vuurtoren/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/simonvanlierde/vuurtoren/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/simonvanlierde/vuurtoren/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/simonvanlierde/vuurtoren/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/simonvanlierde/vuurtoren/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/simonvanlierde/vuurtoren/releases/tag/v0.1.0
