/** The glidepath template: equity falls a step a year from a start share to an end share,
 * as yearly `rebalance` milestones, beside a twin that holds the start share. */
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useAccounts, usePeople } from "../../lib/api";
import { monthsFromNow, todayLocal } from "../../lib/dates";
import { useT } from "../../lib/i18n";
import { glidepathScenarios } from "../../lib/scenarioCompare";
import { LabelledInput, LabelledSelect, type TemplateFormProps } from "./templateForm";

/** Percentage points as typed, Dutch comma or dot; null unless a number from 0 to 100. */
function parsePct(text: string): number | null {
  if (text.trim() === "") return null;
  const n = Number(text.replace(",", "."));
  return Number.isFinite(n) && n >= 0 && n <= 100 ? n : null;
}

export function GlidepathForm({
  householdId,
  existingNames,
  onCreate,
  pending,
}: TemplateFormProps) {
  const t = useT();
  const accountsQuery = useAccounts();
  const people = usePeople().data ?? [];

  // The accounts a rebalance moves: liquid equity and bonds, pensions and locked money aside.
  const today = todayLocal();
  const investable = (accountsQuery.data ?? []).filter(
    (a) => (a.kind === "equity" || a.kind === "bond") && (!a.liquid_from || a.liquid_from <= today),
  );
  const sum = (kind: string) =>
    investable.filter((a) => a.kind === kind).reduce((s, a) => s + Number(a.manual_value ?? 0), 0);
  const equityNow = sum("equity");
  const total = equityNow + sum("bond");
  const currentPct = total > 0 ? Math.round((equityNow / total) * 1000) / 10 : 0;
  const currentText = String(currentPct).replace(".", ",");

  const [startText, setStartText] = useState<string | null>(null);
  const [endText, setEndText] = useState("40");
  const [timing, setTiming] = useState<"date" | "age">("date");
  const [startMonth, setStartMonth] = useState(() => monthsFromNow(12));
  const [personId, setPersonId] = useState<number | undefined>(undefined);
  const [ageText, setAgeText] = useState("55");
  const [yearsText, setYearsText] = useState("10");

  const hasBoth =
    investable.some((a) => a.kind === "equity") && investable.some((a) => a.kind === "bond");
  // Same refusal as the engine: a rebalance with no bond side has nowhere to put the rest.
  if (!accountsQuery.isLoading && !hasBoth) {
    return (
      <p className="text-ink-navy/70 dark:text-paper/60 mt-3 text-sm">
        {t("plan.scenarios.allocation.needsBoth")}
      </p>
    );
  }

  // Until the user types, the start share follows today's, which arrives with the accounts.
  const shownStart = startText ?? currentText;
  const startPct = parsePct(shownStart);
  const endPct = parsePct(endText);
  const years = Number(yearsText);
  const age = Number(ageText);
  const person = people.find((p) => p.id === personId) ?? people[0];
  const trigger =
    timing === "date"
      ? startMonth
        ? { onDate: `${startMonth}-01` }
        : null
      : person && Number.isInteger(age) && age > 0
        ? { personId: person.id, age }
        : null;
  const valid =
    startPct !== null &&
    endPct !== null &&
    Number.isInteger(years) &&
    years >= 1 &&
    years <= 60 &&
    trigger !== null;

  function submit() {
    if (startPct === null || endPct === null || trigger === null) return;
    const payloads = glidepathScenarios({ householdId, startPct, endPct, years, trigger });
    onCreate(payloads.filter((p) => !existingNames.has(p.name)));
  }

  return (
    <div className="mt-3 flex flex-wrap items-end gap-4">
      <LabelledInput
        id="glide-start"
        label={t("plan.scenarios.glidepath.startLabel")}
        type="text"
        inputMode="decimal"
        value={shownStart}
        onChange={(e) => setStartText(e.target.value)}
        aria-invalid={startPct === null}
      />
      <LabelledInput
        id="glide-end"
        label={t("plan.scenarios.glidepath.endLabel")}
        type="text"
        inputMode="decimal"
        value={endText}
        onChange={(e) => setEndText(e.target.value)}
        aria-invalid={endPct === null}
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
          value={startMonth}
          onChange={(e) => setStartMonth(e.target.value)}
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
      />

      <Button type="button" onClick={submit} disabled={pending || !valid} variant="emphasis">
        {t("plan.scenarios.glidepath.addButton")}
      </Button>

      <p className="text-ink-navy/70 dark:text-paper/50 w-full max-w-prose text-xs">
        {t("plan.scenarios.glidepath.hint").replace("{current}", `${currentText}%`)}
      </p>
    </div>
  );
}
