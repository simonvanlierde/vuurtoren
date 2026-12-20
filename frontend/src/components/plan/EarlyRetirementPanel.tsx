/** "When can I stop?" — the early-retirement solver, both directions.
 *
 * Mode 1 bisects the retirement date against a success target; mode 2 names the date and
 * reports the odds. Behind an explicit Run button: this is the most expensive thing in
 * the app, a bisection over thousands of Monte Carlo paths.
 *
 * The readout deliberately shows the solved date *and* the FI date (at the plan's SWR, on
 * the retired plan's expected path). They answer
 * different questions and usually disagree; showing one while the user assumes the other
 * would be worse than showing neither. */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  onHouseholdSaved,
  type ProjectionResponse,
  useCashFlows,
  usePeople,
  useProjection,
  useRetirement,
} from "../../lib/api";
import {
  clampResidual,
  RESIDUAL_INPUT,
  type ResidualUnit,
  residualFields,
} from "../../lib/baristaResidual";
import { monthsFromNow } from "../../lib/dates";
import {
  liveEdits,
  realRun0,
  reportStatus,
  retirementRequests,
  taxSource,
} from "../../lib/decisionReport";
import { apiErrorText } from "../../lib/fieldErrors";
import { type MsgKey, useT } from "../../lib/i18n";
import { formatPercent } from "../../lib/money";
import { DEFAULT_SWR, type usePlanState } from "../../lib/usePlanState";
import { RetirementReport } from "./DecisionReport";

const UNITS: ResidualUnit[] = ["eur", "pct_salary", "pct_expenses"];

/** First of the month, ten years out — a date far enough away to be a real question. */
function defaultRetireMonth(): string {
  return monthsFromNow(120);
}

const FIELD_CLS =
  "border-input mt-1 w-32 rounded border bg-transparent px-2 py-1 text-sm tabular-nums";
const LABEL_CLS = "text-ink-navy/70 dark:text-paper/60 block text-xs tracking-wide uppercase";

