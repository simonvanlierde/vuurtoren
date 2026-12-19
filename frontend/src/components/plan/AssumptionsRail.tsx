import { ChevronDown } from "lucide-react";
/** The Plan canvas's assumption rail: the three live assumptions plus the display
 * knobs, beside the chart from `lg` up and a collapsed sticky strip below it.
 *
 * Moving an assumption and watching the beam move is the product's core loop, so the
 * sliders sit beside the chart they drive rather than a fold below it.
 */
import { createContext, useContext, useEffect, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useT } from "../../lib/i18n";
import { formatPercent, parsePercentInput, percentInputText } from "../../lib/money";
import { FROM_LG, useMediaQuery } from "../../lib/useMediaQuery";
import { DEFAULT_PENSION_DRAW, type PensionDraw, type usePlanState } from "../../lib/usePlanState";
import { CheckboxField, Field, SelectField } from "../editor/fields";
import { ShareButton } from "./ShareButton";

const SliderReleaseContext = createContext<(() => void) | null>(null);

export function Assumption({
  label,
  value,
  min,
  max,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  onChange: (v: number) => void;
}) {
  const onRelease = useContext(SliderReleaseContext);
  const id = useId();
  const t = useT();
  const [text, setText] = useState(() => percentInputText(value));
  // Empty counts as unfinished, not wrong: clearing the box to retype is normal.
  const invalid = text.trim() !== "" && parsePercentInput(text) === null;
  // The alert waits for the first blur, so "-" or ",5" on the way to a number is not
  // announced as an error. The typed text stays, so the reader sees what was refused.
  const [touched, setTouched] = useState(false);
  const showError = invalid && touched;
  // Reformat only when the value has moved somewhere the typed text does not already
  // say: dragging the slider rewrites the box, but typing "3,50" is not snapped to "3,5"
  // under the cursor.
  useEffect(() => {
    setText((current) =>
      Math.abs((parsePercentInput(current) ?? Number.NaN) - value) < 1e-9
        ? current
        : percentInputText(value),
    );
  }, [value]);

  // Where the drag started, so a change reads as a transition rather than a silent
  // substitution. Pointer drags clear on release; a keyboard run clears on blur, so it
  // shows the whole distance travelled rather than the last arrow press.
  const [before, setBefore] = useState<number | null>(null);
  const release = () => {
    if (before !== null && before !== value) onRelease?.();
    setBefore(null);
  };

  return (
    <div>
      <div className="flex items-baseline justify-between gap-2">
        <label id={`${id}-label`} htmlFor={id} className="text-sm font-medium">
          {label}
        </label>
        <span className="flex items-baseline gap-0.5 text-sm tabular-nums">
          <Input
            id={id}
            type="text"
            inputMode="decimal"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              const parsed = parsePercentInput(e.target.value);
              // Clamped to the slider's own range: the box would otherwise send a typo
              // like 50% inflation straight into the request.
              if (parsed !== null) onChange(Math.min(max, Math.max(min, parsed)));
            }}
            onBlur={() => setTouched(true)}
            aria-invalid={invalid}
            aria-describedby={showError ? `${id}-msg` : undefined}
            className="w-16 px-1 text-right text-sm"
          />
          %
        </span>
      </div>
      {showError && (
        <p id={`${id}-msg`} role="alert" className="text-xs text-brick">
          {t("plan.assumptions.notAPercent")}
        </p>
      )}
      <input
        type="range"
        className="slider"
        aria-labelledby={`${id}-label`}
        min={min}
        max={max}
        step={0.001}
        value={value}
        aria-valuetext={`${percentInputText(value)}%`}
        onChange={(e) => onChange(Number(e.target.value))}
        onPointerDown={() => setBefore(value)}
        onPointerUp={release}
        onPointerCancel={() => setBefore(null)}
        onKeyDown={() => setBefore((b) => b ?? value)}
        onKeyUp={release}
        onBlur={release}
      />
      {/* Reserved, not conditional: a line appearing mid-drag would shove the slider
          under the pointer. */}
      <p aria-live="off" className="h-4 text-xs tabular-nums text-ink-navy/70 dark:text-paper/60">
        {before !== null && before !== value
          ? `${formatPercent(before)} → ${formatPercent(value)}`
          : ""}
      </p>
    </div>
  );
}

