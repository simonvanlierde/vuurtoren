/** Encode the shareable view-state — the assumption knobs — into the URL hash.
 * A shared link carries the numbers in it,
 * so the UI shows a visible privacy warning rather than a quiet copy button.
 *
 * Assumption knobs only, not tax overrides or scenario selection: that is the honest
 * "weergave" today. The full-scenario-in-hash version belongs with the browser build. */

import { amountInputText } from "./money";

/** Charts open in today's euros. A link without `real` (every link from before this
 * default) opens that way too; only `real=0` asks for nominal euros. */
export const DEFAULT_REAL_TERMS = true;

export interface ShareState {
  inflation?: number;
  swr?: number;
  houseAppreciation?: number;
  guardrail?: boolean;
  guardrailBand?: number;
  guardrailCut?: number;
  pensionDraw?: "alongside" | "first" | "last";
  realTerms?: boolean;
  minEndNetWorth?: string;
}

export function encodeShareState(s: ShareState): string {
  const p = new URLSearchParams();
  if (s.inflation != null) p.set("inflation", String(s.inflation));
  if (s.swr != null) p.set("swr", String(s.swr));
  if (s.houseAppreciation != null) p.set("house", String(s.houseAppreciation));
  if (s.guardrail) {
    p.set("guardrail", "1");
    if (s.guardrailBand != null) p.set("band", String(s.guardrailBand));
    if (s.guardrailCut != null) p.set("cut", String(s.guardrailCut));
  }
  if (s.pensionDraw && s.pensionDraw !== "alongside") p.set("draw", s.pensionDraw);
  if (s.realTerms === false) p.set("real", "0");
  if (s.minEndNetWorth) p.set("floor", s.minEndNetWorth);
  return p.toString();
}

export function decodeShareState(hash: string): ShareState {
  const p = new URLSearchParams(hash.replace(/^#/, ""));
  const out: ShareState = {};
  // A malformed number in a hand-edited link is dropped, not applied as NaN.
  const num = (key: string): number | undefined => {
    const value = p.get(key);
    if (!value?.trim()) return undefined;
    const n = Number(value);
    return Number.isFinite(n) ? n : undefined;
  };
  // A knob outside its AssumptionsRail slider bounds is dropped too: the slider could not
  // show it, and the server would refuse some of them.
  const within = (key: string, lo: number, hi: number): number | undefined => {
    const n = num(key);
    return n != null && n >= lo && n <= hi ? n : undefined;
  };
  const inflation = within("inflation", 0, 0.06);
  if (inflation != null) out.inflation = inflation;
  const swr = within("swr", 0.02, 0.08);
  if (swr != null) out.swr = swr;
  const house = within("house", 0, 0.06);
  if (house != null) out.houseAppreciation = house;
  if (p.get("guardrail") === "1") {
    out.guardrail = true;
    const band = within("band", 0, 1);
    if (band != null) out.guardrailBand = band;
    const cut = within("cut", 0, 0.5);
    if (cut != null) out.guardrailCut = cut;
  }
  const draw = p.get("draw");
  if (draw === "first" || draw === "last") out.pensionDraw = draw;
  const real = p.get("real");
  if (real === "1" || real === "0") out.realTerms = real === "1";
  // ±1e13 mirrors the server's `Amount` bound; the floor itself is an unbounded float there,
  // so this only keeps an absurd hand-edited figure out of the field.
  const floor = p.get("floor");
  if (floor && within("floor", -1e13, 1e13) != null) out.minEndNetWorth = floor;
  return out;
}

/** The link's floor is plain dot-decimal read with `Number` ("140.000" is 140, as it
 * always was), whatever the recipient's locale; the field shows it in the editor's
 * comma format, which `parseAmountInput` reads back to the same number in both. */
export function floorFieldText(linkFloor: string | undefined): string {
  return linkFloor ? amountInputText(String(Number(linkFloor))) : "";
}
