import type { Cell, Forecast } from "./types.ts";

// What a column of numbers holds, from the words of its name. Only a clear amount gets a currency: "total_tenants" is a count.
const set = (words: string) => new Set(words.split(" "));
const AMOUNT = set("rev revenue revenues amount amounts amt price prices cost costs margin margins sales subtotal fee fees spend spending profit profits aov income expense expenses salary salaries");
const COUNT = set("count counts cnt num number qty quantity units unique distinct days hours level rank age orders customers users items products invoices transactions employees tickets visits");
// These decide even in "orders_value" and "quantity_cost".
const AMOUNT_LAST = set("amount revenue value price cost spend profit");
// An amount beside "total", "net" or an amount word: total_tax, amount_due
const OWED = set("tax vat gst discount refund payment payout balance credit debit paid due outstanding debt deposit commission shipping freight budget");
// "order_total" and "stock_value" are amounts, "tenant_total" and "max_value" are not.
const TOTAL_OF = set("order invoice bill cart basket line payment purchase sale sales sub net gross");
const VALUE_OF = set("order orders sale sales total net gross stock inventory cart basket deal contract asset purchase customer lifetime transaction invoice product book market");
const ASIDE = set("per by with without before after from over under above below incl excl"); // revenue_per_customer, tenants_with_email
const SPEED = set("exchange fx hourly daily day pay billing room frame heart bit data sample"); // rates that are not a percentage

const wordsOf = (col: string) => col.replace(/([a-z])([A-Z])/g, "$1_$2").toLowerCase().split(/[^a-z]+/).filter(Boolean);

function measureKind(col: string, sample: Cell[]): "money" | "percent" | "number" {
  const all = wordsOf(col), aside = all.findIndex((w, i) => i > 0 && ASIDE.has(w));
  const words = aside > 0 ? all.slice(0, aside) : all;
  const last = words.at(-1) ?? "", before = words.at(-2) ?? "";
  const has = (kind: Set<string>) => words.some((w) => kind.has(w));
  if (all.some((w) => /^(pct|percent|percentage)$/.test(w))) return "percent";
  if (has(COUNT) && !AMOUNT_LAST.has(last)) return "number";
  if (words.includes("share") && !AMOUNT.has(last)) return "percent";
  if (last === "rate") return SPEED.has(before) ? "number" : "percent";
  const cents = sample.some((v) => typeof v === "number" && !Number.isInteger(v));
  if (last === "value") return VALUE_OF.has(before) || has(AMOUNT) ? "money" : "number";
  if (last === "total") return TOTAL_OF.has(before) || has(AMOUNT) || (cents && (!before || before === "grand")) ? "money" : "number";
  if (AMOUNT.has(last)) return "money";
  const sum = has(AMOUNT) || words.some((w) => /^(total|sum|net|gross)$/.test(w));
  if (OWED.has(last) || last === "taxes") return sum ? "money" : "number";
  if (last.endsWith("s")) return sum && cents && OWED.has(last.slice(0, -1)) ? "money" : "number"; // total_payments, sales_reps
  return has(AMOUNT) ? "money" : "number"; // revenue_online, aov_effect
}

const BADGE_COL = /(status|channel|method|customer_type|^type$|carrier)/i;
const DATE_RE = /^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$/;

export type Kind = "money" | "percent" | "number" | "date" | "badge" | "active" | "id" | "text";

export function columnKind(col: string, sample: Cell[]): Kind {
  const c = col.toLowerCase();
  if (c === "is_active") return "active";
  const firstVal = sample.find((v) => v !== null && v !== undefined);
  const many = typeof firstVal === "number" && wordsOf(col).some((w) => COUNT.has(w) || w === "total" || w === "channels" || w === "methods"); // how many
  if (BADGE_COL.test(c) && !many) return "badge";
  if (typeof firstVal === "number") {
    if (/(_id$|^id$)/.test(c)) return "id";
    return measureKind(col, sample);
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
    k === "number" && EFFECT.test(columns[i]) && !wordsOf(columns[i]).some((w) => COUNT.has(w)) && rows.some((r) => typeof r[i] === "number" && !Number.isInteger(r[i])) ? "money" : k);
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
/** The months of a forecast below those it was made from, each marked as what it is. */
export function withForecast(columns: string[], f: Forecast): [string[], Cell[][]] {
  return [[...columns, "likely_low", "likely_high", "kind"], [
    ...f.history!.map((h): Cell[] => [h.period, h.value, null, null, "past"]),
    ...f.forecast.map((p): Cell[] => [p.period, p.value, p.lo, p.hi, "forecast"])]];
}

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
