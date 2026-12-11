/** The wrapper every Recharts plot sits in, so a chart is one named thing to a screen
 * reader instead of a pile of unlabelled SVG.
 *
 * `role="img"` takes the SVG's contents out of the accessibility tree, which is the point
 * — but it takes anything else inside the element with it, so the spoken summary is a
 * SIBLING, never a child. Charts that already render their figures as visible prose
 * (a caption, a metrics table) pass no `summary`: repeating it would read twice.
 */
import type { ReactNode } from "react";
import { useT } from "../lib/i18n";

/** Which euros a money axis is in: start-date ("today's") or each year's own. */
export type Basis = "real" | "nominal";

/** The visible line that names a money chart's basis. */
export function ChartBasis({ basis }: { basis: Basis }) {
  const t = useT();
  return <p className="text-xs text-ink-navy/70 dark:text-paper/60">{t(`chart.basis.${basis}`)}</p>;
}

export function ChartFigure({
  label,
  summary,
  basis,
  className,
  children,
}: {
  label: string;
  /** The chart's key numbers as one line, e.g. "start € 250.000 · end € 1,2 mln". */
  summary?: string;
  /** Set on every chart with a money axis; shown above the plot and read with its name. */
  basis?: Basis;
  className?: string;
  children: ReactNode;
}) {
  const t = useT();
  return (
    <>
      {basis && <ChartBasis basis={basis} />}
      <div
        className={className}
        role="img"
        aria-label={basis ? `${label}, ${t(`chart.basis.${basis}`).toLowerCase()}` : label}
      >
        {children}
      </div>
      {summary && <p className="sr-only">{summary}</p>}
    </>
  );
}
