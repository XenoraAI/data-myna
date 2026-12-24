/**
 * Chart picking + ECharts options for SQL results.
 *
 * pickCharts() looks at the result's shape (time / category / measure columns) and returns the
 * chart types that fit, best first. The model's optional `chart` hint and words in the question
 * ("share", "trend", "80%") only reorder that list; they can never force a chart the data can't draw.
 * Mark specs follow the dataviz rules: bars <=24px with 4px rounded ends, 2px lines, 2px surface
 * gaps between touching fills, one y-axis only, categorical colours in fixed order.
 */
import type { EChartsCoreOption } from "echarts/core";
import { DEFAULT_CURRENCY, columnKinds, formatCell, type Kind } from "./format.ts";
import type { Cell, Forecast } from "./types.ts";

export type ChartType = "line" | "area" | "bar" | "stacked" | "grouped" | "donut" | "heatmap" | "scatter" | "pareto";

export const CHART_LABEL: Record<ChartType, string> = {
  line: "Line",
  area: "Area",
  bar: "Bar",
  stacked: "Stacked",
  grouped: "Grouped",
  donut: "Donut",
  heatmap: "Heatmap",
  scatter: "Scatter",
  pareto: "Pareto",
};

type Role = "time" | "cat" | "measure" | "skip";

export interface Shape {
  time?: number; // column index
  cats: number[];
  measures: number[];
  kinds: Kind[];
}

const TIME_NAME = /(^|_)(month|date|day|week|quarter|year|period|yr|mon)(_|$)/i;
const TIME_VALUE = /^\d{4}-(\d{2}|Q[1-4])$|^\d{4}-\d{2}-\d{2}/;

function role(col: string, kind: Kind, sample: Cell[]): Role {
  if (kind === "id") return "skip";
  const first = sample.find((v) => v !== null);
  if (kind === "date" || (typeof first === "string" && TIME_VALUE.test(first))) return "time";
  // Name hint only for non-measures or bare period columns ("year", "order_month"): "units_per_day" is a measure.
  const measure = kind === "money" || kind === "number" || kind === "percent";
  if (TIME_NAME.test(col) && !/(^|_)per_/i.test(col) && (!measure || /^(\w+_)?(year|yr|month|mon|quarter|week)$/i.test(col))) return "time";
  if (kind === "money" || kind === "number" || kind === "percent") return "measure";
  return "cat";
}

export function shapeOf(columns: string[], rows: Cell[][]): Shape {
  const kinds = columnKinds(columns, rows);
  const roles = columns.map((c, i) => role(c, kinds[i], rows.map((r) => r[i])));
  let cats = roles.flatMap((r, i) => (r === "cat" ? [i] : []));
  // An entity list (sku, name, brand per row) is one category, not a grid: if some text column is unique
  // per row it already identifies the row, so keep just that one (prefer a *name* column for the label).
  const unique = cats.filter((i) => new Set(rows.map((r) => String(r[i]))).size === rows.length);
  if (cats.length > 1 && unique.length) cats = [unique.find((i) => /name/i.test(columns[i])) ?? unique[0]];
  return {
    time: roles.indexOf("time") >= 0 ? roles.indexOf("time") : undefined,
    cats,
    measures: roles.flatMap((r, i) => (r === "measure" ? [i] : [])),
    kinds,
  };
}

/** Whether the time column can be sorted as text or numbers ("2026-08", 2026) and which way the rows run. */
function timeOrder(rows: Cell[][], i: number): "asc" | "desc" | "mixed" | "unknown" {
  const v = rows.map((r) => r[i]);
  if (!v.every((x) => typeof x === "number" || (typeof x === "string" && TIME_VALUE.test(x)))) return "unknown";
  const steps = v.slice(1).map((x, k) => (x! > v[k]! ? 1 : x! < v[k]! ? -1 : 0));
  return steps.every((d) => d >= 0) ? "asc" : steps.every((d) => d <= 0) ? "desc" : "mixed";
}

const distinct = (rows: Cell[][], i: number) => new Set(rows.map((r) => String(r[i]))).size;
const nonNegative = (rows: Cell[][], i: number) => rows.every((r) => typeof r[i] === "number" && (r[i] as number) >= 0);

