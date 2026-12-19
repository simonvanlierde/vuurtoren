/** The Plan canvas's shared state: assumptions sliders, tax-year overrides and the
 * request bodies they build, so every lens and the deck read and drive the same plan. */
import { useMemo, useState } from "react";
import {
  type Household,
  type InlineOverrides,
  OWNER_TAXED_TREATMENTS,
  type PlanRequestBody,
  type ProjectAssumptions,
  type ProjectRequestBody,
  useAccounts,
  useHouseholds,
} from "./api";
import { monthsAfter, todayLocal } from "./dates";
import { type Locale, useLocale } from "./i18n";
import { parseAmountInput } from "./money";
import { DEFAULT_REAL_TERMS, decodeShareState, encodeShareState, floorFieldText } from "./urlHash";
import { useDebouncedValue } from "./useDebouncedValue";
import { NEW_MILESTONE_HASH } from "./useHash";

// Server defaults (`AssumptionsIn` in `api/schemas.py`) — mirrored here only for the sliders'
// starting position; omitted fields in the request keep the server's own defaults.
// usePlanState.test.ts checks them against lib/openapi.json.
export const DEFAULT_INFLATION = 0.02;
export const DEFAULT_SWR = 0.04;
export const DEFAULT_HOUSE_APPRECIATION = 0.02;
export const DEFAULT_GUARDRAIL_BAND = 0.2;
export const DEFAULT_GUARDRAIL_CUT = 0.1;
export const DEFAULT_PENSION_DRAW = "alongside";

export type PensionDraw = NonNullable<ProjectAssumptions["pension_draw"]>;

/** Whether any account is a pot `pension_draw` orders: the engine's rule, PENSION by kind or
 * a wrapper every regime keeps out of the sweep (`OWNER_TAXED_TREATMENTS`). */
export const hasPensionPot = (accounts: { kind: string; tax_treatment: string }[]): boolean =>
  accounts.some((a) => a.kind === "pension" || OWNER_TAXED_TREATMENTS.includes(a.tax_treatment));

export type PlanInputs = {
  start: string;
  inflation: number;
  swr: number;
  houseAppreciation: number;
  guardrail: boolean;
  guardrailBand: number;
  guardrailCut: number;
  pensionDraw: PensionDraw;
  /** Live tax edits by tax year; a year with no fields sends nothing. */
  overrides: Record<number, Record<string, string>>;
  /** The edits are keyed by this country; with no household yet they are not sent. */
  taxCountry: string | undefined;
  previewOverrides: InlineOverrides | null;
};

/** The plan every analysis runs on: Solve, Sweep and Early retirement send it with their
 * own knobs. The Monte Carlo floor is not part of it; `withFloor` adds that. */
export function planRequest(p: PlanInputs): PlanRequestBody {
  const body: PlanRequestBody = {
    start: p.start,
    assumptions: {
      inflation: p.inflation,
      swr: p.swr,
      house_appreciation: p.houseAppreciation,
      // An off guardrail sends nothing, so the request is the one it was before.
      ...(p.guardrail && {
        spending_rule: "guardrail",
        guardrail_band: p.guardrailBand,
        guardrail_cut: p.guardrailCut,
      }),
      // The default order sends nothing, for the same reason.
      ...(p.pensionDraw !== DEFAULT_PENSION_DRAW && { pension_draw: p.pensionDraw }),
    },
  };
  // A drawer preview and live tax edits travel together as one unsaved scenario.
  if (p.previewOverrides) body.overrides = p.previewOverrides;
  const byYear = Object.fromEntries(
    Object.entries(p.overrides).filter(([, fields]) => Object.keys(fields).length > 0),
  );
  if (Object.keys(byYear).length > 0 && p.taxCountry) {
    body.overrides = { ...body.overrides, tax: { [p.taxCountry]: byYear } };
  }
  return body;
}

