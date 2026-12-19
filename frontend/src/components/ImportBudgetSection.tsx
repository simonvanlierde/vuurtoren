/** Import from Actual Budget: pick an export, map each account, bring spending in as
 * expense flows. The preview writes nothing; Apply writes every mapped row in one
 * transaction, so a refused row leaves the household as it was. */
import { type ChangeEvent, useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  type Account,
  type AccountKind,
  type ActualApplyIn,
  type ActualPreview,
  type Household,
  OWNER_TAXED_TREATMENTS,
  useAccounts,
  useActualPreview,
  useApplyActual,
  useCashFlows,
  usePricePoints,
  useTaxConfig,
} from "../lib/api";
import { apiErrorText } from "../lib/fieldErrors";
import { type Locale, type MsgKey, useLocale, useT } from "../lib/i18n";
import { formatCents, formatMoney, toCents } from "../lib/money";
import { treatmentLabel } from "./editor/AccountDrawer";
import { NativeSelect } from "./editor/fields";
import { DataTable } from "./ui/DataTable";

// No pension: a pension account needs an owner, which an Actual account does not name.
const KINDS: AccountKind[] = ["cash", "equity", "bond", "real_estate", "debt"];

/** "skip", "new", or "update:<account id>". */
export type Choice = { action: string; kind: AccountKind; treatment: string };
export type SpendingMode = "groups" | "total";

/** A closed account is skipped; an off-budget one is most often investments. */
export function defaultChoices(preview: ActualPreview): Record<string, Choice> {
  return Object.fromEntries(
    preview.accounts.map((a) => [
      a.id,
      { action: a.closed ? "skip" : "new", kind: a.offbudget ? "equity" : "cash", treatment: "" },
    ]),
  );
}

/** The server's limit, checked before the browser reads the whole file into memory. */
export const MAX_FILE_BYTES = 20 * 1024 * 1024;

/** Why a picked file is refused before it is read, or null. */
export const fileProblem = (size: number): MsgKey | null =>
  size > MAX_FILE_BYTES ? "import.actual.tooLarge" : null;

const fromCents = (cents: number) => (cents / 100).toFixed(2);

/** The expense flows an import writes, in cents. Only groups that spent more than they got
 * back count, in both modes, so the total is the sum of the groups listed. */
export function spendingFlows(
  preview: ActualPreview,
  mode: SpendingMode,
  totalLabel: string,
  uncategorizedLabel: string,
): { label: string; cents: number }[] {
  const groups = preview.spending
    .map((g) => ({ label: g.group ?? uncategorizedLabel, cents: toCents(g.monthly_average) }))
    .filter((g) => g.cents > 0);
  if (mode === "groups" || groups.length === 0) return groups;
  return [{ label: totalLabel, cents: groups.reduce((sum, g) => sum + g.cents, 0) }];
}

/** The apply request: one new account or one new value per mapped account, and the
 * expense flows of `spendingFlows`. */
export function applyBody(
  preview: ActualPreview,
  choices: Record<string, Choice>,
  mode: SpendingMode,
  householdId: number,
  totalLabel: string,
  uncategorizedLabel: string,
): ActualApplyIn {
  const body: Required<ActualApplyIn> = { new_accounts: [], updates: [], cash_flows: [] };
  for (const a of preview.accounts) {
    const c = choices[a.id];
    if (c?.action === "new") {
      body.new_accounts.push({
        household_id: householdId,
        name: a.name,
        kind: c.kind,
        tax_treatment: c.treatment,
        manual_value: a.balance,
      });
    } else if (c?.action.startsWith("update:")) {
      body.updates.push({ account_id: Number(c.action.slice(7)), manual_value: a.balance });
    }
  }
  for (const f of spendingFlows(preview, mode, totalLabel, uncategorizedLabel)) {
    body.cash_flows.push({
      household_id: householdId,
      label: f.label,
      kind: "expense",
      amount_monthly: fromCents(f.cents),
    });
  }
  return body;
}

function readBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const url = String(reader.result);
      resolve(url.slice(url.indexOf(",") + 1));
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function monthName(iso: string, locale: Locale) {
  return new Date(`${iso}T00:00:00`).toLocaleDateString(locale === "nl" ? "nl-NL" : "en-GB", {
    month: "long",
    year: "numeric",
  });
}

/** `focusHeading`: the start screen's import path landed here, so the heading takes focus
 * (once the household it needs exists, which is when this mounts). */
