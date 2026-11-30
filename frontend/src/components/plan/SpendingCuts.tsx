/** "How much would I have to adapt": how many Monte Carlo runs the spending guardrail
 * cut, and for how long. Both figures carry the same weight: under a 20% band nearly
 * every long drawdown cuts at least once, so the months say more than the share. */
import type { MonteCarloResult } from "../../lib/api";
import { useT } from "../../lib/i18n";
import { formatPercent } from "../../lib/money";

export function SpendingCuts({ cuts }: { cuts: MonteCarloResult["spending_cuts"] }) {
  const t = useT();
  return (
    <section aria-labelledby="mc-cuts-heading">
      <h3
        id="mc-cuts-heading"
        className="text-ink-navy/70 dark:text-paper/60 text-sm tracking-wide uppercase"
      >
        {t("plan.onzekerheid.guardrail.heading")}
      </h3>
      <p className="text-ink-navy/70 dark:text-paper/70 mt-1 max-w-prose text-sm">
        {cuts.median_months === null
          ? t("plan.onzekerheid.guardrail.never")
          : emphasise(t("plan.onzekerheid.guardrail.sentence"), {
              share: formatPercent(cuts.share_of_runs),
              months: t("plan.onzekerheid.guardrail.months").replace(
                "{n}",
                String(Math.round(cuts.median_months)),
              ),
            })}
      </p>
    </section>
  );
}

/** `template` with each `{key}` replaced by its value in bold. */
function emphasise(template: string, values: Record<string, string>) {
  return template.split(/(\{\w+\})/).map((part, i) => {
    const key = part.slice(1, -1);
    // biome-ignore lint/suspicious/noArrayIndexKey: the split of a fixed template never reorders
    return part.startsWith("{") && key in values ? <strong key={i}>{values[key]}</strong> : part;
  });
}
