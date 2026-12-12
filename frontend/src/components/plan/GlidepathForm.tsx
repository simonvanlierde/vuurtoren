/** The glidepath template: equity falls a step a year from a start share to an end share,
 * as yearly `rebalance` milestones, beside a twin that holds the start share. */
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useAccounts, useHouseholds, usePeople, usePricePoints } from "../../lib/api";
import { todayLocal } from "../../lib/dates";
import { useT } from "../../lib/i18n";
import {
  equitySharePct,
  glidepathProblem,
  glidepathScenarios,
  parseSharePct,
  rebalances,
} from "../../lib/scenarioCompare";
import { LabelledInput, LabelledSelect, type TemplateFormProps } from "./templateForm";

/** YYYY-MM of `birth_date` plus `years`: the month an age-timed milestone fires. */
const birthdayMonth = (birthDate: string, years: number): string =>
  `${Number(birthDate.slice(0, 4)) + years}-${birthDate.slice(5, 7)}`;

export function GlidepathForm({
  householdId,
  existingNames,
  onCreate,
  pending,
}: TemplateFormProps) {
  const t = useT();
  const accountsQuery = useAccounts();
  const points = usePricePoints().data ?? [];
  const household = useHouseholds().data?.find((h) => h.id === householdId);
  const people = (usePeople().data ?? []).filter((p) => p.household_id === householdId);
  const accounts = (accountsQuery.data ?? []).filter((a) => a.household_id === householdId);

  const thisMonth = todayLocal().slice(0, 7);
  const [startText, setStartText] = useState<string | null>(null);
  const [endText, setEndText] = useState("40");
  const [timing, setTiming] = useState<"date" | "age">("date");
  const [startMonth, setStartMonth] = useState(thisMonth);
  const [personId, setPersonId] = useState<number | undefined>(undefined);
  const [ageText, setAgeText] = useState("55");
  const [yearsText, setYearsText] = useState("10");
  const [skipped, setSkipped] = useState<string[]>([]);

  // Same refusal as the engine: a rebalance with no bond side has nowhere to put the rest.
  const moved = accounts.filter(rebalances);
  const hasBoth = moved.some((a) => a.kind === "equity") && moved.some((a) => a.kind === "bond");
  if (!accountsQuery.isLoading && !hasBoth) {
    return (
      <p className="text-ink-navy/70 dark:text-paper/60 mt-3 text-sm">
        {t("plan.scenarios.allocation.needsBoth")}
      </p>
    );
  }

  const person = people.find((p) => p.id === personId) ?? people[0];
  const age = /^\d+$/.test(ageText.trim()) ? Number(ageText) : null;
  const firstMonth =
    timing === "date"
      ? startMonth || null
      : person?.birth_date && age !== null
        ? birthdayMonth(person.birth_date, age)
        : null;
  // The projection ends in the youngest person's life-expectancy birthday month.
  const youngest = people
    .map((p) => p.birth_date)
    .filter((d): d is string => Boolean(d))
    .sort()
    .at(-1);
  const endMonth =
    household && youngest ? birthdayMonth(youngest, household.life_expectancy_age) : null;

  // Today's share of what will be liquid when the glide starts; empty when that is nothing.
  const current = equitySharePct(accounts, points, `${firstMonth ?? thisMonth}-01`);
  const currentText = current === null ? "" : String(current).replace(".", ",");
  const shownStart = startText ?? currentText;
  const years = /^\d+$/.test(yearsText.trim()) ? Number(yearsText) : Number.NaN;
  const problem = glidepathProblem({
    startText: shownStart,
    endText,
    years,
    firstMonth,
    thisMonth,
    endMonth,
  });
  const errorFor = (field: "start" | "end" | "when" | "years") =>
    problem?.field === field ? t(problem.key) : undefined;

  function submit() {
    const startPct = parseSharePct(shownStart);
    const endPct = parseSharePct(endText);
    if (problem || startPct === null || endPct === null || firstMonth === null) return;
    const trigger =
      timing === "date"
        ? { onDate: `${firstMonth}-01` }
        : { personId: person.id, personName: person.name, age: age ?? 0 };
    const payloads = glidepathScenarios({ householdId, startPct, endPct, years, trigger }, t);
    setSkipped(payloads.filter((p) => existingNames.has(p.name)).map((p) => p.name));
    onCreate(payloads.filter((p) => !existingNames.has(p.name)));
  }

  return (
    <div className="mt-3 flex flex-wrap items-start gap-4">
      <LabelledInput
        id="glide-start"
        label={t("plan.scenarios.glidepath.startLabel")}
        type="text"
        inputMode="decimal"
        value={shownStart}
        onChange={(e) => setStartText(e.target.value)}
        error={errorFor("start")}
      />
      <LabelledInput
        id="glide-end"
        label={t("plan.scenarios.glidepath.endLabel")}
        type="text"
        inputMode="decimal"
        value={endText}
        onChange={(e) => setEndText(e.target.value)}
        error={errorFor("end")}
      />

      <LabelledSelect
        id="glide-timing"
        label={t("plan.scenarios.glidepath.triggerLabel")}
        value={timing}
        onChange={(e) => setTiming(e.target.value as "date" | "age")}
      >
        <option value="date">{t("editor.milestone.timing.date")}</option>
        <option value="age" disabled={people.length === 0}>
          {t("editor.milestone.timing.age")}
        </option>
      </LabelledSelect>
      {timing === "date" ? (
        <LabelledInput
          id="glide-month"
          label={t("plan.scenarios.glidepath.monthLabel")}
          type="month"
          min={thisMonth}
          value={startMonth}
          onChange={(e) => setStartMonth(e.target.value)}
          error={errorFor("when")}
        />
      ) : (
        <>
          <LabelledSelect
            id="glide-person"
            label={t("editor.milestone.agePerson")}
            value={person?.id}
            onChange={(e) => setPersonId(Number(e.target.value))}
          >
            {people.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </LabelledSelect>
          <LabelledInput
            id="glide-age"
            label={t("editor.milestone.ageYears")}
            type="number"
            step="1"
            value={ageText}
            onChange={(e) => setAgeText(e.target.value)}
            error={errorFor("when")}
          />
        </>
      )}

      <LabelledInput
        id="glide-years"
        label={t("plan.scenarios.glidepath.yearsLabel")}
        type="number"
        step="1"
        min="1"
        value={yearsText}
        onChange={(e) => setYearsText(e.target.value)}
        error={errorFor("years")}
      />

      <Button
        type="button"
        className="mt-5"
        onClick={submit}
        disabled={pending || problem !== null}
        variant="emphasis"
      >
        {t("plan.scenarios.glidepath.addButton")}
      </Button>

      <p role="status" className="w-full max-w-prose text-sm empty:hidden">
        {skipped.length > 0 &&
          t("plan.scenarios.glidepath.skipped").replace("{names}", skipped.join("; "))}
      </p>

      <p className="text-ink-navy/70 dark:text-paper/50 w-full max-w-prose text-xs">
        {t("plan.scenarios.glidepath.hint").replace(
          "{current}",
          current === null ? "—" : `${currentText}%`,
        )}
      </p>
    </div>
  );
}