export function ImportBudgetSection({
  household,
  focusHeading = false,
}: {
  household: Household;
  focusHeading?: boolean;
}) {
  const t = useT();
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focusHeading) headingRef.current?.focus();
  }, [focusHeading]);
  const [locale] = useLocale();
  const preview = useActualPreview();
  const apply = useApplyActual();
  const accounts = useAccounts();
  const pricePoints = usePricePoints();
  const cashFlows = useCashFlows();
  const taxConfig = useTaxConfig(household.tax_country, new Date().getFullYear());
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [mode, setMode] = useState<SpendingMode>("groups");
  const [fileError, setFileError] = useState<MsgKey | null>(null);
  const modeName = useId();
  const hintId = useId();

  const data = preview.data;
  // An Actual account names no owner, and these treatments need one.
  const treatments = (taxConfig.data?.valid_treatments ?? []).filter(
    (v) => !OWNER_TAXED_TREATMENTS.includes(v),
  );
  // The projection opens on an account's latest price point, so only a manual account
  // without any takes a balance (the server refuses the rest).
  const priced = new Set((pricePoints.data ?? []).map((p) => p.account_id));
  const targets = (accounts.data ?? []).filter(
    (a: Account) =>
      a.household_id === household.id && a.price_source === "manual" && !priced.has(a.id),
  );
  const expenses = (cashFlows.data ?? []).filter(
    (f) => f.household_id === household.id && f.kind === "expense",
  ).length;
  const unmapped = Object.values(choices).some((c) => c.action === "new" && !c.treatment);

  function onFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = ""; // let the same file be re-picked after an error
    if (!file) return;
    apply.reset();
    preview.reset();
    const problem = fileProblem(file.size);
    setFileError(problem);
    if (problem) return;
    readBase64(file)
      .then((b64) => preview.mutate(b64, { onSuccess: (p) => setChoices(defaultChoices(p)) }))
      .catch(() => setFileError("import.actual.readError"));
  }

  function choose(id: string, patch: Partial<Choice>) {
    setChoices((c) => ({ ...c, [id]: { ...c[id], ...patch } }));
  }

  function onApply() {
    if (!data || unmapped) return;
    const body = applyBody(
      data,
      choices,
      mode,
      household.id,
      t("import.actual.spendingTotal"),
      t("import.actual.uncategorized"),
    );
    apply.mutate(body, { onSuccess: () => preview.reset() });
  }

  const done = apply.data;
  const flowsFor = (m: SpendingMode) =>
    data
      ? spendingFlows(data, m, t("import.actual.spendingTotal"), t("import.actual.uncategorized"))
      : [];
  const groups = flowsFor("groups");
  const total = flowsFor("total")[0]?.cents ?? 0;
  const picked = (id: string) =>
    new Set(
      Object.entries(choices)
        .filter(([other]) => other !== id)
        .map(([, c]) => c.action),
    );
  const alerts = [
    fileError ? t(fileError) : null,
    // The server's reason is English; the lead says what happened in the UI's language.
    preview.isError ? `${t("import.actual.unreadable")} ${apiErrorText(preview.error)}` : null,
    apply.isError ? apiErrorText(apply.error) : null,
  ].filter((a) => a !== null);

  return (
    <section className="space-y-3">
      <h2 ref={headingRef} tabIndex={-1} className="font-display text-lg">
        {t("import.actual.title")}
      </h2>
      <p className="max-w-prose text-sm text-ink-navy/70 dark:text-paper/70">
        {t("import.actual.intro")}
      </p>
      {/* The input is sr-only, so the label draws the focus the input receives. */}
      <label className="inline-flex h-8 min-h-11 cursor-pointer items-center rounded-lg border border-ink-navy px-2.5 text-sm font-medium sm:min-h-0 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-ring dark:border-paper">
        {preview.isPending ? t("import.actual.reading") : t("import.actual.pick")}
        <input type="file" accept=".zip,application/zip" onChange={onFile} className="sr-only" />
      </label>
      {/* Both live regions stay mounted, so a screen reader hears the text that fills them. */}
      <div role="alert" className="space-y-1 text-sm text-brick">
        {alerts.map((a) => (
          <p key={a}>{a}</p>
        ))}
      </div>
      <p role="status" className="text-sm text-ink-navy/70 dark:text-paper/70">
        {done
          ? t("import.actual.done", {
              created: done.accounts_created,
              updated: done.accounts_updated,
              flows: done.cash_flows_created,
            })
          : data?.currency
            ? t("import.actual.currency", { code: data.currency })
            : ""}
      </p>

      {data && (
        <div className="space-y-4">
          {data.budget_name && <p className="text-sm font-medium">{data.budget_name}</p>}
          <DataTable
            caption={t("import.actual.accounts")}
            rows={data.accounts}
            rowKey={(a) => a.id}
            columns={[
              { header: t("import.actual.account"), title: true, cell: (a) => a.name },
              {
                header: t("import.actual.balance"),
                numeric: true,
                gapBefore: true,
                cell: (a) => <span className="tabular-nums">{formatMoney(a.balance)}</span>,
              },
              {
                header: t("import.actual.action"),
                gapBefore: true,
                cell: (a) => (
                  <NativeSelect
                    aria-label={`${t("import.actual.action")}: ${a.name}`}
                    className="w-auto"
                    value={choices[a.id]?.action ?? "skip"}
                    onChange={(e) => choose(a.id, { action: e.target.value })}
                  >
                    <option value="skip">{t("import.actual.skip")}</option>
                    <option value="new">{t("import.actual.new")}</option>
                    {targets
                      .filter((acc) => !picked(a.id).has(`update:${acc.id}`))
                      .map((acc) => (
                        <option key={acc.id} value={`update:${acc.id}`}>
                          {t("import.actual.update").replace("{name}", acc.name)}
                        </option>
                      ))}
                  </NativeSelect>
                ),
              },
              {
                header: t("editor.account.kind"),
                cell: (a) =>
                  choices[a.id]?.action === "new" && (
                    <NativeSelect
                      aria-label={`${t("editor.account.kind")}: ${a.name}`}
                      className="w-auto"
                      value={choices[a.id].kind}
                      onChange={(e) => choose(a.id, { kind: e.target.value as AccountKind })}
                    >
                      {KINDS.map((k) => (
                        <option key={k} value={k}>
                          {t(`today.kind.${k}`)}
                        </option>
                      ))}
                    </NativeSelect>
                  ),
              },
              {
                header: t("editor.account.treatment"),
                cell: (a) =>
                  choices[a.id]?.action === "new" && (
                    <NativeSelect
                      aria-label={`${t("editor.account.treatment")}: ${a.name}`}
                      className="w-auto"
                      value={choices[a.id].treatment}
                      aria-invalid={!choices[a.id].treatment || undefined}
                      onChange={(e) => choose(a.id, { treatment: e.target.value })}
                      required
                    >
                      <option value="">{t("editor.account.treatmentChoose")}</option>
                      {treatments.map((v) => (
                        <option key={v} value={v}>
                          {treatmentLabel(v, t)}
                        </option>
                      ))}
                    </NativeSelect>
                  ),
              },
            ]}
          />

          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">{t("import.actual.spending")}</legend>
            {data.first_month && data.last_month ? (
              <p className="text-sm text-ink-navy/70 dark:text-paper/70">
                {t("import.actual.window")
                  .replace("{months}", String(data.months))
                  .replace("{from}", monthName(data.first_month, locale))
                  .replace("{to}", monthName(data.last_month, locale))}
              </p>
            ) : (
              <p className="text-sm text-ink-navy/70 dark:text-paper/70">
                {t("import.actual.noWindow")}
              </p>
            )}
            {(["groups", "total"] as const).map((m) => (
              <label key={m} className="flex min-h-11 w-fit items-center gap-2 text-sm">
                <input
                  type="radio"
                  name={modeName}
                  checked={mode === m}
                  onChange={() => setMode(m)}
                  className="size-5 accent-ink-navy dark:accent-paper"
                />
                {m === "total"
                  ? t("import.actual.mode.total", { amount: formatCents(total) })
                  : t("import.actual.mode.groups")}
              </label>
            ))}
            <ul className="space-y-1 text-sm">
              {groups.map((g) => (
                <li key={g.label} className="flex justify-between gap-4">
                  <span>{g.label}</span>
                  <span className="tabular-nums">
                    {formatCents(g.cents)} {t("import.actual.perMonth")}
                  </span>
                </li>
              ))}
            </ul>
          </fieldset>

          <p className="max-w-prose text-xs text-ink-navy/70 dark:text-paper/60">
            {t("import.actual.notImported").replace(
              "{inflow}",
              formatMoney(data.uncategorized_inflow_monthly_average),
            )}
          </p>
          {expenses > 0 && groups.length > 0 && (
            <p className="max-w-prose text-sm text-ink-navy/70 dark:text-paper/70">
              {t("import.actual.existingFlows", { count: expenses })}
            </p>
          )}
          <Button
            type="button"
            variant="emphasis"
            onClick={onApply}
            // aria-disabled, not disabled: the button stays in the tab order and names the
            // hint that says what is missing.
            aria-disabled={unmapped || undefined}
            aria-describedby={unmapped ? hintId : undefined}
            disabled={apply.isPending}
            className="aria-disabled:opacity-50"
          >
            {t("import.actual.apply")}
          </Button>
          {unmapped && (
            <p id={hintId} className="text-xs text-ink-navy/70 dark:text-paper/60">
              {t("import.actual.chooseTreatment")}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
