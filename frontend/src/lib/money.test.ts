import { describe, expect, it } from "vitest";
import {
  amountInputText,
  formatBalance,
  formatCents,
  formatEuros,
  formatEuroTick,
  formatMoney,
  formatPercent,
  formatShare,
  formatSignedCents,
  parseAmountInput,
  parsePercentInput,
  percentInputText,
  toCents,
} from "./money";

describe("toCents", () => {
  it("parses a plain amount", () => {
    expect(toCents("12345.67")).toBe(1234567);
  });

  it("parses a negative (debt) amount", () => {
    expect(toCents("-50000.00")).toBe(-5000000);
  });

  it("pads a missing or short fraction", () => {
    expect(toCents("10")).toBe(1000);
    expect(toCents("10.5")).toBe(1050);
  });

  it("does not drift the way float addition would", () => {
    // 0.1 + 0.2 !== 0.3 in float; the cents path must not inherit that.
    expect(toCents("0.10") + toCents("0.20")).toBe(toCents("0.30"));
  });
});

describe("formatMoney", () => {
  it("renders as EUR currency", () => {
    // `\s` also matches the non-breaking space nl-NL puts between symbol and amount,
    // so normalising here avoids a false diff over an invisible character.
    expect(formatMoney("12345.67").replace(/\s/g, " ")).toBe("€ 12.345,67");
  });

  it("renders a negative amount", () => {
    expect(formatMoney("-500.00")).toContain("500,00");
  });
});

describe("formatShare", () => {
  it("computes a percentage", () => {
    expect(formatShare(2500, 10000)).toBe("25,0%");
  });

  it("returns an em dash rather than dividing by zero", () => {
    expect(formatShare(100, 0)).toBe("—");
  });
});

describe("formatPercent", () => {
  it("formats a ratio directly, without dividing", () => {
    expect(formatPercent(0.325)).toBe("32,5%");
  });
});

describe("formatEuros", () => {
  it("renders a projected euro float without cents", () => {
    // A projection's cents are false precision — `€ 4.776.654,70` for 2085 claims
    // accuracy the model does not have.
    expect(formatEuros(12345.6).replace(/\s/g, " ")).toBe("€ 12.346");
  });

  it("renders a negative amount (debt component)", () => {
    expect(formatEuros(-500).replace(/\s/g, " ")).toContain("500");
  });

  it("leaves a stored balance's cents alone — that one really is exact", () => {
    expect(formatCents(1234567).replace(/\s/g, " ")).toBe("€ 12.345,67");
    expect(formatMoney("12345.67").replace(/\s/g, " ")).toBe("€ 12.345,67");
  });
});

describe("formatEuroTick", () => {
  it("compacts millions so axis labels never truncate", () => {
    expect(formatEuroTick(6_000_000).replace(/\s/g, " ")).toBe("€ 6 mln.");
    expect(formatEuroTick(1_500_000).replace(/\s/g, " ")).toBe("€ 1,5 mln.");
  });

  it("compacts thousands and keeps the sign", () => {
    expect(formatEuroTick(-60_000).replace(/\s/g, " ")).toBe("-€ 60 k");
  });

  it("leaves small values plain", () => {
    expect(formatEuroTick(0).replace(/\s/g, " ")).toBe("€ 0");
  });
});

describe("the assumption rail's percent box", () => {
  it("round-trips a ratio through the text the box shows", () => {
    for (const ratio of [0, 0.02, 0.035, 0.0625]) {
      expect(parsePercentInput(percentInputText(ratio))).toBeCloseTo(ratio, 10);
    }
  });

  it("shows percentage points with an nl comma", () => {
    expect(percentInputText(0.035)).toBe("3,5");
    expect(percentInputText(0.02)).toBe("2");
    expect(percentInputText(0.0625)).toBe("6,25");
  });

  it("accepts either decimal separator", () => {
    expect(parsePercentInput("3,5")).toBeCloseTo(0.035, 10);
    expect(parsePercentInput("3.5")).toBeCloseTo(0.035, 10);
  });

  it("returns null for a box that is not a number yet", () => {
    for (const bad of ["", "   ", "-", "drie"]) {
      expect(parsePercentInput(bad)).toBeNull();
    }
  });
});

describe("parseAmountInput", () => {
  // [typed, nl, en]. A lone separator followed by exactly three digits is the one input
  // that reads two ways a factor 1000 apart: nl reads it the Dutch way, en refuses.
  it.each([
    ["140.000", "140000", null],
    ["140.000,50", "140000.50", "140000.50"],
    ["140000", "140000", "140000"],
    ["1234,56", "1234.56", "1234.56"],
    ["1234.56", "1234.56", "1234.56"],
    ["-50.000", "-50000", null],
    ["1.234.567,89", "1234567.89", "1234567.89"],
    ["140,000", "140.000", null],
    ["12,345", "12.345", null],
    ["140,000.50", "140000.50", "140000.50"],
    ["1,234,567", "1234567", "1234567"],
    ["0.125", "0.125", "0.125"],
    ["0,044", "0.044", "0.044"],
    ["1234.567", "1234.567", "1234.567"],
    ["€ 1.234,5", "1234.5", "1234.5"],
    [" 12 ", "12", "12"],
    ["", null, null],
    ["12,3,4", null, null],
    ["1.2.3", null, null],
    ["12.", null, null],
    ["1e5", null, null],
    ["twaalf", null, null],
  ])("%j reads as nl %j, en %j", (typed, nl, en) => {
    expect(parseAmountInput(typed, "nl")).toBe(nl);
    expect(parseAmountInput(typed, "en")).toBe(en);
  });

  it("writes exponent notation out in full", () => {
    expect(amountInputText("1E-7")).toBe("0,0000001");
    expect(amountInputText("1.5E+3")).toBe("1500");
    expect(amountInputText("100.125")).toBe("100,1250");
  });

  it("never turns a draft it pre-filled into a different amount", () => {
    for (const api of [
      "140000.00",
      "-50000.00",
      "0.044",
      "1.250",
      "12.5",
      "1.234567",
      "1E-7",
      "1.5E+3",
      "-2.50e-2",
    ]) {
      for (const locale of ["nl", "en"] as const) {
        expect(Number(parseAmountInput(amountInputText(api), locale))).toBe(Number(api));
      }
    }
  });
});

describe("formatBalance", () => {
  it("drops the cents from € 1.000 up and keeps them below", () => {
    expect(formatBalance(16_500_000).replace(/\s/g, " ")).toBe("€ 165.000");
    expect(formatBalance(-100_000).replace(/\s/g, " ")).toBe("€ -1.000");
    expect(formatBalance(99_999).replace(/\s/g, " ")).toBe("€ 999,99");
  });
});

it("a signed amount puts + and − on the same side, and zero unsigned", () => {
  const plus = formatSignedCents(5050);
  const minus = formatSignedCents(-5000);
  expect(plus.replace("+", "-").replace("50,50", "50,00")).toBe(minus);
  expect(plus).toContain("+");
  expect(formatSignedCents(0)).not.toMatch(/[+-]/);
});
