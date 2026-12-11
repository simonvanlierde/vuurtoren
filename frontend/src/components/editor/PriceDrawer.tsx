/** "Koers/waarde vastleggen": a per-unit price for unit-holding accounts,
 * a direct EUR value for everything else. FX happens server-side. */
import { useState } from "react";
import { type Account, useRecordManualPrice } from "../../lib/api";
import { todayLocal } from "../../lib/dates";
import { NO_ERRORS, parseApiError } from "../../lib/fieldErrors";
import { useLocale, useT } from "../../lib/i18n";
import { parseAmountInput } from "../../lib/money";
import { PYODIDE } from "../../pyodide/flag";
import { EditorDrawer } from "./EditorDrawer";
import { Field } from "./fields";

export function PriceDrawer({
  open,
  onOpenChange,
  account,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  account: Account;
}) {
  const t = useT();
  const [locale] = useLocale();
  const record = useRecordManualPrice();
  const [onDate, setOnDate] = useState(todayLocal);
  const [amount, setAmount] = useState("");
  const perUnit = account.units != null;
  const errors = record.isError ? parseApiError(record.error) : NO_ERRORS;

  function save() {
    // The field refuses text that does not parse, so the fallback is never sent.
    const typed = parseAmountInput(amount, locale) ?? amount;
    record.mutate(
      {
        account_id: account.id,
        date: onDate,
        ...(perUnit ? { price: typed } : { value: typed }),
      },
      { onSuccess: () => onOpenChange(false) },
    );
  }

  return (
    <EditorDrawer
      open={open}
      onOpenChange={onOpenChange}
      title={`${t("editor.price.title")} — ${account.name}`}
      saving={record.isPending}
      error={errors.general}
      onSubmit={save}
    >
      <Field
        kind="decimal"
        label={
          perUnit
            ? `${t("editor.price.perUnit")} (${account.currency})`
            : t("editor.price.valueEur")
        }
        value={amount}
        onChange={setAmount}
        required
        autoFocus
        error={errors.fields.price ?? errors.fields.value}
        hint={
          perUnit && account.currency !== "EUR"
            ? t(PYODIDE ? "editor.price.fxNoteBrowser" : "editor.price.fxNote")
            : undefined
        }
      />
      <Field
        kind="date"
        label={t("editor.price.date")}
        value={onDate}
        onChange={setOnDate}
        required
      />
    </EditorDrawer>
  );
}
