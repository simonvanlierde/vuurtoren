/** "How much would I have to adapt": how many Monte Carlo runs the spending guardrail
 * cut, and for how long. */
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
          : t("plan.onzekerheid.guardrail.sentence")
              .replace("{share}", formatPercent(cuts.share_of_runs))
              .replace("{months}", String(Math.round(cuts.median_months)))}
      </p>
    </section>
  );
}
