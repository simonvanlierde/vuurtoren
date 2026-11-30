import { describe, expect, it } from "vitest";
import { decodeShareState, encodeShareState, type ShareState } from "./urlHash";

describe("share-state hash round-trip", () => {
  it("round-trips a full state through encode then decode", () => {
    const state: ShareState = {
      inflation: 0.03,
      swr: 0.035,
      houseAppreciation: 0.02,
      realTerms: true,
      minEndNetWorth: "100000",
      guardrail: true,
      guardrailBand: 0.25,
      guardrailCut: 0.15,
    };
    expect(decodeShareState(`#${encodeShareState(state)}`)).toEqual(state);
  });

  it("omits unset knobs rather than encoding defaults", () => {
    expect(encodeShareState({ swr: 0.04 })).toBe("swr=0.04");
  });

  it("drops a malformed number in a hand-edited link", () => {
    expect(decodeShareState("#inflation=notanumber&swr=0.04")).toEqual({ swr: 0.04 });
  });

  it("treats real=1 as the only truthy form and ignores anything else", () => {
    expect(decodeShareState("#real=0").realTerms).toBeUndefined();
    expect(decodeShareState("#real=1").realTerms).toBe(true);
  });

  it("decodes a link from before the guardrail with the guardrail off", () => {
    const old = decodeShareState("#inflation=0.03&swr=0.04&real=1");
    expect(old).toEqual({ inflation: 0.03, swr: 0.04, realTerms: true });
    expect(old.guardrail).toBeUndefined();
  });

  it("carries the band and cut only with the guardrail on", () => {
    expect(encodeShareState({ guardrail: false, guardrailBand: 0.3, guardrailCut: 0.2 })).toBe("");
    expect(decodeShareState("#gband=0.3&gcut=0.2")).toEqual({});
  });

  it("drops a band or cut outside the range the API accepts", () => {
    expect(decodeShareState("#guardrail=1&gband=1.5&gcut=-0.1")).toEqual({ guardrail: true });
    expect(decodeShareState("#guardrail=1&gband=1&gcut=0")).toEqual({
      guardrail: true,
      guardrailBand: 1,
      guardrailCut: 0,
    });
  });
});