/** Chart types that can draw this result, best first. Empty = table only. */
export function pickCharts(columns: string[], rows: Cell[][], question = "", hint?: string | null): ChartType[] {
  if (rows.length < 2) return [];
  const s = shapeOf(columns, rows);
  if (!s.measures.length) return [];
  const y = s.measures[s.measures.length - 1];
  let out: ChartType[] = [];

  if (s.time !== undefined) {
    const series = s.cats[0];
    if (series !== undefined) out = distinct(rows, series) <= 8 ? ["line", "area", "stacked", "heatmap"] : ["heatmap"];
    // Repeated periods (separate year and month columns) have no single time axis to draw on.
    else if (distinct(rows, s.time) < rows.length) return [];
    // Ranked rows ("top 5 months") read as bars in that order; a line needs time order.
    else out = timeOrder(rows, s.time) === "mixed" ? ["bar", "line", "area"] : ["line", "area", "bar"];
  } else if (s.cats.length >= 2) {
    out = distinct(rows, s.cats[1]) <= 8 ? ["stacked", "grouped", "heatmap"] : ["heatmap"];
  } else if (s.cats.length === 1) {
    out = ["bar"];
    if (rows.length <= 8 && nonNegative(rows, y)) out.push("donut");
    if (rows.length >= 5 && nonNegative(rows, y)) out.push("pareto");
    if (s.measures.length >= 2 && rows.length >= 6) out.push("scatter");
  } else if (s.measures.length >= 2 && rows.length >= 6) {
    out = ["scatter"];
  }

  // Rates don't add up: 40% and 50% must not stack to 90%. A column of shares does.
  if (s.kinds[y] === "percent" && !/share/i.test(columns[y])) {
    out = out.filter((t) => !["stacked", "area", "donut", "pareto"].includes(t) || (t === "area" && !s.cats.length));
  }

  const q = question.toLowerCase();
  const prefer = (t: ChartType) => {
    if (out.includes(t)) out = [t, ...out.filter((x) => x !== t)];
  };
  if (/\b(share|split|mix|proportion|distribution|percentage of)\b/.test(q)) prefer("donut");
  if (/pareto|80\s?%|cumulative|contribut/.test(q)) prefer("pareto");
  if (/\b(vs|versus|correlat|relationship)\b/.test(q)) prefer("scatter");
  if (hint && (CHART_LABEL as Record<string, string>)[hint]) prefer(hint as ChartType);
  return out;
}

// ---------- theme ----------

export interface ChartTheme {
  surface: string; ink: string; muted: string; line: string; faint: string;
  single: string; cats: string[]; seq: string[]; font: string;
}

export function readTheme(el: Element): ChartTheme {
  const cs = getComputedStyle(el);
  const v = (n: string) => cs.getPropertyValue(n).trim();
  return {
    surface: v("--panel"), ink: v("--ink"), muted: v("--muted"), line: v("--line"), faint: v("--faint"),
    single: v("--chart-1"),
    cats: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => v(`--cat-${i}`)),
    seq: [1, 2, 3, 4, 5].map((i) => v(`--seq-${i}`)),
    font: cs.fontFamily,
  };
}

// ---------- formatting ----------

/** Compact money/number for axes: 1.2 Cr, 45.3 L, 12K for rupees; $1.2M, $45K otherwise. */
export function compact(v: number, kind: Kind, currency = DEFAULT_CURRENCY): string {
  if (kind === "money" && !currency) kind = "number";
  if (kind === "percent") return `${+v.toFixed(1)}%`;
  if (currency !== "INR")
    return new Intl.NumberFormat("en-US", {
      notation: "compact", minimumFractionDigits: 0, maximumFractionDigits: 1, ...(kind === "money" ? { style: "currency", currency } : {}),
    }).format(v);
  const a = Math.abs(v);
  const pre = kind === "money" ? "₹" : "";
  if (a >= 1e7) return `${pre}${+(v / 1e7).toFixed(1)} Cr`;
  if (a >= 1e5) return `${pre}${+(v / 1e5).toFixed(1)} L`;
  if (a >= 1e3) return `${pre}${+(v / 1e3).toFixed(1)}K`;
  return `${pre}${+v.toFixed(2)}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function timeLabel(v: Cell): string {
  const s = String(v);
  let m = /^(\d{4})-(\d{2})$/.exec(s);
  if (m) return `${MONTHS[+m[2] - 1]} ${m[1].slice(2)}`;
  m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
  if (m) return `${+m[3]} ${MONTHS[+m[2] - 1]} ${m[1].slice(2)}`;
  return s;
}

const nice = (c: string) => c.replace(/_/g, " ").replace(/^\w/, (x) => x.toUpperCase());
const esc = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`); // tooltip HTML: labels are data

// ---------- options ----------

export type DrillTarget = { column: string; value: string }[];

