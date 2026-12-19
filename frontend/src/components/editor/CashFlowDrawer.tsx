/** Create/edit drawer for a recurring cash flow. While an existing
 * flow's draft edits, the Flows chart re-runs as a dry-run via inline overrides —
 * a `cash_flows` patch, nothing persisted. */
import { useEffect, useState } from "react";
import {
  type Account,
  type CashFlow,
  type CashFlowIn,
  type CashFlowKind,
  cashFlowApi,
  type InlineOverrides,
  type Person,
  type ProjectionResponse,
} from "../../lib/api";
import { type Locale, useLocale, useT } from "../../lib/i18n";
import { amountInputText, formatEuros, parseAmountInput } from "../../lib/money";
import { EditorDrawer } from "./EditorDrawer";
import { CheckboxField, Field, SelectField } from "./fields";
import { useRecordEditor } from "./useRecordEditor";

const KINDS: CashFlowKind[] = ["income", "expense", "contribution"];
// The Dutch lijfrente: the one treatment whose premium the jaarruimte caps.
const LIJFRENTE = "nl.box1_pension";
const ROOM_YEARS = 5;

/** The target owner's jaarruimte for the first years of a lijfrente contribution, or null
 * when the flow is no premium into a lijfrente. `room` is the deterministic projection's
 * `contribution_room`, one column per year of `years`; run 0 is the only run. */
export function jaarruimteRows(
  kind: CashFlowKind,
  target: Account | undefined,
  startDate: string,
  years: number[],
  room: ProjectionResponse["contribution_room"] | undefined,
): { year: number; amount: number }[] | null {
  if (kind !== "contribution" || target?.tax_treatment !== LIJFRENTE) return null;
  const row = room?.[String(target.owner_person_id)]?.[0];
  if (!row) return null;
  const from = startDate === "" ? years[0] : Number(startDate.slice(0, 4));
  return years
    .map((year, i) => ({ year, amount: row[i] }))
    .filter((r) => r.year >= from && r.amount !== undefined)
    .slice(0, ROOM_YEARS);
}

interface Draft {
  label: string;
  kind: CashFlowKind;
  amount_monthly: string;
  owner: string;
  target: string;
  start_date: string;
  end_date: string;
  inflation_linked: boolean;
}

function toDraft(f: CashFlow | null): Draft {
  return {
    label: f?.label ?? "",
    kind: f?.kind ?? "expense",
    amount_monthly: f ? amountInputText(f.amount_monthly) : "",
    owner: f?.owner_person_id != null ? String(f.owner_person_id) : "",
    target: f?.target_account_id != null ? String(f.target_account_id) : "",
    start_date: f?.start_date ?? "",
    end_date: f?.end_date ?? "",
    inflation_linked: f?.inflation_linked ?? true,
  };
}

function toBody(d: Draft, householdId: number, locale: Locale): CashFlowIn {
  return {
    household_id: householdId,
    label: d.label,
    // The field refuses text that does not parse, so the fallback is never sent.
    amount_monthly: parseAmountInput(d.amount_monthly, locale) ?? d.amount_monthly,
    kind: d.kind,
    owner_person_id: d.owner === "" ? null : Number(d.owner),
    target_account_id: d.target === "" ? null : Number(d.target),
    start_date: d.start_date === "" ? null : d.start_date,
    end_date: d.end_date === "" ? null : d.end_date,
    inflation_linked: d.inflation_linked,
  };
}

