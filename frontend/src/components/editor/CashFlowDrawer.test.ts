import { describe, expect, it } from "vitest";
import type { Account } from "../../lib/api";
import { jaarruimteRows } from "./CashFlowDrawer";

const lijfrente = { id: 3, owner_person_id: 1, tax_treatment: "nl.box1_pension" } as Account;
const fund = { id: 4, owner_person_id: 1, tax_treatment: "nl.box3_investment" } as Account;
const years = [2026, 2027, 2028, 2029, 2030, 2031, 2032];
// One run, one column per tax year, keyed by person id as the projection sends it.
const room = { "1": [[15248.4, 15500, 15700, 0, 0, 0, 0]] };

describe("the jaarruimte shown for a lijfrente contribution", () => {
  it("lists the owner's room for the first five years from the flow's start", () => {
    expect(jaarruimteRows("contribution", lijfrente, "2027-03-01", years, room)).toEqual([
      { year: 2027, amount: 15500 },
      { year: 2028, amount: 15700 },
      { year: 2029, amount: 0 },
      { year: 2030, amount: 0 },
      { year: 2031, amount: 0 },
    ]);
  });

  it("starts at the projection's first year when the flow has no start", () => {
    expect(jaarruimteRows("contribution", lijfrente, "", years, room)?.[0]).toEqual({
      year: 2026,
      amount: 15248.4,
    });
  });

  it("shows nothing for a deposit outside the lijfrente or a flow that is not a contribution", () => {
    expect(jaarruimteRows("contribution", fund, "", years, room)).toBeNull();
    expect(jaarruimteRows("expense", lijfrente, "", years, room)).toBeNull();
    expect(jaarruimteRows("contribution", undefined, "", years, room)).toBeNull();
    expect(jaarruimteRows("contribution", lijfrente, "", years, undefined)).toBeNull();
  });
});
