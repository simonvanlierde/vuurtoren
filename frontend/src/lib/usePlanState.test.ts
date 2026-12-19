import { describe, expect, test } from "vitest";
import openapi from "./openapi.json";
import {
  DEFAULT_GUARDRAIL_BAND,
  DEFAULT_GUARDRAIL_CUT,
  DEFAULT_HOUSE_APPRECIATION,
  DEFAULT_INFLATION,
  DEFAULT_PENSION_DRAW,
  DEFAULT_SWR,
  hasPensionPot,
  type PlanInputs,
  parseFloor,
  planRequest,
  scenarioBody,
  withFloor,
} from "./usePlanState";

const inputs: PlanInputs = {
  start: "2027-01-01",
  inflation: 0.025,
  swr: 0.035,
  houseAppreciation: 0.01,
  guardrail: false,
  guardrailBand: 0.2,
  guardrailCut: 0.1,
  pensionDraw: "alongside",
  overrides: {},
  taxCountry: "NL",
  previewOverrides: null,
};

describe("planRequest", () => {
  test("sends the sliders and leaves the guardrail out while it is off", () => {
    expect(planRequest(inputs)).toEqual({
      start: "2027-01-01",
      assumptions: { inflation: 0.025, swr: 0.035, house_appreciation: 0.01 },
    });
  });

  test("an on guardrail sends its rule, band and cut", () => {
    expect(
      planRequest({ ...inputs, guardrail: true, guardrailBand: 0.3, guardrailCut: 0.15 })
        .assumptions,
    ).toMatchObject({ spending_rule: "guardrail", guardrail_band: 0.3, guardrail_cut: 0.15 });
  });

  test("a pension draw order other than the default is sent", () => {
    expect(planRequest({ ...inputs, pensionDraw: "last" }).assumptions).toMatchObject({
      pension_draw: "last",
    });
  });

  test("tax edits go under the household's country, empty years dropped", () => {
    const body = planRequest({
      ...inputs,
      overrides: { 2026: { box3_rate: "0.4" }, 2027: {} },
    });
    expect(body.overrides).toEqual({ tax: { NL: { 2026: { box3_rate: "0.4" } } } });
  });

  test.each([
    ["no household yet", { overrides: { 2026: { box3_rate: "0.4" } }, taxCountry: undefined }],
    ["only empty years", { overrides: { 2026: {} } }],
  ])("sends no overrides with %s", (_name, change) => {
    expect(planRequest({ ...inputs, ...change })).not.toHaveProperty("overrides");
  });

  test("a drawer preview travels with the live tax edits, which replace its tax", () => {
    const body = planRequest({
      ...inputs,
      previewOverrides: { added_milestones: [], tax: { NL: { 2025: { box3_rate: "0.1" } } } },
      overrides: { 2026: { box3_rate: "0.4" } },
    });
    expect(body.overrides).toEqual({
      added_milestones: [],
      tax: { NL: { 2026: { box3_rate: "0.4" } } },
    });
  });
});

describe("bequest floor", () => {
  test.each([
    ["", undefined],
    ["abc", undefined],
    ["1e6", undefined],
    ["0", 0],
    ["250000", 250000],
    ["250.000", 250000],
  ])("%j parses to %s", (text, floor) => {
    expect(parseFloor(text, "nl")).toBe(floor);
  });

  test("withFloor adds min_end_net_worth only when there is a floor", () => {
    const body = planRequest(inputs);
    expect(withFloor(body, undefined)).toBe(body);
    expect(withFloor(body, 0)).toEqual({ ...body, min_end_net_worth: 0 });
  });
});

test("a saved-scenario column drops the live overrides and keeps the rest", () => {
  const request = withFloor(
    planRequest({ ...inputs, overrides: { 2026: { box3_rate: "0.4" } } }),
    1000,
  );
  const { overrides: _dropped, ...rest } = request;
  expect(scenarioBody(request)).toEqual(rest);
});

test("the slider defaults match the server's AssumptionsIn defaults", () => {
  const server = openapi.components.schemas.AssumptionsIn.properties;
  expect({
    inflation: DEFAULT_INFLATION,
    swr: DEFAULT_SWR,
    house_appreciation: DEFAULT_HOUSE_APPRECIATION,
    guardrail_band: DEFAULT_GUARDRAIL_BAND,
    guardrail_cut: DEFAULT_GUARDRAIL_CUT,
  }).toEqual({
    inflation: server.inflation.default,
    swr: server.swr.default,
    house_appreciation: server.house_appreciation.default,
    guardrail_band: server.guardrail_band.default,
    guardrail_cut: server.guardrail_cut.default,
  });
  // An off guardrail sends no spending_rule, so it must be the server's default.
  expect(server.spending_rule.default).toBe("fixed");
  // The default draw order sends nothing too.
  expect(server.pension_draw.default).toBe(DEFAULT_PENSION_DRAW);
});

test.each([
  [[{ kind: "pension", tax_treatment: "nl.box1_pension" }], true],
  [[{ kind: "equity", tax_treatment: "nl.box1_pension" }], true],
  [[{ kind: "equity", tax_treatment: "at.pension_own" }], true],
  [[{ kind: "equity", tax_treatment: "nl.box3_investment" }], false],
  [[], false],
])(
  "hasPensionPot(%j) is %s: the draw order only matters with a pot to order",
  (accounts, expected) => {
    expect(hasPensionPot(accounts)).toBe(expected);
  },
);