export function AssumptionsRail({ plan }: { plan: ReturnType<typeof usePlanState> }) {
  const t = useT();
  // A `<details>` cannot be forced open by CSS, so `lg` is read as a value here rather
  // than as a class. Below it the strip is collapsed and user-toggleable.
  const wide = useMediaQuery(FROM_LG);
  const [more, setMore] = useState(
    !plan.realTerms || plan.minEndNetWorth !== "" || plan.pensionDraw !== DEFAULT_PENSION_DRAW,
  );

  const rail = (
    <details
      open={wide || undefined}
      className="sticky top-0 z-20 order-first bg-paper px-4 lg:top-6 lg:order-last lg:w-72 lg:shrink-0 lg:pr-8 lg:pl-0 dark:bg-night-sea"
    >
      {/* The native disclosure triangle stays: it is the only cue that the strip opens. */}
      <summary className="flex min-h-11 cursor-pointer items-center gap-2 text-sm lg:hidden">
        <span className="font-medium">{t("plan.assumptions.heading")}</span>
        <span className="tabular-nums text-ink-navy/70 dark:text-paper/60">
          {[
            [t("plan.assumptions.inflation"), plan.inflation],
            [t("plan.assumptions.swr"), plan.swr],
            [t("plan.assumptions.houseShort"), plan.houseAppreciation],
          ]
            .map(([label, v]) => `${label} ${formatPercent(v as number)}`)
            .join(" · ")}
        </span>
      </summary>
      <section
        aria-labelledby="assumptions-heading"
        className="space-y-3 border-t border-ink-navy/10 pt-3 pb-4 lg:border-0 lg:pt-0 dark:border-paper/10"
      >
        <h2
          id="assumptions-heading"
          className="sr-only text-sm uppercase tracking-wide lg:not-sr-only lg:text-ink-navy/70 dark:lg:text-paper/60"
        >
          {t("plan.assumptions.heading")}
        </h2>
        <Assumption
          label={t("plan.assumptions.inflation")}
          value={plan.inflation}
          min={0}
          max={0.06}
          onChange={plan.setInflation}
        />
        <Assumption
          label={t("plan.assumptions.swr")}
          value={plan.swr}
          min={0.02}
          max={0.08}
          onChange={plan.setSwr}
        />
        <Assumption
          label={t("plan.assumptions.houseAppreciation")}
          value={plan.houseAppreciation}
          min={0}
          max={0.06}
          onChange={plan.setHouseAppreciation}
        />
        <CheckboxField
          label={t("plan.assumptions.guardrail")}
          checked={plan.guardrail}
          onChange={plan.setGuardrail}
          hint={t("plan.assumptions.guardrailHint")}
        />
        {plan.guardrail && (
          <>
            <Assumption
              label={t("plan.assumptions.guardrailBand")}
              value={plan.guardrailBand}
              min={0}
              max={1}
              onChange={plan.setGuardrailBand}
            />
            <Assumption
              label={t("plan.assumptions.guardrailCut")}
              value={plan.guardrailCut}
              min={0}
              max={0.5}
              onChange={plan.setGuardrailCut}
            />
          </>
        )}
        {!plan.assumptionsAreDefault && (
          <Button type="button" onClick={plan.resetAssumptions} variant="outline">
            {t("plan.assumptions.reset")}
          </Button>
        )}
        {/* Set once and left alone, unlike the three sliders above: folded away so the rail
            asks for three decisions, and open from the start when one is already set. */}
        <details
          open={more}
          onToggle={(e) => setMore(e.currentTarget.open)}
          className="group space-y-3 border-t border-ink-navy/10 pt-3 dark:border-paper/10"
        >
          <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-2 text-sm font-medium [&::-webkit-details-marker]:hidden">
            {t("plan.assumptions.more")}
            <ChevronDown aria-hidden="true" className="size-4 shrink-0 group-open:rotate-180" />
          </summary>
          <CheckboxField
            label={t("plan.assumptions.realTerms")}
            checked={plan.realTerms}
            onChange={plan.setRealTerms}
            hint={t("plan.assumptions.realTermsHint")}
          />
          <Field
            kind="decimal"
            label={t("plan.assumptions.bequestFloor")}
            value={plan.minEndNetWorth}
            onChange={plan.setMinEndNetWorth}
            hint={t("plan.assumptions.bequestFloorHint")}
          />
          {plan.pensionPot && (
            <SelectField
              label={t("plan.assumptions.pensionDraw")}
              value={plan.pensionDraw}
              onChange={(v) => plan.setPensionDraw(v as PensionDraw)}
              options={[
                { value: "alongside", label: t("plan.assumptions.pensionDrawAlongside") },
                { value: "first", label: t("plan.assumptions.pensionDrawFirst") },
                { value: "last", label: t("plan.assumptions.pensionDrawLast") },
              ]}
              hint={t("plan.assumptions.pensionDrawHint")}
            />
          )}
          <ShareButton plan={plan} />
        </details>
      </section>
    </details>
  );
  return <SliderReleaseContext value={plan.markReleased}>{rail}</SliderReleaseContext>;
}
