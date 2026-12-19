/**
 * Money arrives from the API as Decimal-serialised strings with exactly two decimal
 * places (spec's `Money` type, always quantized to cents). Parsing through a string
 * -> integer-cents path (rather than `parseFloat`) means summing a household's worth
 * of accounts never drifts the way repeated float addition would.
 *
 * NOTE: integer cents fits comfortably in a JS number up to ~90 trillion EUR
 * (2^53 / 100) — a BigInt cents type would be needed only past that ceiling.
 */

import type { Locale } from "./i18n";

const EUR_FORMAT = new Intl.NumberFormat("nl-NL", { style: "currency", currency: "EUR" });
const PERCENT_FORMAT = new Intl.NumberFormat("nl-NL", {
  style: "percent",
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

/** Parse a `"12345.67"` / `"-50000.00"` Decimal string into whole eurocents. */
export function toCents(value: string): number {
  const negative = value.startsWith("-");
  const abs = negative ? value.slice(1) : value;
  const [whole, frac = ""] = abs.split(".");
  const cents = Number(whole || "0") * 100 + Number(frac.padEnd(2, "0").slice(0, 2) || "0");
  return negative ? -cents : cents;
}

export function formatCents(cents: number): string {
  return EUR_FORMAT.format(cents / 100);
}

const EUR_SIGNED_FORMAT = new Intl.NumberFormat("nl-NL", {
  style: "currency",
  currency: "EUR",
  signDisplay: "exceptZero",
});

/** A difference: "+" and "-" (ASCII, as nl-NL prints it) in the same place, and zero with neither. */
export function formatSignedCents(cents: number): string {
  return EUR_SIGNED_FORMAT.format(cents / 100);
}

export function formatMoney(value: string): string {
  return formatCents(toCents(value));
}

/** A stored balance on Today: whole euros from € 1.000 up, where the cents are noise;
 * smaller amounts keep theirs. */
export function formatBalance(cents: number): string {
  return Math.abs(cents) >= 100_000 ? EUR_WHOLE_FORMAT.format(cents / 100) : formatCents(cents);
}

/** `part / whole` as a percentage string, or an em dash when `whole` is zero. */
export function formatShare(part: number, whole: number): string {
  if (whole === 0) return "—";
  return PERCENT_FORMAT.format(part / whole);
}

/** A ratio (e.g. `fire.savings_rate`) as a percentage string — no part/whole division. */
export function formatPercent(ratio: number): string {
  return PERCENT_FORMAT.format(ratio);
}

const EUR_WHOLE_FORMAT = new Intl.NumberFormat("nl-NL", {
  style: "currency",
  currency: "EUR",
  maximumFractionDigits: 0,
});

/**
 * The projection engine's numbers (net worth, FIRE number, chart components) are plain
 * euro floats, not `Money`-as-string (the engine is float64 numpy throughout).
 * Format directly — no cents round-trip, since there is no Decimal string to parse.
 *
 * **No cents, deliberately, and this is the line between the two.** A projected
 * `€ 4.776.654,70` for 2085 claims a precision the model does not have; a *stored*
 * balance really is exact to the cent, so `formatCents`/`formatMoney` keep theirs. The
 * engine stays exact either way — this is display only.
 */
export function formatEuros(value: number): string {
  return EUR_WHOLE_FORMAT.format(value);
}

const EUR_TICK_FORMAT = new Intl.NumberFormat("nl-NL", {
  style: "currency",
  currency: "EUR",
  notation: "compact",
  maximumFractionDigits: 1,
});

/** Chart axis labels: "€ 6 mln." instead of "€ 6.000.000,00", which overflows the
 * axis gutter and renders with the leading digits cut off. */
export function formatEuroTick(value: number): string {
  // nl-NL compacts thousands to "K" but millions to "mln.": one lowercase, spaced unit.
  return EUR_TICK_FORMAT.format(value).replace(/(\d)K/, "$1 k");
}

/** The numeric box beside each assumption slider: a ratio (`0.035`) is shown and typed
 * in percentage points ("3,5"). `type="number"` is no good here — it discards the comma
 * an nl keyboard produces — so the pair below does the conversion by hand. */
export function percentInputText(ratio: number): string {
  // Two decimals of a percentage point: the sliders step in tenths, but a shared link's
  // hash can carry finer, and the box must not show a rounder number than the plan uses.
  return String(Math.round(ratio * 10000) / 100).replace(".", ",");
}

/** `null` for anything that isn't a number yet, so a half-typed or cleared box leaves
 * the slider where it was instead of jumping to zero. */
export function parsePercentInput(text: string): number | null {
  if (text.trim() === "") return null;
  const n = Number(text.replace(",", "."));
  return Number.isFinite(n) ? n / 100 : null;
}

/** A thousands-grouped integer ("1.234.567" with `sep` "."), ungrouped; else null. */
function ungroup(int: string, sep: string): string | null {
  return new RegExp(`^\\d{1,3}(\\${sep}\\d{3})+$`).test(int) ? int.replaceAll(sep, "") : null;
}

/**
 * A typed amount (money, unit count or exact rate) as the API's Decimal string, or null
 * when it is not one. The app shows numbers in Dutch format in both locales (DESIGN.md
 * "The Dutch Numbers Rule"), so "1.234,56" reads the same everywhere, and so do "1234.56"
 * and "1,234.56": when both separators occur, or one repeats, or one is not followed by
 * exactly three digits, only one reading exists.
 *
 * The rest ("140.000", "12,345") are a factor 1000 apart. nl reads them the Dutch way,
 * the way the app displays them: "." groups, "," is decimal. en refuses both, as an
 * English reader means the opposite; refusing cannot save the wrong amount.
 */
export function parseAmountInput(text: string, locale: Locale): string | null {
  const m = /^(-?)€?(-?)([\d.,]+)$/.exec(text.replace(/\s/g, ""));
  if (!m || (m[1] && m[2])) return null;
  const sign = m[1] || m[2];
  const body = m[3];
  const dot = body.lastIndexOf(".");
  const comma = body.lastIndexOf(",");
  let int: string | null = body;
  let frac = "";
  if (dot >= 0 && comma >= 0) {
    const at = Math.max(dot, comma);
    int = ungroup(body.slice(0, at), dot > comma ? "," : ".");
    frac = body.slice(at + 1);
  } else if (dot >= 0 || comma >= 0) {
    const sep = dot >= 0 ? "." : ",";
    const parts = body.split(sep);
    if (parts.length > 2) int = ungroup(body, sep);
    else {
      [int, frac] = parts;
      if (frac.length === 3 && /^[1-9]\d{0,2}$/.test(int)) {
        if (locale !== "nl") return null;
        if (sep === ".") {
          int += frac;
          frac = "";
        }
      } else if (frac === "") return null;
    }
  }
  if (int === null || !/^\d*$/.test(int) || (int === "" && frac === "")) return null;
  return `${sign}${int || "0"}${frac ? `.${frac}` : ""}`;
}

/** "1E-7" or "1.5e+3" (Python's `str(Decimal)`, JS's `String(number)`) written out in
 * full, digit for digit; any other string unchanged. */
function plainDecimal(value: string): string {
  const m = /^(-?)(\d*)(?:\.(\d*))?e([+-]?\d+)$/i.exec(value);
  if (!m) return value;
  const [, sign, int, frac = "", exp] = m;
  let digits = int + frac;
  let point = int.length + Number(exp);
  if (point < 1) {
    digits = "0".repeat(1 - point) + digits;
    point = 1;
  }
  digits = digits.padEnd(point, "0");
  const whole = digits.slice(0, point).replace(/^0+(?=\d)/, "");
  const rest = digits.slice(point);
  return `${sign}${whole}${rest ? `.${rest}` : ""}`;
}

/** A Decimal string with its point moved `places` to the right (left when negative),
 * digit for digit: `shiftDecimal("0.0144", 2)` is "1.44". No float, so a ratio and its
 * percentage convert without rounding (invariant #4). */
export function shiftDecimal(value: string, places: number): string {
  return plainDecimal(`${plainDecimal(value)}e${places}`);
}

/** An API Decimal string ("140000.00") as an editor draft: Dutch decimal comma, no
 * grouping, so a user who deletes the cents is left with "140000", not "140.000". */
export function amountInputText(value: string): string {
  const text = plainDecimal(value).replace(".", ",");
  // en refuses "1,250" (units) as ambiguous; a trailing zero keeps the value.
  return /^-?[1-9]\d{0,2},\d{3}$/.test(text) ? `${text}0` : text;
}
