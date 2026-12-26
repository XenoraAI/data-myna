import { Download, TriangleAlert } from "lucide-react";
import { lazy, Suspense, useCallback, useMemo, useRef, useState } from "react";
import { CHART_LABEL, chartTitle, latestChange, measuresOf, pickCharts, type ChartType, type DrillTarget } from "@/lib/nlsql/chart";
import { cutNote, toCsv, withForecast } from "@/lib/nlsql/format";
import type { Cell, Forecast } from "@/lib/nlsql/types";
import { Button, Segmented, Select } from "@/ui/primitives";
import { DataTable } from "./data-table";

// ECharts is large: load it with the first chart, not with the window.
const EChart = lazy(() => import("./echart").then((m) => ({ default: m.EChart })));
export const title = (c: string) => c.replace(/_/g, " ").replace(/^\w/, (x) => x.toUpperCase());

function save(href: string, name: string) {
  Object.assign(document.createElement("a"), { href, download: name }).click();
}
export function saveCsv(columns: string[], rows: Cell[][], name = "result", cut = false) {
  // The mark at the start makes Excel read the file as UTF-8.
  const url = URL.createObjectURL(new Blob(["\ufeff", toCsv(columns, rows, cut)], { type: "text/csv" }));
  save(url, `${name.replace(/[^\p{L}\p{N} _-]+/gu, "").trim().slice(0, 60) || "result"}.csv`);
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** A result as a table or as any chart that fits its shape. */
export function ChartView({ columns, rows: found, truncated, question = "", hint, currency, forecasts, onAsk, table = true }: {
  columns: string[]; rows: Cell[][]; truncated?: boolean; question?: string; hint?: string | null; currency?: string; forecasts?: Forecast[];
  onAsk?: (q: string) => void; /** The editor shows its own table. */ table?: boolean;
}) {
  const charts = useMemo(() => pickCharts(columns, found, question, hint), [columns, found, question, hint]);
  const [picked, setPicked] = useState<"table" | ChartType>(charts[0] ?? "table");
  const view = picked === "table" || charts.includes(picked) ? picked : charts[0] ?? "table";
  const measures = useMemo(() => measuresOf(columns, found, question), [columns, found, question]);
  const [measure, setMeasure] = useState<number>();
  const shown = measure ?? measures.initial;
  const forecast = forecasts?.find((f) => f.column === columns[shown]);
  // Next to a forecast: every month up to it, without the one that is still running.
  const rows = useMemo(() => (forecast?.history && (view === "line" || view === "area") ? forecast.history.map((h): Cell[] => [h.period, h.value]) : found), [forecast, view, found]);
  const head = useMemo(() => (view === "table" ? null : chartTitle(view, columns, rows, shown, currency)), [view, columns, rows, shown, currency]);
  const note = truncated && cutNote(rows.length);
  // The last rows of a cut-off result are not the latest period.
  const latest = useMemo(() => ((view === "line" || view === "area") && !truncated ? latestChange(columns, rows, shown, currency) : undefined), [view, columns, rows, shown, currency, truncated]);
  const png = useRef<() => string>(null);
  const onReady = useCallback((f: () => string) => { png.current = f; }, []);
  const drill = (t: DrillTarget) =>
    onAsk?.(`Break down ${(view === "scatter" ? columns.at(-1)! : columns[shown]).replace(/_/g, " ")} where ${t.map((f) => `${f.column.replace(/_/g, " ")} is "${f.value}"`).join(" and ")}`);

  if (!table && !charts.length) return <p className="p-6 text-muted">These rows have no shape a chart can show. A chart needs a number column and a name or date column.</p>;
  const views = table ? (["table", ...charts] as const) : charts;
  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-2">
        {views.length > 1 && <Segmented label="Show as" value={view} onChange={setPicked} options={views.map((v) => ({ value: v, label: v === "table" ? "Table" : CHART_LABEL[v] }))} />}
        {view !== "table" && view !== "scatter" && measures.options.length > 1 && (
          <Select aria-label="Measure" value={shown} onChange={(e) => setMeasure(Number(e.target.value))} className="w-44">
            {measures.options.map((m) => <option key={m} value={m}>{title(columns[m])}</option>)}
          </Select>
        )}
        <div className="ml-auto flex gap-1">
          {view !== "table" && <Button variant="ghost" small icon={Download} onClick={() => png.current && save(png.current(), "chart.png")}>PNG</Button>}
          {table && <Button variant="ghost" small icon={Download} onClick={() => forecast?.history ? saveCsv(...withForecast(columns, forecast), question) : saveCsv(columns, found, question, truncated)}>CSV</Button>}
        </div>
      </div>
      {note && <p className="flex gap-2.5 rounded-lg bg-warn-soft px-3 py-2"><TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" />{note} Ask for a summary or add a filter to cover all of them.</p>}
      {view === "table" ? <DataTable columns={columns} rows={rows} currency={currency} partial={truncated} /> : (
        <figure className="rounded-xl border bg-panel p-4">
          <figcaption className="mb-3 flex items-start justify-between gap-6">
            <div><h3 className="text-base font-medium">{head!.title}</h3>{head!.subtitle && <p className="text-xs text-muted">{head!.subtitle}</p>}</div>
            {latest && (
              <p className="text-right text-xs text-muted">{latest.period} <span className="text-base font-semibold text-ink tabular-nums">{latest.value}</span>
                {latest.change && <span className="block tabular-nums">{latest.change}</span>}</p>
            )}
          </figcaption>
          <Suspense fallback={<div className="h-[300px]" />}>
            <EChart type={view} columns={columns} rows={rows} currency={currency} title={head!.title} subtitle={[head!.subtitle, note].filter(Boolean).join(". ")} measure={shown} onDrill={onAsk && drill} onReady={onReady} forecast={forecast} />
          </Suspense>
          {onAsk && <p className="mt-2 text-xs text-faint">Click a mark to break it down.</p>}
        </figure>
      )}
    </div>
  );
}
