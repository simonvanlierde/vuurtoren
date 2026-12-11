/** The dismissible getting-started card: five steps that check themselves
 * off as data appears. Never blocks anything, and hides once every step is done. The
 * last one asks when you stop working: without a Retire milestone the salary runs to the
 * end of the plan, which never draws down, so the FI date answers nothing. */
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useAccounts, useCashFlows, useHouseholds, useMilestones, usePeople } from "../lib/api";
import { type MsgKey, useT } from "../lib/i18n";
import { readStored, writeStored } from "../lib/storage";
import { NEW_MILESTONE_HASH } from "../lib/useHash";

const DISMISS_KEY = "vuurtoren-getting-started-dismissed";

/** Which steps are done, in order: each needs the ones before it (an account needs a
 * household, a Retire milestone needs a person). */
export function gettingStartedSteps(data: {
  households: readonly unknown[];
  people: readonly unknown[];
  accounts: readonly unknown[];
  cashFlows: readonly unknown[];
  milestones: readonly { params: { type: string } }[];
}) {
  return [
    { key: "household", done: data.households.length > 0 },
    { key: "people", done: data.people.length > 0 },
    { key: "accounts", done: data.accounts.length > 0 },
    { key: "flows", done: data.cashFlows.length > 0 },
    { key: "retire", done: data.milestones.some((m) => m.params.type === "retire") },
  ] as const;
}

export function GettingStarted({ onAddAccount }: { onAddAccount: () => void }) {
  const t = useT();
  const [dismissed, setDismissed] = useState(() => readStored(DISMISS_KEY) === "1");
  const households = useHouseholds();
  const people = usePeople();
  const accounts = useAccounts();
  const cashFlows = useCashFlows();
  const milestones = useMilestones();

  if (dismissed) return null;
  // Wait for data: a flash of "0 of 5" on a seeded DB would be noise.
  if (!households.data || !people.data || !accounts.data || !cashFlows.data || !milestones.data)
    return null;

  const go = (hash: string) => () => {
    window.location.hash = hash;
  };
  const actions: Record<string, () => void> = {
    household: go("#settings"),
    people: go("#settings"),
    accounts: onAddAccount,
    flows: go("#flows"),
    retire: go(NEW_MILESTONE_HASH),
  };
  const steps = gettingStartedSteps({
    households: households.data,
    people: people.data,
    accounts: accounts.data,
    cashFlows: cashFlows.data,
    milestones: milestones.data,
  }).map((s) => ({ ...s, label: t(`start.${s.key}` as MsgKey), action: actions[s.key] }));
  if (steps.every((s) => s.done)) return null;

  // Steps are sequential: everything after the first undone step needs its
  // predecessors (an account needs a household), so only the first undone one
  // gets an active button.
  const firstUndone = steps.findIndex((s) => !s.done);

  return (
    <section
      aria-labelledby="getting-started-heading"
      className="rounded border border-ink-navy/15 p-4 dark:border-paper/15"
    >
      <div className="flex items-baseline justify-between">
        <h2 id="getting-started-heading" className="font-display text-lg">
          {t("start.title")}
        </h2>
        <Button
          type="button"
          onClick={() => {
            writeStored(DISMISS_KEY, "1");
            setDismissed(true);
          }}
          variant="link"
          className="text-foreground/60"
        >
          {t("start.dismiss")}
        </Button>
      </div>
      <ol className="mt-3 space-y-2">
        {steps.map((step, i) => (
          <li key={step.key} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
            <span
              aria-hidden="true"
              className={step.done ? "text-sea-green" : "text-ink-navy/70 dark:text-paper/40"}
            >
              {step.done ? "✓" : "○"}
            </span>
            <span className={step.done ? "line-through opacity-60" : ""}>
              {step.label}
              {step.done && <span className="sr-only"> {t("start.done")}</span>}
            </span>
            {!step.done && i === firstUndone && (
              <Button type="button" onClick={step.action} variant="outline" size="xs">
                {t("start.go")}
              </Button>
            )}
            {step.key === "retire" && !step.done && (
              <span className="basis-full pl-7 text-xs text-ink-navy/70 dark:text-paper/60">
                {t("start.aow")}
              </span>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}
