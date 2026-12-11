import { describe, expect, it } from "vitest";
import { gettingStartedSteps } from "./GettingStarted";

const one = [{}];

describe("gettingStartedSteps", () => {
  const done = (milestones: { params: { type: string } }[]) =>
    Object.fromEntries(
      gettingStartedSteps({
        households: one,
        people: one,
        accounts: one,
        cashFlows: one,
        milestones,
      }).map((s) => [s.key, s.done]),
    );

  it.each([
    [[], false],
    [[{ params: { type: "lump_sum_in" } }], false],
    [[{ params: { type: "lump_sum_in" } }, { params: { type: "retire" } }], true],
  ])("with milestones %j the retire step is done: %s", (milestones, expected) => {
    expect(done(milestones).retire).toBe(expected);
  });

  it("asks when you stop working after income and expenses", () => {
    const keys = gettingStartedSteps({
      households: [],
      people: [],
      accounts: [],
      cashFlows: [],
      milestones: [],
    }).map((s) => s.key);
    expect(keys).toEqual(["household", "people", "accounts", "flows", "retire"]);
  });
});
