import type { Cell } from "./types.ts";

// Column-name heuristics. Tuned to order_mgmt naming; extend when a new column renders wrong.
const MONEY = /((^|_)rev(_|$)|amount|revenue|price|total|cost|margin|sales|subtotal|fee|spend|profit|value|aov)/i;
const NOT_MONEY = /((?<!dis|ac)count|qty|quantity|units|pct|percent|share|rate|_id$|^id$|days|hours|level|(^|_)(orders|customers|users|items|products|invoices|transactions|employees|tickets|visits)(_|$))/i;
// The last word decides: discount_amount and orders_value are money, total_orders is not.
const MONEY_LAST = /(^|_)(amount|revenue|value|price|cost|spend|profit|fee)s?$/i;
const PERCENT = /(pct|percent|share|_rate$)/i;
const BADGE_COL = /(status|channel|method|customer_type|^type$|carrier)/i;
const DATE_RE = /^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$/;

export type Kind = "money" | "percent" | "number" | "date" | "badge" | "active" | "id" | "text";

export function columnKind(col: string, sample: Cell[]): Kind {
  const c = col.toLowerCase();
  if (c === "is_active") return "active";
  if (BADGE_COL.test(c)) return "badge";
  const firstVal = sample.find((v) => v !== null && v !== undefined);
  if (typeof firstVal === "number") {
    if (/(_id$|^id$)/.test(c)) return "id";
    if (PERCENT.test(c)) return "percent";
    if (MONEY.test(c) && (MONEY_LAST.test(c) || !NOT_MONEY.test(c))) return "money";
    return "number";
  }
  if (typeof firstVal === "string" && DATE_RE.test(firstVal)) return "date";
  return "text";
}

const EFFECT = /(^|_)(effect|impact|contribution)$/i;

/** Kinds of a whole result. A split of a money change ("volume_effect" beside "aov_effect") is money too,
 *  though its name does not say so; cents in the values tell it from a count. */
export function columnKinds(columns: string[], rows: Cell[][]): Kind[] {
  const kinds = columns.map((c, i) => columnKind(c, rows.map((r) => r[i])));
  if (!columns.some((c, i) => kinds[i] === "money" && EFFECT.test(c))) return kinds;
  return kinds.map((k, i) =>
    k === "number" && EFFECT.test(columns[i]) && !NOT_MONEY.test(columns[i]) && rows.some((r) => typeof r[i] === "number" && !Number.isInteger(r[i])) ? "money" : k);
}

/* ── Currency ── a data source's money columns are in one currency (settings.currency). Labels only, never converted.
   "": the amounts are in different currencies, so they are shown without one. */

/** Sources saved before the setting existed hold Indian data. */
export const DEFAULT_CURRENCY = "INR";

export const CURRENCIES: { code: string; label: string }[] = [
  { code: "INR", label: "Indian rupee (₹)" },
  { code: "USD", label: "US dollar ($)" },
  { code: "EUR", label: "Euro (€)" },
  { code: "GBP", label: "British pound (£)" },
  { code: "AED", label: "UAE dirham (AED)" },
  { code: "SGD", label: "Singapore dollar (S$)" },
  { code: "AUD", label: "Australian dollar (A$)" },
  { code: "CAD", label: "Canadian dollar (CA$)" },
  { code: "JPY", label: "Japanese yen (¥)" },
];

const REGION_CURRENCY: Record<string, string> = {
  IN: "INR", US: "USD", GB: "GBP", AE: "AED", SG: "SGD", AU: "AUD", CA: "CAD", JP: "JPY",
  DE: "EUR", FR: "EUR", ES: "EUR", IT: "EUR", NL: "EUR", IE: "EUR", BE: "EUR", AT: "EUR", PT: "EUR", FI: "EUR",
};

/** New data sources start in the currency of the browser's region. */
export function defaultCurrency(): string {
  const region = typeof navigator === "undefined" ? "" : (navigator.language.split("-")[1] ?? "").toUpperCase();
  return REGION_CURRENCY[region] ?? "USD";
}

/** Indian grouping (12,34,567) for rupees, international grouping (1,234,567) otherwise. */
export const localeOf = (currency: string) => (currency === "INR" ? "en-IN" : "en-US");

const formatters = new Map<string, Intl.NumberFormat>();
function nf(key: string, locale: string, opts: Intl.NumberFormatOptions): Intl.NumberFormat {
  let f = formatters.get(key);
  if (!f) formatters.set(key, (f = new Intl.NumberFormat(locale, opts)));
  return f;
}

/** whole: the column has no fractions, so money needs no ".00". */
export function formatCell(v: Cell, kind: Kind, currency = DEFAULT_CURRENCY, whole = false): string {
  if (kind === "money" && !currency) kind = "number"; // amounts from sources with different currencies
  if (v === null || v === undefined) return "—";
  const locale = localeOf(currency);
  const num = nf(`n:${locale}`, locale, { maximumFractionDigits: 2 });
  switch (kind) {
    case "money":
      return typeof v === "number" ? nf(`m:${currency}:${whole}`, locale, { style: "currency", currency, maximumFractionDigits: whole ? 0 : 2, minimumFractionDigits: whole ? 0 : undefined }).format(v) : String(v);
    case "percent":
      return typeof v === "number" ? `${num.format(v)}%` : String(v);
    case "number":
      return typeof v === "number" ? num.format(v) : String(v);
    case "date": {
      const hasTime = String(v).length > 10;
      // A bare date would be read as UTC and show the day before west of Greenwich.
      const d = new Date(hasTime ? String(v).replace(" ", "T") : `${v}T00:00`);
      if (Number.isNaN(d.getTime())) return String(v);
      return d.toLocaleString("en-IN", {
        day: "2-digit", month: "short", year: "numeric",
        ...(hasTime ? { hour: "2-digit", minute: "2-digit" } : {}),
      });
    }
    default:
      return String(v);
  }
}

// Status shown as a coloured dot + label: reads as state, not as a button.
const DOT: Record<string, string> = {
  pending: "bg-amber-500",
  confirmed: "bg-sky-500",
  shipped: "bg-indigo-500",
  delivered: "bg-emerald-500",
  success: "bg-emerald-500",
  active: "bg-emerald-500",
  cancelled: "bg-rose-500",
  failed: "bg-rose-500",
  discontinued: "bg-zinc-400",
  returned: "bg-fuchsia-500",
  refunded: "bg-orange-500",
  wholesale: "bg-violet-500",
  retail: "bg-slate-400",
};

export function dotClass(v: Cell): string {
  return DOT[String(v).toLowerCase()] ?? "bg-faint";
}

/** For a result that was cut at the row limit. */
export const cutNote = (rows: number) => `Only the first ${rows.toLocaleString("en-US")} rows are shown.`;

/** cut: the rows are not all of the result, which the last line of the file says. */
export function toCsv(columns: string[], rows: Cell[][], cut = false): string {
  const esc = (v: Cell) => {
    let s = v === null ? "" : String(v);
    // Excel would run text such as "=HYPERLINK(...)" as a formula; a leading quote keeps it text.
    if (typeof v === "string" && /^[=+\-@\t\r]/.test(s) && Number.isNaN(Number(s))) s = `'${s}`;
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [columns.map(esc).join(","), ...rows.map((r) => r.map(esc).join(",")),
    ...(cut ? [`"${cutNote(rows.length).replace("shown", "included")} There are more."`] : [])].join("\n");
}