/** The one measure whose name the question uses ("monthly revenue" -> net_revenue), if exactly one does. */
function askedFor(measures: number[], columns: string[], question: string): number | undefined {
  const stem = (w: string) => w.toLowerCase().replace(/s$/, "");
  const asked = new Set((question.match(/[a-z]+/gi) ?? []).map(stem));
  const named = measures.filter((m) => columns[m].split(/[^a-z]+/i).some((w) => w.length > 3 && !/^(total|number|count|value|average)$/i.test(w) && asked.has(stem(w))));
  return named.length === 1 ? named[0] : undefined;
}

/** Measure columns for the measure picker, plus the one to open on. */
export function measuresOf(columns: string[], rows: Cell[][], question = ""): { options: number[]; initial: number } {
  const s = shapeOf(columns, rows);
  // The measure the rows are ranked by (values monotonic down the result) is what the question asked about.
  // Not when the rows run in time: there a measure that only grows is a coincidence.
  const byTime = s.time !== undefined && ["asc", "desc"].includes(timeOrder(rows, s.time));
  const ranked = byTime ? undefined : s.measures.find((m) => {
    const v = rows.map((r) => Number(r[m] ?? 0));
    return v.length > 2 && (v.every((x, i) => i === 0 || x <= v[i - 1]) || v.every((x, i) => i === 0 || x >= v[i - 1]));
  });
  const money = s.measures.find((m) => s.kinds[m] === "money");
  return { options: s.measures, initial: askedFor(s.measures, columns, question) ?? ranked ?? money ?? s.measures[s.measures.length - 1] };
}

/** Heading of a chart: what is measured, by what, and over which period. */
export function chartTitle(type: ChartType, columns: string[], rows: Cell[][], measure: number, currency = DEFAULT_CURRENCY): { title: string; subtitle: string } {
  const s = shapeOf(columns, rows);
  const lower = (i: number) => columns[i].replace(/_/g, " ");
  const unit = (m: number) => (s.kinds[m] === "money" ? currency : s.kinds[m] === "percent" ? "%" : "");
  let period = "";
  if (s.time !== undefined) {
    const v = rows.map((r) => r[s.time!]).filter((x) => x !== null).sort((a, b) => (a! < b! ? -1 : a! > b! ? 1 : 0));
    if (v.length > 1 && timeOrder(rows, s.time) !== "unknown") period = `${timeLabel(v[0])} to ${timeLabel(v[v.length - 1])}`;
  }
  if (type === "scatter") {
    const [x, y] = s.measures.slice(-2);
    return { title: `${nice(columns[y])} against ${lower(x)}`, subtitle: period };
  }
  const by = (s.time !== undefined ? [s.time, ...s.cats.slice(0, 1)] : s.cats.slice(0, type === "stacked" || type === "grouped" || type === "heatmap" ? 2 : 1)).map(lower);
  return {
    title: `${type === "pareto" ? "Share of " + lower(measure) : nice(columns[measure])}${by.length ? ` by ${by.join(" and ")}` : ""}`,
    subtitle: [period, type === "pareto" ? "%" : unit(measure)].filter(Boolean).join(", "),
  };
}

/** Newest value of a time series and how it moved since the period before. Undefined when there is no single series. */
export function latestChange(columns: string[], rows: Cell[][], measure: number, currency = DEFAULT_CURRENCY): { period: string; value: string; change: string | null } | undefined {
  const s = shapeOf(columns, rows);
  const ti = s.time;
  if (ti === undefined || s.cats.length || rows.length < 2 || timeOrder(rows, ti) === "unknown" || distinct(rows, ti) < rows.length) return undefined;
  const [prev, last] = [...rows].sort((a, b) => (a[ti]! < b[ti]! ? -1 : 1)).slice(-2);
  const now = last[measure], before = prev[measure];
  if (typeof now !== "number") return undefined;
  let change: string | null = null;
  if (typeof before === "number") {
    const sign = (n: number, unit: string) => (Math.abs(n) < 0.05 ? "No change" : `${n > 0 ? "+" : "\u2212"}${Math.abs(n).toFixed(1)}${unit}`);
    const delta = s.kinds[measure] === "percent" ? sign(now - before, " pts") : before > 0 ? sign(((now - before) / before) * 100, "%") : null;
    change = delta && `${delta} from ${timeLabel(prev[ti])}`;
  }
  return { period: timeLabel(last[ti]), value: compact(now, s.kinds[measure], currency), change };
}

