import { describe, expect, it } from "vitest";
import { checkpoints } from "./DecisionReport";

describe("checkpoints", () => {
  it("takes every tenth year and always ends on the last month", () => {
    expect(checkpoints(361)).toEqual([0, 120, 240, 360]);
    expect(checkpoints(300)).toEqual([0, 120, 240, 299]);
  });

  it("keeps a horizon shorter than a step and an empty one", () => {
    expect(checkpoints(1)).toEqual([0]);
    expect(checkpoints(24)).toEqual([0, 23]);
    expect(checkpoints(0)).toEqual([]);
  });
});
