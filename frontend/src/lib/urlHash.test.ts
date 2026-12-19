import { describe, expect, it } from "vitest";
import { parseAmountInput } from "./money";
import {
  DEFAULT_REAL_TERMS,
  decodeShareState,
  encodeShareState,
  floorFieldText,
  type ShareState,
} from "./urlHash";

describe("share-state hash round-trip", () => {
  it("round-trips a full state through encode then decode", () => {
    const state: ShareState = {
      inflation: 0.03,
      swr: 0.035,
      houseAppreciation: 0.02,
      guardrail: true,
      guardrailBand: 0,
      guardrailCut: 0.25,
      pensionDraw: "first",
      realTerms: false,
      minEndNetWorth: "100000",
    };
    expect(decodeShareState(`#${encodeShareState(state)}`)).toEqual(state);
  });

  it("omits unset knobs rather than encoding defaults", () => {
    expect(encodeShareState({ swr: 0.04 })).toBe("swr=0.04");
  });

  it("drops a malformed number in a hand-edited link", () => {
    expect(decodeShareState("#inflation=notanumber&swr=0.04")).toEqual({ swr: 0.04 });
  });

  it("ignores guardrail settings when disabled or outside the slider bounds", () => {
    expect(decodeShareState("#guardrail=0&band=0.25&cut=0.1")).toEqual({});
    expect(decodeShareState("#guardrail=1&band=-1&cut=0.7")).toEqual({ guardrail: true });
    expect(encodeShareState({ guardrail: false, guardrailBand: 0.25, guardrailCut: 0.1 })).toBe("");
  });

  it.each([
    ["inflation", "-0.01"],
    ["inflation", "5"],
    ["swr", "0.01"],
    ["swr", "-1"],
    ["house", "0.07"],
    ["floor", "1e14"],
  ])("drops %s=%s, outside the slider or the amount bounds", (key, value) => {
    expect(decodeShareState(`#${key}=${value}`)).toEqual({});
  });

  it("reads real=0 as nominal and real=1 as today's euros", () => {
    expect(decodeShareState("#real=0").realTerms).toBe(false);
    expect(decodeShareState("#real=1").realTerms).toBe(true);
    expect(decodeShareState("#real=yes").realTerms).toBeUndefined();
  });

  it("opens an old link without real in today's euros", () => {
    const old = decodeShareState("#inflation=0.03&swr=0.04");
    expect(old.realTerms).toBeUndefined();
    expect(old.realTerms ?? DEFAULT_REAL_TERMS).toBe(true);
  });

  it("writes nominal as real=0 and leaves the default out", () => {
    expect(encodeShareState({ realTerms: false })).toBe("real=0");
    expect(encodeShareState({ realTerms: true })).toBe("");
    expect(decodeShareState(`#${encodeShareState({ realTerms: false })}`).realTerms).toBe(false);
  });

  it("keeps a pension draw order only when it is one the rail offers", () => {
    expect(encodeShareState({ pensionDraw: "alongside" })).toBe("");
    expect(decodeShareState("#draw=last")).toEqual({ pensionDraw: "last" });
    expect(decodeShareState("#draw=never")).toEqual({});
  });

  it("decodes a link from before the guardrail with the guardrail off", () => {
    const old = decodeShareState("#inflation=0.03&swr=0.04&real=1");
    expect(old).toEqual({ inflation: 0.03, swr: 0.04, realTerms: true });
    expect(old.guardrail).toBeUndefined();
  });
});

describe("the bequest floor in a share link", () => {
  // The link keeps its plain dot-decimal format, read with Number, so a link means
  // the same floor to every recipient and old links keep their meaning.
  const recipient = (hash: string) => floorFieldText(decodeShareState(hash).minEndNetWorth);

  it("carries a typed floor to nl and en recipients unchanged", () => {
    const typed = parseAmountInput("100,1250", "nl");
    const hash = encodeShareState({ minEndNetWorth: String(Number(typed)) });
    expect(hash).toBe("floor=100.125");
    for (const locale of ["nl", "en"] as const) {
      expect(parseAmountInput(recipient(`#${hash}`), locale)).toBe("100.1250");
    }
  });

  it.each([
    ["floor=140.000", "140"],
    ["floor=1e5", "100000"],
    ["floor=250000", "250000"],
  ])("reads an old link %s as %s, as before", (hash, floor) => {
    for (const locale of ["nl", "en"] as const) {
      expect(parseAmountInput(recipient(`#${hash}`), locale)).toBe(floor);
    }
  });

  it("leaves the field empty without a floor", () => {
    expect(recipient("#swr=0.04")).toBe("");
  });
});