export function CashFlowDrawer({
  open,
  onOpenChange,
  cashFlow,
  householdId,
  people,
  accounts,
  onPreview,
  roomYears = [],
  contributionRoom,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  cashFlow: CashFlow | null;
  householdId: number;
  people: Person[];
  accounts: Account[];
  onPreview: (o: InlineOverrides | null) => void;
  /** The projection's tax years, the columns of `contributionRoom`. */
  roomYears?: number[];
  contributionRoom?: ProjectionResponse["contribution_room"];
}) {
  const t = useT();
  const [locale] = useLocale();
  const [draft, setDraft] = useState<Draft>(() => toDraft(cashFlow));
  const editor = useRecordEditor(cashFlowApi, cashFlow);
  const { errors } = editor;

  function set<K extends keyof Draft>(key: K, value: Draft[K]) {
    setDraft((d) => ({ ...d, [key]: value }));
  }

  // Live preview (edit only): a complete draft becomes a cash_flows patch; an
  // incomplete one clears the preview instead of 400-ing per keystroke.
  const complete = draft.label !== "" && parseAmountInput(draft.amount_monthly, locale) !== null;
  const previewJson =
    cashFlow && complete
      ? JSON.stringify(
          (({ household_id: _hh, ...patch }) => patch)(toBody(draft, householdId, locale)),
        )
      : null;
  useEffect(() => {
    if (!cashFlow || previewJson == null) {
      onPreview(null);
      return;
    }
    onPreview({ cash_flows: { [cashFlow.id]: JSON.parse(previewJson) } });
  }, [cashFlow, previewJson, onPreview]);
  useEffect(() => () => onPreview(null), [onPreview]);

  const room = jaarruimteRows(
    draft.kind,
    accounts.find((a) => String(a.id) === draft.target),
    draft.start_date,
    roomYears,
    contributionRoom,
  );

  function save(andAnother = false) {
    const body = toBody(draft, householdId, locale);
    editor.save(body, () => (andAnother ? setDraft(toDraft(null)) : onOpenChange(false)));
  }

  return (
    <EditorDrawer
      open={open}
      onOpenChange={onOpenChange}
      title={cashFlow ? t("editor.flow.editTitle") : t("editor.flow.newTitle")}
      saving={editor.saving}
      error={errors.general}
      onSubmit={save}
      onDelete={cashFlow ? () => editor.remove(() => onOpenChange(false)) : undefined}
      addAnother={cashFlow == null}
    >
      <Field
        kind="text"
        label={t("editor.flow.label")}
        value={draft.label}
        onChange={(v) => set("label", v)}
        required
        autoFocus
        error={errors.fields.label}
      />
      <SelectField
        label={t("editor.flow.kind")}
        value={draft.kind}
        onChange={(v) => set("kind", v as CashFlowKind)}
        options={KINDS.map((k) => ({ value: k, label: t(`flows.kind.${k}`) }))}
        error={errors.fields.kind}
      />
      <Field
        kind="decimal"
        label={t("editor.flow.amount")}
        value={draft.amount_monthly}
        onChange={(v) => set("amount_monthly", v)}
        required
        error={errors.fields.amount_monthly}
      />
      <SelectField
        label={t("editor.flow.owner")}
        value={draft.owner}
        onChange={(v) => set("owner", v)}
        options={people.map((p) => ({ value: String(p.id), label: p.name }))}
        emptyLabel={t("editor.account.household")}
        error={errors.fields.owner_person_id}
      />
      <SelectField
        label={t("editor.flow.target")}
        value={draft.target}
        onChange={(v) => set("target", v)}
        options={accounts.map((a) => ({ value: String(a.id), label: a.name }))}
        emptyLabel="—"
        hint={t("editor.flow.targetHint")}
        error={errors.fields.target_account_id}
      />
      {room && room.length > 0 && (
        <div className="text-sm">
          <p className="font-medium">{t("editor.flow.jaarruimte")}</p>
          <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 tabular-nums">
            {room.map((r) => (
              <div key={r.year} className="contents">
                <dt>{r.year}</dt>
                <dd>{formatEuros(r.amount)}</dd>
              </div>
            ))}
          </dl>
          <p className="mt-1 text-ink-navy/70 dark:text-paper/60">
            {t("editor.flow.jaarruimteNote")}
          </p>
        </div>
      )}
      <Field
        kind="date"
        label={t("editor.flow.start")}
        value={draft.start_date}
        onChange={(v) => set("start_date", v)}
        error={errors.fields.start_date}
      />
      <Field
        kind="date"
        label={t("editor.flow.end")}
        value={draft.end_date}
        onChange={(v) => set("end_date", v)}
        error={errors.fields.end_date}
      />
      <CheckboxField
        label={t("editor.flow.indexed")}
        checked={draft.inflation_linked}
        onChange={(v) => set("inflation_linked", v)}
        hint={t("editor.flow.indexedHint")}
      />
    </EditorDrawer>
  );
}
