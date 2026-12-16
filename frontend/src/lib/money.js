// Integer-cent helpers. The backend only ever speaks integer cents; dollars
// exist purely for display. No floating-point arithmetic touches a price.

const DOLLARS_RE = /^\s*\$?\s*(\d{1,7})(?:\.(\d{0,2}))?\s*$|^\s*\$?\s*\.(\d{1,2})\s*$/;

/**
 * Parse a user-typed dollar amount ("101.5", "$1,234.05", ".75") into integer cents.
 * Returns null for anything invalid or with more than two decimals.
 * Pure string arithmetic: "0.29" -> 29, never 28.999999.
 * @param {string} input
 * @returns {number|null}
 */
export function parseDollarsToCents(input) {
  if (typeof input !== "string") return null;
  const cleaned = input.replace(/,/g, "");
  const m = DOLLARS_RE.exec(cleaned);
  if (!m) return null;
  const whole = m[1] ?? "0";
  const frac = (m[2] ?? m[3] ?? "").padEnd(2, "0");
  const cents = parseInt(whole, 10) * 100 + parseInt(frac || "0", 10);
  return Number.isSafeInteger(cents) ? cents : null;
}

/**
 * Format integer cents as dollars: 123456 -> "1,234.56".
 * @param {number|null|undefined} cents
 * @param {{symbol?: boolean}} [opts]
 */
export function formatCents(cents, opts = {}) {
  if (cents === null || cents === undefined || !Number.isInteger(cents)) return "—";
  const neg = cents < 0;
  const abs = Math.abs(cents);
  const whole = Math.trunc(abs / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const frac = (abs % 100).toString().padStart(2, "0");
  return `${neg ? "-" : ""}${opts.symbol ? "$" : ""}${whole}.${frac}`;
}

/** Cents -> plain "123.45" string suitable for an input field. */
export function centsToInput(cents) {
  if (!Number.isInteger(cents)) return "";
  return `${Math.trunc(cents / 100)}.${(cents % 100).toString().padStart(2, "0")}`;
}

/** Compact integer formatting: 1234567 -> "1.23M". Display only. */
export function formatCount(n) {
  if (!Number.isInteger(n)) return "—";
  if (n < 10_000) return n.toLocaleString("en-US");
  if (n < 1_000_000) return `${Math.trunc(n / 100) / 10}K`;
  return `${Math.trunc(n / 10_000) / 100}M`;
}