// Adding these up means nothing (rates, unit prices, balances) or counts things twice (customers per region).
const NOT_ADDITIVE = /^(avg|average|mean|median|min|max|rate|ratio|price|aov|per|pct|percent|share|balance|level|stock|hand|rank|age|days|hours|score|rating|cumulative|running|growth|change|distinct|unique|customers?|users?|visitors?|year|month|week|day|quarter|lat|lon|limit|target)$/i;

/** Column totals for the table's last row; null where a sum would mislead. Undefined when no column has one. */
export function totalsOf(columns: string[], rows: Cell[][]): (number | null)[] | undefined {
  if (rows.length < 2) return undefined;
  const s = shapeOf(columns, rows);
  if (!s.cats.length && s.time === undefined) return undefined;
  // The query already returned a total (or a ROLLUP row, whose label is empty).
  if (rows.some((r) => [...s.cats, ...(s.time === undefined ? [] : [s.time])].some((i) => r[i] === null || /^(grand |sub ?)?total/i.test(String(r[i]))))) return undefined;
  const totals = columns.map((c, i) =>
    i > 0 && s.measures.includes(i) && s.kinds[i] !== "percent" && !c.split(/[^a-z]+/i).some((w) => NOT_ADDITIVE.test(w))
      ? rows.reduce((a, r) => a + Number(r[i] ?? 0), 0) : null);
  return totals.some((t) => t !== null) ? totals : undefined;
}

