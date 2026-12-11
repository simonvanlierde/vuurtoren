/** The Plan canvas's shared state: assumptions sliders, tax-year overrides and the
 * request bodies they build, so every lens and the deck read and drive the same plan. */
import { useMemo, useState } from "react";
import {
  type Household,
  type InlineOverrides,
  type PlanRequestBody,
  type ProjectRequestBody,
  useHouseholds,
} from "./api";
import { monthsAfter, todayLocal } from "./dates";
import { useLocale } from "./i18n";
import { parseAmountInput } from "./money";
import { DEFAULT_REAL_TERMS, decodeShareState, encodeShareState, floorFieldText } from "./urlHash";
import { useDebouncedValue } from "./useDebouncedValue";
import { NEW_MILESTONE_HASH } from "./useHash";

// Server defaults (`AssumptionsIn` in `api/schemas.py`) — mirrored here only for the sliders'
// starting position; omitted fields in the request keep the server's own defaults.
const DEFAULT_INFLATION = 0.02;
const DEFAULT_SWR = 0.04;
const DEFAULT_HOUSE_APPRECIATION = 0.02;
const DEFAULT_GUARDRAIL_BAND = 0.2;
const DEFAULT_GUARDRAIL_CUT = 0.1;

export function usePlanState() {
  const households = useHouseholds();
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
  // The spending guardrail (`Assumptions.spending_rule` in `engine.py`). Off by default,
  // and an off guardrail sends nothing, so the request is the one it was before.
  const [guardrail, setGuardrail] = useState(shared.guardrail ?? false);
  const [guardrailBand, setGuardrailBand] = useState(
    shared.guardrailBand ?? DEFAULT_GUARDRAIL_BAND,
  );
  const [guardrailCut, setGuardrailCut] = useState(shared.guardrailCut ?? DEFAULT_GUARDRAIL_CUT);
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
    !guardrail;

  function resetAssumptions() {
    setInflation(DEFAULT_INFLATION);
    setSwr(DEFAULT_SWR);
    setHouseAppreciation(DEFAULT_HOUSE_APPRECIATION);
    setGuardrail(false);
    setGuardrailBand(DEFAULT_GUARDRAIL_BAND);
    setGuardrailCut(DEFAULT_GUARDRAIL_CUT);
  }

  // The plan every analysis runs on: Solve, Sweep and Early retirement send it with their
  // own knobs. The Monte Carlo floor is not part of it; `requestBody` adds that.
  const analysisBase: PlanRequestBody = useMemo(() => {
    const body: PlanRequestBody = {
      start,
      assumptions: {
        inflation,
        swr,
        house_appreciation: houseAppreciation,
        ...(guardrail && {
          spending_rule: "guardrail",
          guardrail_band: guardrailBand,
          guardrail_cut: guardrailCut,
        }),
      },
    };
    // A drawer preview and live tax edits travel together as one unsaved scenario.
    if (previewOverrides) body.overrides = previewOverrides;
    if (hasEdits && household) {
      const byYear = Object.fromEntries(
        Object.entries(overrides).filter(([, fields]) => Object.keys(fields).length > 0),
      );
      body.overrides = { ...body.overrides, tax: { [household.tax_country]: byYear } };
    }
    return body;
  }, [
    start,
    inflation,
    swr,
    houseAppreciation,
    guardrail,
    guardrailBand,
    guardrailCut,
    overrides,
    hasEdits,
    household,
    previewOverrides,
  ]);

  // The bequest floor as a number, or undefined for none (plain solvency).
  const parsedFloor = parseAmountInput(minEndNetWorth, locale);
  const floor = parsedFloor === null ? undefined : Number(parsedFloor);
  const requestBody: ProjectRequestBody = useMemo(
    () => (floor === undefined ? analysisBase : { ...analysisBase, min_end_net_worth: floor }),
    [analysisBase, floor],
  );

  // Re-run on slider *commit*, not every drag frame (see `useDebouncedValue`).
  // `isCalculating` is true while a change is settling: it drives the "calculating…" cue.
  const deferredRequest = useDebouncedValue(requestBody, 250);
  const isCalculating = requestBody !== deferredRequest;
  // Derive sensitivity from the same settled edit as the baseline. It takes no floor.
  const deferredAnalysisBase = useMemo(() => {
    const { min_end_net_worth: _floor, ...rest } = deferredRequest;
    return rest;
  }, [deferredRequest]);
  // Saved-scenario columns: the API rejects `scenario_id` together with `overrides`, and
  // live edits must not leak into a saved scenario's column anyway.
  const scenarioBase: ProjectRequestBody = useMemo(() => {
    const { overrides: _overrides, ...rest } = deferredRequest;
    return rest;
  }, [deferredRequest]);

  function shareUrl(): string {
    const hash = encodeShareState({
      inflation,
      swr,
      houseAppreciation,
      guardrail,
      guardrailBand,
      guardrailCut,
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