export function EarlyRetirementPanel({ plan }: { plan: ReturnType<typeof usePlanState> }) {
  const t = useT();
  const people = usePeople();
  const cashFlows = useCashFlows();
  const mutation = useRetirement();

  const [chosen, setChosen] = useState<number[]>([]);
  const [residual, setResidual] = useState("0");
  const [unit, setUnit] = useState<ResidualUnit>("eur");
  const [solveMode, setSolveMode] = useState(true);
  const [target, setTarget] = useState("85");
  const [atMonth, setAtMonth] = useState(defaultRetireMonth);
  const [cleared, setCleared] = useState(false);

  // An answer is about the household as it was when Run was pressed. A save changes it
  // (and refetches the report's projections against the new data), so the answer goes.
  const queryClient = useQueryClient();
  const { status, reset } = mutation;
  useEffect(() => {
    if (status === "idle") return;
    return onHouseholdSaved(queryClient, () => {
      reset();
      setCleared(true);
    });
  }, [status, reset, queryClient]);

  const flows = cashFlows.data ?? [];
  const roster = people.data ?? [];
  // Default to everyone once the roster arrives, so the common case is one click.
  const selected = chosen.length > 0 ? chosen : roster.map((p) => p.id);

  const salary = flows
    .filter((f) => f.kind === "income" && selected.includes(f.owner_person_id ?? -1))
    .reduce((sum, f) => sum + Number(f.amount_monthly), 0);
  const expenses = flows
    .filter((f) => f.kind === "expense")
    .reduce((sum, f) => sum + Number(f.amount_monthly), 0);

  // The report prints what the solver ran on, not what the sliders say now: the plan from
  // the request it was sent, as it is and with work stopping on the date it found. Only the
  // earliest-date mode has a date to report; testing a named date does not.
  const sent = mutation.variables;
  const swr = Number(sent?.assumptions?.swr ?? DEFAULT_SWR);
  const found =
    mutation.data?.converged && mutation.data.retire_date && sent?.probability != null
      ? {
          ...mutation.data,
          retire_date: mutation.data.retire_date,
          probability: sent.probability,
          sent,
        }
      : undefined;
  const [planSent, retiredSent] = found
    ? retirementRequests(found.sent, found.retire_date)
    : [plan.analysisBase, plan.analysisBase];
  const planReport = useProjection(planSent, found !== undefined);
  const retiredReport = useProjection(retiredSent, found !== undefined);
  const reportState = found ? reportStatus([planReport, retiredReport]) : undefined;
  const reportHint =
    reportState &&
    {
      loading: "plan.report.loadingHint" as MsgKey,
      failed: "plan.report.failedHint" as MsgKey,
      ready: undefined,
    }[reportState];

  if (!people.isLoading && roster.length === 0) {
    return (
      <p className="text-ink-navy/70 dark:text-paper/60 text-sm">{t("plan.retire.noPeople")}</p>
    );
  }

  function toggle(id: number) {
    setChosen((prev) => {
      const base = prev.length > 0 ? prev : roster.map((p) => p.id);
      return base.includes(id) ? base.filter((x) => x !== id) : [...base, id];
    });
  }

  function run() {
    setCleared(false);
    // The live assumption sliders and any tax edits ride along, exactly as SolvePanel
    // does: a retirement date computed against assumptions the user is not looking at
    // would answer the wrong question.
    mutation.mutate({
      ...plan.analysisBase,
      person_ids: selected,
      ...residualFields(Number(residual) || 0, unit, expenses),
      ...(solveMode
        ? { probability: Math.min(100, Math.max(1, Number(target) || 85)) / 100 }
        : { at_date: `${atMonth}-01` }),
      n_runs: 1000,
    });
  }

  // Without an owner on the salary there is nothing to retire, and the solver would
  // return an unhelpful "no date works" — the metric is flat, so nothing brackets.
  // Say what is actually wrong instead of running a doomed bisection.
  const noOwnedIncome = !cashFlows.isLoading && flows.length > 0 && salary === 0;

  const result = mutation.data;
  const targetPct = formatPercent((Number(target) || 85) / 100);

  return (
    <div className="space-y-6 p-4 sm:p-8">
      <h2 className="text-ink-navy/70 dark:text-paper/60 text-sm tracking-wide uppercase">
        {t("plan.retire.heading")}
      </h2>

      {noOwnedIncome && (
        <p className="text-brick max-w-prose text-sm">{t("plan.retire.noOwnedIncome")}</p>
      )}

      {mutation.isError && (
        <p role="alert" className="text-brick text-sm">
          {t("plan.retire.error")} {apiErrorText(mutation.error)}
        </p>
      )}

      {result ? (
        <section className="max-w-prose space-y-2">
          {result.converged && result.retire_date ? (
            <>
              <p className="text-lg">
                {t("plan.retire.result")
                  .replace("{date}", result.retire_date.slice(0, 7))
                  .replace("{pct}", formatPercent(result.achieved ?? 0))}
              </p>
              <p className="text-ink-navy/70 dark:text-paper/60 text-sm">
                {(result.fi_date
                  ? t("plan.retire.compare").replace("{fi}", result.fi_date.slice(0, 7))
                  : t("plan.retire.noFi")
                ).replace("{swr}", formatPercent(swr))}
              </p>
              {reportState && (
                <div className="flex flex-wrap items-center gap-3 pt-2">
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => window.print()}
                    disabled={reportState !== "ready"}
                    aria-describedby={reportHint ? "retire-report-hint" : undefined}
                  >
                    {t("plan.report.print")}
                  </Button>
                  {reportHint && (
                    <p
                      id="retire-report-hint"
                      className="text-ink-navy/70 dark:text-paper/60 text-sm"
                    >
                      {t(reportHint)}
                    </p>
                  )}
                </div>
              )}
              {reportState === "ready" && found && (
                <RetirementReport
                  answer={{
                    retireDate: found.retire_date,
                    achieved: found.achieved,
                    probability: found.probability,
                    // An absent n_runs is the server's default, 1000.
                    runs: found.sent.n_runs ?? 1000,
                    // A person deleted since the run keeps their id rather than vanishing.
                    who: found.sent.person_ids.map(
                      (id) => roster.find((p) => p.id === id)?.name ?? `#${id}`,
                    ),
                    // An absent residual is the server's default: a full stop.
                    residualMonthly: Number(found.sent.residual_monthly ?? 0),
                    residualShare:
                      found.sent.residual_share == null ? null : Number(found.sent.residual_share),
                    swr,
                    fiPlan: planReport.data?.fire.fi_dates[0],
                    fiRetired: retiredReport.data?.fire.fi_dates[0],
                  }}
                  plan={realRun0(planReport.data as ProjectionResponse)}
                  retired={realRun0(retiredReport.data as ProjectionResponse)}
                  start={planSent.start}
                  assumptions={planSent.assumptions ?? {}}
                  tax={taxSource(planSent)}
                  preview={liveEdits(planSent).preview}
                />
              )}
            </>
          ) : (
            <p className="text-lg">{t("plan.retire.noConverge").replace("{pct}", targetPct)}</p>
          )}
        </section>
      ) : (
        !mutation.isPending && (
          <p className="text-ink-navy/70 dark:text-paper/60 max-w-prose text-sm">
            {t(cleared ? "plan.retire.householdChanged" : "plan.retire.idle")}
          </p>
        )
      )}

      <div className="flex flex-wrap items-end gap-6">
        <fieldset>
          <legend className={LABEL_CLS}>{t("plan.retire.who")}</legend>
          <div className="mt-1 flex flex-wrap items-center gap-4 text-sm">
            {roster.map((p) => (
              <label key={p.id} className="flex min-h-11 items-center gap-2">
                <input
                  type="checkbox"
                  checked={selected.includes(p.id)}
                  onChange={() => toggle(p.id)}
                  className="size-5 accent-ink-navy dark:accent-paper"
                />
                {p.name}
              </label>
            ))}
          </div>
        </fieldset>

        <div>
          <label htmlFor="retire-residual" className={LABEL_CLS}>
            {t("plan.retire.residual")}
          </label>
          <div className="mt-1 flex items-center gap-2">
            <input
              id="retire-residual"
              type="number"
              {...RESIDUAL_INPUT[unit]}
              value={residual}
              onChange={(e) => setResidual(e.target.value)}
              // The request clamps (Run is a plain click), so the box shows the clamped value.
              onBlur={() => setResidual(String(clampResidual(Number(residual) || 0, unit)))}
              className={`${FIELD_CLS} mt-0 w-24`}
            />
            <select
              value={unit}
              onChange={(e) => {
                setUnit(e.target.value as ResidualUnit);
                // 500 euros is not 500 % of a salary: a new unit starts from nothing.
                setResidual("0");
              }}
              aria-label={t("plan.retire.residual")}
              className="border-input rounded border bg-transparent px-2 py-1 text-sm"
            >
              {UNITS.map((u) => (
                <option key={u} value={u}>
                  {t(`plan.retire.unit.${u}` as "plan.retire.unit.eur")}
                </option>
              ))}
            </select>
          </div>
        </div>

        <fieldset>
          <legend className={LABEL_CLS}>{t("plan.retire.mode")}</legend>
          <div className="mt-1 flex flex-wrap items-center gap-4 text-sm">
            <label className="flex min-h-11 items-center gap-2">
              <input
                type="radio"
                name="retire-mode"
                checked={solveMode}
                onChange={() => setSolveMode(true)}
              />{" "}
              {t("plan.retire.mode.solve")}
            </label>
            <label className="flex min-h-11 items-center gap-2">
              <input
                type="radio"
                name="retire-mode"
                checked={!solveMode}
                onChange={() => setSolveMode(false)}
              />{" "}
              {t("plan.retire.mode.test")}
            </label>
          </div>
        </fieldset>

        {solveMode ? (
          <div>
            <label htmlFor="retire-target" className={LABEL_CLS}>
              {t("plan.retire.target")}
            </label>
            <input
              id="retire-target"
              type="number"
              step="5"
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              className={FIELD_CLS}
            />
          </div>
        ) : (
          <div>
            <label htmlFor="retire-at" className={LABEL_CLS}>
              {t("plan.retire.atDate")}
            </label>
            <input
              id="retire-at"
              type="month"
              value={atMonth}
              onChange={(e) => setAtMonth(e.target.value)}
              className={`${FIELD_CLS} w-auto`}
            />
          </div>
        )}

        <Button
          type="button"
          onClick={run}
          disabled={mutation.isPending || selected.length === 0 || noOwnedIncome}
          variant="emphasis"
        >
          {mutation.isPending ? t("plan.retire.running") : t("plan.retire.run")}
        </Button>
      </div>
    </div>
  );
}