/** The bequest floor field as a number, or undefined for none (plain solvency). */
export function parseFloor(text: string, locale: Locale): number | undefined {
  const parsed = parseAmountInput(text, locale);
  return parsed === null ? undefined : Number(parsed);
}

export function withFloor(body: PlanRequestBody, floor: number | undefined): ProjectRequestBody {
  return floor === undefined ? body : { ...body, min_end_net_worth: floor };
}

/** A saved-scenario column: the API rejects `scenario_id` together with `overrides`, and
 * live edits must not leak into a saved scenario's column anyway. */
export function scenarioBody(request: ProjectRequestBody): ProjectRequestBody {
  const { overrides: _overrides, ...rest } = request;
  return rest;
}

export function usePlanState() {
  const households = useHouseholds();
  const accounts = useAccounts();
  const household: Household | undefined = households.data?.[0];

  const start = useMemo(() => monthsAfter(todayLocal(), 0), []);
  // A shared link seeds the assumption knobs
  // once on mount; from there the sliders own them. Read lazily so it happens exactly once.
  const [shared] = useState(() =>
    decodeShareState(typeof window === "undefined" ? "" : window.location.hash),
  );
  const [inflation, setInflation] = useState(shared.inflation ?? DEFAULT_INFLATION);
  const [swr, setSwr] = useState(shared.swr ?? DEFAULT_SWR);
  const [houseAppreciation, setHouseAppreciation] = useState(
    shared.houseAppreciation ?? DEFAULT_HOUSE_APPRECIATION,
  );
  // The spending guardrail (`Assumptions.spending_rule` in `domain.py`). Off by default.
  const [guardrail, setGuardrail] = useState(shared.guardrail ?? false);
  const [guardrailBand, setGuardrailBand] = useState(
    shared.guardrailBand ?? DEFAULT_GUARDRAIL_BAND,
  );
  const [guardrailCut, setGuardrailCut] = useState(shared.guardrailCut ?? DEFAULT_GUARDRAIL_CUT);
  // Which pots the sweep sells first in a shortfall (`Assumptions.pension_draw`).
  const [pensionDraw, setPensionDraw] = useState<PensionDraw>(
    shared.pensionDraw ?? DEFAULT_PENSION_DRAW,
  );
  // NOTE: no "return" slider here — per-account `return_assumption` overrides are a
  // deferred group; only the assumptions that are global to the plan
  // (inflation, SWR, house appreciation) get a live slider in this view.
  // Display-only: deflate the charts to start-date euros. Never part of the request —
  // the engine always projects in nominal euros; this only transforms what's drawn.
  const [realTerms, setRealTerms] = useState(shared.realTerms ?? DEFAULT_REAL_TERMS);
  // Bequest floor: folded into the request, where it shapes the Monte Carlo
  // success probability only. Empty string = no floor (plain solvency).
  const [minEndNetWorth, setMinEndNetWorth] = useState(() => floorFieldText(shared.minEndNetWorth));
  const [locale] = useLocale();
  // Counts finished slider adjustments (release, not drag); the chart replays its FI beam on it.
  const [releases, setReleases] = useState(0);
  const [taxYear, setTaxYear] = useState(() => new Date().getFullYear());
  const [overrides, setOverrides] = useState<Record<number, Record<string, string>>>({});
  const [previewOverrides, setPreviewOverrides] = useState<InlineOverrides | null>(null);
  // Getting started's "when do you stop working" step lands here with the drawer open.
  const [milestoneEditor, setMilestoneEditor] = useState<number | "new" | null>(() =>
    typeof window !== "undefined" && window.location.hash === NEW_MILESTONE_HASH ? "new" : null,
  );

  const hasEdits = Object.values(overrides).some((fields) => Object.keys(fields).length > 0);

  // The rail marks a moved slider; it now also offers the way back, which it never did.
  const assumptionsAreDefault =
    inflation === DEFAULT_INFLATION &&
    swr === DEFAULT_SWR &&
    houseAppreciation === DEFAULT_HOUSE_APPRECIATION &&
    !guardrail &&
    pensionDraw === DEFAULT_PENSION_DRAW;

  function resetAssumptions() {
    setInflation(DEFAULT_INFLATION);
    setSwr(DEFAULT_SWR);
    setHouseAppreciation(DEFAULT_HOUSE_APPRECIATION);
    setGuardrail(false);
    setGuardrailBand(DEFAULT_GUARDRAIL_BAND);
    setGuardrailCut(DEFAULT_GUARDRAIL_CUT);
    setPensionDraw(DEFAULT_PENSION_DRAW);
  }

  const taxCountry = household?.tax_country;
  const analysisBase = useMemo(
    () =>
      planRequest({
        start,
        inflation,
        swr,
        houseAppreciation,
        guardrail,
        guardrailBand,
        guardrailCut,
        pensionDraw,
        overrides,
        taxCountry,
        previewOverrides,
      }),
    [
      start,
      inflation,
      swr,
      houseAppreciation,
      guardrail,
      guardrailBand,
      guardrailCut,
      pensionDraw,
      overrides,
      taxCountry,
      previewOverrides,
    ],
  );

  const floor = parseFloor(minEndNetWorth, locale);
  const requestBody = useMemo(() => withFloor(analysisBase, floor), [analysisBase, floor]);

  // Re-run on slider *commit*, not every drag frame (see `useDebouncedValue`).
  // `isCalculating` is true while a change is settling: it drives the "calculating…" cue.
  const deferredRequest = useDebouncedValue(requestBody, 250);
  const isCalculating = requestBody !== deferredRequest;
  // Derive sensitivity from the same settled edit as the baseline. It takes no floor.
  const deferredAnalysisBase = useMemo(() => {
    const { min_end_net_worth: _floor, ...rest } = deferredRequest;
    return rest;
  }, [deferredRequest]);
  const scenarioBase = useMemo(() => scenarioBody(deferredRequest), [deferredRequest]);

  function shareUrl(): string {
    const hash = encodeShareState({
      inflation,
      swr,
      houseAppreciation,
      guardrail,
      guardrailBand,
      guardrailCut,
      pensionDraw,
      realTerms,
      // The parsed number, never the typed text: the link stays plain dot-decimal.
      minEndNetWorth: floor === undefined ? undefined : String(floor),
    });
    const { origin, pathname } = window.location;
    return hash ? `${origin}${pathname}#${hash}` : `${origin}${pathname}`;
  }

  function editField(name: string, value: string) {
    setOverrides((prev) => ({ ...prev, [taxYear]: { ...prev[taxYear], [name]: value } }));
  }

  function resetField(name: string) {
    setOverrides((prev) => {
      if (!prev[taxYear] || !(name in prev[taxYear])) return prev;
      const { [name]: _dropped, ...rest } = prev[taxYear];
      return { ...prev, [taxYear]: rest };
    });
  }

  return {
    inflation,
    swr,
    houseAppreciation,
    setInflation,
    setSwr,
    setHouseAppreciation,
    guardrail,
    setGuardrail,
    guardrailBand,
    setGuardrailBand,
    guardrailCut,
    setGuardrailCut,
    pensionDraw,
    setPensionDraw,
    // The draw order is offered only to a household with a pot for it to order.
    pensionPot: hasPensionPot(accounts.data ?? []),
    assumptionsAreDefault,
    resetAssumptions,
    realTerms,
    setRealTerms,
    minEndNetWorth,
    setMinEndNetWorth,
    taxYear,
    setTaxYear,
    overrides,
    editField,
    resetField,
    hasEdits,
    household,
    shareUrl,
    analysisBase,
    deferredAnalysisBase,
    floor,
    deferredRequest,
    scenarioBase,
    isCalculating,
    setPreviewOverrides,
    milestoneEditor,
    setMilestoneEditor,
    releases,
    markReleased: () => setReleases((n) => n + 1),
  };
}
