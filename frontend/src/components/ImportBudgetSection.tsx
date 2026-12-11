/** Import from Actual Budget: pick an export, map each account, bring spending in as
 * expense flows. The preview writes nothing; Apply writes every mapped row in one
 * transaction, so a refused row leaves the household as it was. */
import { type ChangeEvent, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  type Account,
  type AccountKind,
  type ActualApplyIn,
  type ActualPreview,
  type Household,
  useAccounts,
  useActualPreview,
  useApplyActual,
  useTaxConfig,
} from "../lib/api";
import { apiErrorText } from "../lib/fieldErrors";
import { type Locale, useLocale, useT } from "../lib/i18n";
import { formatMoney, toCents } from "../lib/money";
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

const fromCents = (cents: number) => (cents / 100).toFixed(2);

/** The apply request: one new account or one new value per mapped account, and spending
 * as one EXPENSE flow per group, or their net total. A group that refunded more than it
 * spent, or a total that is not positive, adds no flow. */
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
  const flow = (label: string, cents: number) =>
    cents > 0 &&
    body.cash_flows.push({
      household_id: householdId,
      label,
      kind: "expense",
      amount_monthly: fromCents(cents),
    });
  if (mode === "total") {
    flow(
      totalLabel,
      preview.spending.reduce((sum, g) => sum + toCents(g.monthly_average), 0),
    );
  } else {
    for (const g of preview.spending)
      flow(g.group ?? uncategorizedLabel, toCents(g.monthly_average));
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

export function ImportBudgetSection({ household }: { household: Household }) {
  const t = useT();
  const [locale] = useLocale();
  const preview = useActualPreview();
  const apply = useApplyActual();
  const accounts = useAccounts();
  const taxConfig = useTaxConfig(household.tax_country, new Date().getFullYear());
  const [choices, setChoices] = useState<Record<string, Choice>>({});
  const [mode, setMode] = useState<SpendingMode>("groups");
  const [readError, setReadError] = useState(false);
  const modeName = useId();

  const data = preview.data;
  const treatments = taxConfig.data?.valid_treatments ?? [];
  // A fetched-price account's value comes from its quote, so only manual ones take a balance.
  const targets = (accounts.data ?? []).filter(
    (a: Account) => a.household_id === household.id && a.price_source === "manual",
  );
  const unmapped = Object.values(choices).some((c) => c.action === "new" && !c.treatment);

  function onFile(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = ""; // let the same file be re-picked after an error
    if (!file) return;
    setReadError(false);
    apply.reset();
    readBase64(file)
      .then((b64) => preview.mutate(b64, { onSuccess: (p) => setChoices(defaultChoices(p)) }))
      .catch(() => setReadError(true));
  }

  function choose(id: string, patch: Partial<Choice>) {
    setChoices((c) => ({ ...c, [id]: { ...c[id], ...patch } }));
  }

  function onApply() {
    if (!data) return;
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
  const spending = data?.spending.filter((g) => toCents(g.monthly_average) > 0) ?? [];

  return (
    <section className="space-y-3">
      <h2 className="font-display text-lg">{t("import.actual.title")}</h2>
      <p className="max-w-prose text-sm text-ink-navy/70 dark:text-paper/70">
        {t("import.actual.intro")}
      </p>
      {/* The input is sr-only, so the label draws the focus the input receives. */}
      <label className="inline-flex h-8 min-h-11 cursor-pointer items-center rounded-lg border border-ink-navy px-2.5 text-sm font-medium sm:min-h-0 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-ring dark:border-paper">
        {preview.isPending ? t("import.actual.reading") : t("import.actual.pick")}
        <input type="file" accept=".zip,application/zip" onChange={onFile} className="sr-only" />
      </label>
      {(readError || preview.isError) && (
        <p role="alert" className="text-sm text-brick">
          {readError ? t("import.actual.readError") : apiErrorText(preview.error)}
        </p>
      )}
      {done && (
        <p role="status" className="text-sm text-ink-navy/70 dark:text-paper/70">
          {t("import.actual.done")
            .replace("{created}", String(done.accounts_created))
            .replace("{updated}", String(done.accounts_updated))
            .replace("{flows}", String(done.cash_flows_created))}
        </p>
      )}

      {data && (
        <div className="space-y-4">
          {data.budget_name && <p className="text-sm font-medium">{data.budget_name}</p>}
          {data.warnings?.map((w) => (
            <p key={w} role="alert" className="text-sm text-brick">
              {w}
            </p>
          ))}
          <DataTable
            caption={t("import.actual.accounts")}
            rows={data.accounts}
            rowKey={(a) => a.id}
            columns={[
              { header: t("import.actual.account"), title: true, cell: (a) => a.name },
              {
                header: t("import.actual.balance"),
                numeric: true,
                cell: (a) => <span className="tabular-nums">{formatMoney(a.balance)}</span>,
              },
              {
                header: t("import.actual.action"),
                gapBefore: true,
                cell: (a) => (
                  <NativeSelect
                    aria-label={`${t("import.actual.action")}: ${a.name}`}
                    value={choices[a.id]?.action ?? "skip"}
                    onChange={(e) => choose(a.id, { action: e.target.value })}
                  >
                    <option value="skip">{t("import.actual.skip")}</option>
                    <option value="new">{t("import.actual.new")}</option>
                    {targets.map((acc) => (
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
                      value={choices[a.id].treatment}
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
                {t(`import.actual.mode.${m}`)}
              </label>
            ))}
            <ul className="space-y-1 text-sm">
              {spending.map((g) => (
                <li key={g.group ?? ""} className="flex justify-between gap-4">
                  <span>{g.group ?? t("import.actual.uncategorized")}</span>
                  <span className="tabular-nums">
                    {formatMoney(g.monthly_average)} {t("import.actual.perMonth")}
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
          {apply.isError && (
            <p role="alert" className="text-sm text-brick">
              {apiErrorText(apply.error)}
            </p>
          )}
          <Button
            type="button"
            variant="emphasis"
            onClick={onApply}
            disabled={unmapped || apply.isPending}
          >
            {t("import.actual.apply")}
          </Button>
          {unmapped && (
            <p className="text-xs text-ink-navy/70 dark:text-paper/60">
              {t("import.actual.chooseTreatment")}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