export function buildOption(
  type: ChartType, columns: string[], rows: Cell[][], t: ChartTheme, measure?: number, fc?: Forecast, currency = DEFAULT_CURRENCY,
): { option: EChartsCoreOption; drill: (params: { name?: string; seriesName?: string; data?: unknown }) => DrillTarget | null } {
  const s = shapeOf(columns, rows);
  // One measure per chart (never two y-scales); scatter keeps its two.
  if (measure !== undefined && type !== "scatter" && s.measures.includes(measure)) s.measures = [measure];
  const yi = s.measures[s.measures.length - 1];
  const yKind = s.kinds[yi];
  const whole = rows.every((r) => r[yi] === null || Number.isInteger(r[yi]));
  const fmtFull = (v: number) => formatCell(v, yKind, currency, whole);

  const axisCommon = {
    axisLine: { lineStyle: { color: t.line } },
    axisTick: { show: false },
    axisLabel: { color: t.muted, fontSize: 12, fontFamily: t.font, hideOverlap: true },
    splitLine: { lineStyle: { color: t.line, width: 1 } },
  };
  const valueAxis = (kind: Kind, extra: object = {}) => ({
    type: "value", ...axisCommon, axisLine: { show: false },
    axisLabel: { ...axisCommon.axisLabel, formatter: (v: number) => compact(v, kind, currency) }, ...extra,
  });
  const base = {
    textStyle: { fontFamily: t.font, color: t.ink },
    animationDuration: 400,
    tooltip: {
      backgroundColor: t.surface, borderColor: t.line, borderWidth: 1, padding: [8, 10],
      textStyle: { color: t.ink, fontSize: 12, fontFamily: t.font },
      extraCssText: "box-shadow:0 6px 20px -8px rgb(0 0 0 / .25);border-radius:8px;",
    },
    grid: { left: 8, right: 24, top: 36, bottom: 8, containLabel: true },
  };
  const legend = (show: boolean) =>
    show ? { top: 0, left: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, textStyle: { color: t.muted, fontSize: 12 } } : { show: false };
  const tipRow = (color: string, name: string, value: string) =>
    `<div style="display:flex;align-items:center;gap:8px;margin-top:2px"><span style="width:10px;height:2px;background:${color};border-radius:1px"></span><b style="font-weight:600">${esc(value)}</b><span style="color:${t.muted}">${esc(name)}</span></div>`;

  // Pivot (x, series, value) -> one row per x, one series per category.
  const pivot = (xi: number, si: number, vi: number) => {
    const xs: string[] = [], ss: string[] = [];
    const cell = new Map<string, number>();
    for (const r of rows) {
      const x = String(r[xi]), sv = String(r[si]);
      if (!xs.includes(x)) xs.push(x);
      if (!ss.includes(sv)) ss.push(sv);
      cell.set(`${x}\u0000${sv}`, (cell.get(`${x}\u0000${sv}`) ?? 0) + Number(r[vi] ?? 0));
    }
    return { xs, ss, at: (x: string, sv: string) => cell.get(`${x}\u0000${sv}`) ?? null };
  };

  const noDrill = () => null;

  // ---- time series ----
  // A line runs left to right in time, whatever order the query returned.
  if ((type === "line" || type === "area") && s.time !== undefined && !s.cats.length && ["desc", "mixed"].includes(timeOrder(rows, s.time))) {
    const ti = s.time;
    rows = [...rows].sort((a, b) => (a[ti]! < b[ti]! ? -1 : a[ti]! > b[ti]! ? 1 : 0));
  }
  if ((type === "line" || type === "area" || type === "bar") && s.time !== undefined && s.cats.length === 0) {
    const ti = s.time;
    const ys = [yi];
    const multi = false;
    // Forecast (line/area only): history solid, forecast dashed from the last actual point, 80% range as a band.
    const counts = rows.every((r) => Number.isInteger(Number(r[yi]))); // whole-number history: show whole forecasts
    const rnd = (v: number) => (counts ? Math.round(v) : v);
    const f = fc && type !== "bar" && fc.column === columns[yi] && fc.forecast.length
      ? fc.forecast.map((p) => ({ period: p.period, value: rnd(p.value), lo: rnd(p.lo), hi: rnd(p.hi) }))
      : null;
    const hist = rows.map((r) => String(r[ti]));
    const xs = f ? [...hist, ...f.map((p) => p.period)] : hist;
    const pad = (n: number) => Array<null>(n).fill(null);
    const fAt = new Map((f ?? []).map((p) => [p.period, p]));
    const lastActual = rows.length ? (rows[rows.length - 1][yi] as number) : null;
    const forecastSeries = f
      ? [
          // band fans out from the last actual point, so a 1-month forecast still shows its range
          { type: "line", name: "_lo", stack: "band", data: [...pad(hist.length - 1), lastActual, ...f.map((p) => p.lo)], lineStyle: { opacity: 0 }, symbol: "none", silent: true },
          { type: "line", name: "_band", stack: "band", data: [...pad(hist.length - 1), 0, ...f.map((p) => p.hi - p.lo)], lineStyle: { opacity: 0 }, symbol: "none", silent: true,
            areaStyle: { color: t.single, opacity: 0.12 } },
          { type: "line", name: "Forecast", data: [...pad(hist.length - 1), { value: lastActual, symbol: "none" }, ...f.map((p) => p.value)], symbol: "circle", symbolSize: 7,
            showSymbol: true, itemStyle: { color: t.surface, borderColor: t.single, borderWidth: 2 },
            lineStyle: { width: 2, color: t.single, type: "dashed" },
            endLabel: { show: true, color: t.ink, fontSize: 12, formatter: (p: { value: number }) => compact(p.value, yKind, currency) } },
        ]
      : [];
    return {
      option: {
        ...base,
        tooltip: {
          ...base.tooltip, trigger: "axis",
          axisPointer: { type: type === "bar" ? "shadow" : "line", lineStyle: { color: t.faint, width: 1 }, shadowStyle: { color: t.line, opacity: 0.4 } },
          formatter: (ps: { axisValue: string; color: string; seriesName: string; value: number | null }[]) => {
            const fp = fAt.get(ps[0].axisValue);
            const body = fp
              ? tipRow(t.single, `forecast, 80% range ${fmtFull(fp.lo)} – ${fmtFull(fp.hi)}`, fmtFull(fp.value))
              : ps.filter((p) => !p.seriesName.startsWith("_") && p.seriesName !== "Forecast" && p.value != null)
                  .map((p) => tipRow(p.color, p.seriesName, fmtFull(p.value as number))).join("");
            return `<div style="color:${t.muted}">${esc(timeLabel(ps[0].axisValue))}</div>` + body;
          },
        },
        legend: f ? { ...legend(true), data: [nice(columns[yi]), "Forecast"] } : legend(multi),
        grid: { ...base.grid, top: f ? 36 : multi ? 36 : 16, right: f ? 44 : multi ? base.grid.right : 64 },
        dataZoom: xs.length > 36 ? [{ type: "inside" }] : [],
        xAxis: { type: "category", data: xs, boundaryGap: type === "bar", ...axisCommon, splitLine: { show: false }, axisLabel: { ...axisCommon.axisLabel, formatter: timeLabel, hideOverlap: true } },
        yAxis: valueAxis(yKind),
        series: [...ys.map((m, k) => {
          const color = multi ? t.cats[k] : t.single;
          return type === "bar"
            ? { type: "bar", name: nice(columns[m]), data: rows.map((r) => r[m]), barMaxWidth: 24, itemStyle: { color, borderRadius: [4, 4, 0, 0] } }
            : {
                type: "line", name: nice(columns[m]), data: [...rows.map((r) => r[m]), ...pad(xs.length - hist.length)], smooth: false, showSymbol: xs.length <= 30,
                symbol: "circle", symbolSize: 8, itemStyle: { color, borderColor: t.surface, borderWidth: 2 },
                lineStyle: { width: 2, color, cap: "round", join: "round" },
                areaStyle: type === "area" ? { color, opacity: 0.1 } : undefined,
                endLabel: !multi && !f ? { show: true, color: t.ink, fontSize: 12, formatter: (p: { value: number }) => compact(p.value, yKind, currency) } : undefined,
              };
        }), ...forecastSeries],
      },
      drill: (p) => (p.name && !fAt.has(p.name) ? [{ column: columns[ti], value: p.name }] : null),
    };
  }

  // ---- time x category (multi-line / stacked area) ----
  if ((type === "line" || type === "area" || type === "stacked") && s.time !== undefined && s.cats.length > 0) {
    const ti = s.time, si = s.cats[0];
    const { xs, ss, at } = pivot(ti, si, yi);
    xs.sort();
    const stacked = type !== "line";
    return {
      option: {
        ...base,
        legend: legend(true),
        tooltip: {
          ...base.tooltip, trigger: "axis", axisPointer: { type: "line", lineStyle: { color: t.faint } },
          formatter: (ps: { axisValue: string; color: string; seriesName: string; value: number | null }[]) =>
            `<div style="color:${t.muted}">${esc(timeLabel(ps[0].axisValue))}</div>` +
            [...ps].sort((a, b) => (b.value ?? 0) - (a.value ?? 0)).map((p) => tipRow(p.color, p.seriesName, p.value == null ? "—" : fmtFull(p.value))).join(""),
        },
        xAxis: { type: "category", data: xs, boundaryGap: type === "stacked", ...axisCommon, splitLine: { show: false }, axisLabel: { ...axisCommon.axisLabel, formatter: timeLabel, hideOverlap: true } },
        yAxis: valueAxis(yKind),
        series: ss.map((name, k) =>
          type === "stacked"
            ? { type: "bar", name, stack: "s", data: xs.map((x) => at(x, name)), barMaxWidth: 24, itemStyle: { color: t.cats[k], borderColor: t.surface, borderWidth: 1 } }
            : {
                type: "line", name, data: xs.map((x) => at(x, name)), stack: stacked ? "s" : undefined, showSymbol: false,
                symbol: "circle", symbolSize: 8, itemStyle: { color: t.cats[k], borderColor: t.surface, borderWidth: 2 },
                lineStyle: { width: 2, color: t.cats[k] }, areaStyle: stacked ? { color: t.cats[k], opacity: 0.1 } : undefined,
              },
        ),
      },
      drill: (p) => (p.seriesName ? [{ column: columns[ti], value: p.name ?? "" }, { column: columns[si], value: p.seriesName }].filter((x) => x.value) : null),
    };
  }

  // ---- category x category (stacked / grouped) ----
  if ((type === "stacked" || type === "grouped") && s.cats.length >= 2) {
    const [xi, si] = s.cats;
    const { xs, ss, at } = pivot(xi, si, yi);
    return {
      option: {
        ...base,
        legend: legend(true),
        tooltip: {
          ...base.tooltip, trigger: "axis", axisPointer: { type: "shadow", shadowStyle: { color: t.line, opacity: 0.4 } },
          formatter: (ps: { axisValue: string; color: string; seriesName: string; value: number | null }[]) =>
            `<div style="color:${t.muted}">${esc(ps[0].axisValue)}</div>` + ps.filter((p) => p.value != null).map((p) => tipRow(p.color, p.seriesName, fmtFull(p.value!))).join(""),
        },
        xAxis: { type: "category", data: xs, ...axisCommon, splitLine: { show: false }, axisLabel: { ...axisCommon.axisLabel, hideOverlap: true } },
        yAxis: valueAxis(yKind),
        series: ss.map((name, k) => ({
          type: "bar", name, stack: type === "stacked" ? "s" : undefined, data: xs.map((x) => at(x, name)), barMaxWidth: 24,
          itemStyle: { color: t.cats[k], borderColor: t.surface, borderWidth: 1, borderRadius: type === "grouped" ? [4, 4, 0, 0] : 0 },
        })),
      },
      drill: (p) => (p.name ? [{ column: columns[xi], value: p.name }, { column: columns[si], value: p.seriesName ?? "" }].filter((x) => x.value) : null),
    };
  }

  // ---- heatmap ----
  if (type === "heatmap") {
    const xi = s.time ?? s.cats[0];
    const si = s.time !== undefined ? s.cats[0] : s.cats[1];
    const { xs, ss, at } = pivot(xi, si, yi);
    if (s.time !== undefined) xs.sort();
    const data = xs.flatMap((x, i) => ss.map((sv, j) => [i, j, at(x, sv)]));
    const vals = data.map((d) => d[2]).filter((v): v is number => typeof v === "number");
    const isTime = s.time !== undefined;
    return {
      option: {
        ...base,
        grid: { ...base.grid, top: 8, bottom: 48 },
        tooltip: {
          ...base.tooltip, trigger: "item",
          formatter: (p: { value: [number, number, number | null] }) =>
            `<div style="color:${t.muted}">${esc(isTime ? timeLabel(xs[p.value[0]]) : xs[p.value[0]])}</div><b style="font-weight:600">${p.value[2] == null ? "—" : esc(fmtFull(p.value[2]))}</b> <span style="color:${t.muted}">${esc(ss[p.value[1]])}</span>`,
        },
        xAxis: { type: "category", data: xs, ...axisCommon, splitLine: { show: false }, axisLabel: { ...axisCommon.axisLabel, formatter: isTime ? timeLabel : undefined, hideOverlap: true } },
        yAxis: { type: "category", data: ss, ...axisCommon, axisLine: { show: false }, splitLine: { show: false } },
        visualMap: {
          min: Math.min(...vals), max: Math.max(...vals), calculable: false, orient: "horizontal", left: "center", bottom: 0,
          itemWidth: 10, itemHeight: 120, inRange: { color: t.seq }, textStyle: { color: t.muted, fontSize: 11 },
          text: [compact(Math.max(...vals), yKind, currency), compact(Math.min(...vals), yKind, currency)], textGap: 8,
        },
        series: [{
          type: "heatmap", data, itemStyle: { borderColor: t.surface, borderWidth: 2, borderRadius: 3 },
          emphasis: { itemStyle: { borderColor: t.ink, borderWidth: 1 } },
        }],
      },
      drill: (p) => {
        const v = p.data as [number, number] | undefined;
        return v ? [{ column: columns[xi], value: xs[v[0]] }, { column: columns[si], value: ss[v[1]] }] : null;
      },
    };
  }

  // ---- scatter ----
  if (type === "scatter") {
    const [xm, ym] = s.measures.slice(-2);
    const li = s.cats[0];
    return {
      option: {
        ...base,
        grid: { ...base.grid, top: 32, bottom: 28, left: 16 },
        tooltip: {
          ...base.tooltip, trigger: "item",
          formatter: (p: { data: [number, number, string] }) =>
            (li !== undefined ? `<div style="color:${t.muted}">${esc(p.data[2])}</div>` : "") +
            tipRow(t.single, nice(columns[ym]), formatCell(p.data[1], s.kinds[ym], currency)) +
            tipRow(t.faint, nice(columns[xm]), formatCell(p.data[0], s.kinds[xm], currency)),
        },
        xAxis: { ...valueAxis(s.kinds[xm]), name: nice(columns[xm]), nameLocation: "middle", nameGap: 28, nameTextStyle: { color: t.muted } },
        yAxis: { ...valueAxis(s.kinds[ym]), name: nice(columns[ym]), nameTextStyle: { color: t.muted, align: "left" } },
        series: [{
          type: "scatter", symbolSize: 10, data: rows.map((r) => [r[xm], r[ym], li !== undefined ? String(r[li]) : ""]),
          itemStyle: { color: t.single, borderColor: t.surface, borderWidth: 2, opacity: 0.9 },
          emphasis: { scale: 1.4 },
        }],
      },
      drill: (p) => {
        const d = p.data as [number, number, string] | undefined;
        return d && li !== undefined ? [{ column: columns[li], value: d[2] }] : null;
      },
    };
  }

  // ---- single category: bar / donut / pareto ----
  const ci = s.cats[0] ?? s.time ?? 0;
  const labels = rows.map((r) => String(r[ci]));

  if (type === "donut") {
    const total = rows.reduce((a, r) => a + Number(r[yi] ?? 0), 0) || 1;
    return {
      option: {
        ...base,
        tooltip: {
          ...base.tooltip, trigger: "item",
          formatter: (p: { name: string; value: number; color: string; percent: number }) => tipRow(p.color, `${p.name} (${p.percent}%)`, fmtFull(p.value)),
        },
        series: [{
          type: "pie", radius: ["52%", "76%"], center: ["50%", "54%"], padAngle: 1,
          itemStyle: { borderColor: t.surface, borderWidth: 2, borderRadius: 4 },
          label: {
            color: t.ink, fontSize: 12,
            formatter: (p: { name: string; value: number }) => `${p.name}  {m|${Math.round((p.value / total) * 100)}%}`,
            rich: { m: { color: t.muted, fontSize: 12 } },
          },
          labelLine: { lineStyle: { color: t.faint }, length: 8, length2: 10 },
          data: rows.map((r, k) => ({ name: String(r[ci]), value: r[yi], itemStyle: { color: t.cats[k] } })),
        }],
      },
      drill: (p) => (p.name ? [{ column: columns[ci], value: p.name }] : null),
    };
  }

  if (type === "pareto") {
    // One % axis for both marks: each item's share (bars) and the running total (line). No second scale.
    const sorted = rows.map((r) => ({ name: String(r[ci]), v: Number(r[yi] ?? 0) })).sort((a, b) => b.v - a.v);
    const total = sorted.reduce((a, x) => a + x.v, 0) || 1;
    let run = 0;
    const share = sorted.map((x) => +((x.v / total) * 100).toFixed(1));
    const cum = sorted.map((x) => +(((run += x.v) / total) * 100).toFixed(1));
    return {
      option: {
        ...base,
        legend: legend(true),
        tooltip: {
          ...base.tooltip, trigger: "axis", axisPointer: { type: "shadow", shadowStyle: { color: t.line, opacity: 0.4 } },
          formatter: (ps: { dataIndex: number; color: string }[]) => {
            const i = ps[0].dataIndex;
            return `<div style="color:${t.muted}">${esc(sorted[i].name)}</div>` + tipRow(t.single, `${share[i]}% of total`, fmtFull(sorted[i].v)) + tipRow(t.cats[1], "cumulative", `${cum[i]}%`);
          },
        },
        xAxis: { type: "category", data: sorted.map((x) => x.name), ...axisCommon, splitLine: { show: false }, axisLabel: { ...axisCommon.axisLabel, hideOverlap: true, rotate: sorted.length > 8 ? 30 : 0 } },
        yAxis: valueAxis("percent", { max: 100 }),
        series: [
          { type: "bar", name: "Share of total", data: share, barMaxWidth: 24, itemStyle: { color: t.single, borderRadius: [4, 4, 0, 0] } },
          {
            type: "line", name: "Cumulative share", data: cum, symbol: "circle", symbolSize: 8, showSymbol: sorted.length <= 20,
            lineStyle: { width: 2, color: t.cats[1] }, itemStyle: { color: t.cats[1], borderColor: t.surface, borderWidth: 2 },
            markLine: {
              silent: true, symbol: "none", lineStyle: { type: [6, 4], width: 1.5, color: t.muted },
              label: { formatter: "80%", color: t.muted, position: "insideEndTop" }, data: [{ yAxis: 80 }],
            },
          },
        ],
      },
      drill: (p) => (p.name ? [{ column: columns[ci], value: p.name }] : null),
    };
  }

  // bar (default): horizontal, ranked order as returned, value at the tip
  const horizontal = labels.length > 0;
  const labelTips = rows.length <= 15;
  return {
    option: {
      ...base,
      grid: { ...base.grid, top: 8, right: labelTips ? 72 : 24 },
      tooltip: {
        ...base.tooltip, trigger: "item",
        formatter: (p: { name: string; value: number }) => `<div style="color:${t.muted}">${esc(p.name)}</div><b style="font-weight:600">${esc(fmtFull(p.value))}</b>`,
      },
      // Every bar carries its value: gridlines would only run through the labels.
      xAxis: horizontal ? valueAxis(yKind, labelTips ? { splitLine: { show: false }, axisLabel: { show: false } } : {}) : { type: "category", data: labels },
      yAxis: {
        type: "category", data: labels, inverse: true, ...axisCommon, axisLine: { lineStyle: { color: t.line } }, splitLine: { show: false },
        axisLabel: { ...axisCommon.axisLabel, width: 190, overflow: "truncate", formatter: (v: string) => (s.kinds[ci] === "badge" ? v.replace(/^\w/, (x) => x.toUpperCase()) : v) },
      },
      series: [{
        type: "bar", data: rows.map((r) => r[yi]), barMaxWidth: 24, itemStyle: { color: t.single, borderRadius: [0, 4, 4, 0] },
        emphasis: { itemStyle: { opacity: 0.85 } },
        label: labelTips ? { show: true, position: "right", color: t.muted, fontSize: 12, formatter: (p: { value: number }) => compact(p.value, yKind, currency) } : { show: false },
      }],
    },
    drill: (p) => (p.name ? [{ column: columns[ci], value: p.name }] : noDrill()),
  };
}
