import { Check, CircleSlash, Copy, Download, Pencil, Search, Square, Undo2, WandSparkles, X } from "lucide-react";
import { useDeferredValue, useMemo, useRef, useState } from "react";
import { ChartView } from "@/ask/chart-view";
import { exportFile, toError, uid, api, type RunsIn, type Schema, type Statement } from "@/lib/api";
import type { Cell } from "@/lib/nlsql/types";
import { createStore } from "@/lib/store";
import { toast, toastError } from "@/lib/state";
import { Button, cx, ErrorNote, IconButton, Menu, Segmented } from "@/ui/primitives";
import { TerminalButton } from "@/ui/terminal-button";
import { Grid, type Range, type Sort } from "./grid";
import { copyRows, type CopyAs } from "./sql-text";

const rowsText = (n: number) => `${n.toLocaleString()} ${n === 1 ? "row" : "rows"}`;
const timeText = (ms: number | null) => (ms === null ? "" : ms < 1000 ? ` in ${ms} ms` : ` in ${(ms / 1000).toFixed(1)} s`);

/** What a statement did, in a few words. */
export function outcome(r: Statement): string {
  if (r.status === "error") return "Failed";
  if (r.status === "skipped") return "Not run";
  if (r.status === "undone") return "Undone";
  if (r.status === "unknown") return "Not known if saved";
  if (!r.kind) return r.truncated ? `First ${rowsText(r.rows!.length)}` : rowsText(r.rows?.length ?? 0);
  return r.affected === null ? "Done" : `${rowsText(r.affected)} changed`;
}

function StatusIcon({ r }: { r: Statement }) {
  const look = "size-3 shrink-0";
  if (r.status === "ok") return <Check aria-label="Done" className={cx(look, "text-good")} />;
  if (r.status === "error") return <X aria-label="Failed" className={cx(look, "text-bad")} />;
  if (r.status === "skipped") return <CircleSlash aria-label="Not run" className={cx(look, "text-faint")} />;
  return <Undo2 aria-label={outcome(r)} className={cx(look, "text-warn")} />;
}

/** One tab per statement of a run. */
export function ResultTabs({ results, active, onChange }: { results: Statement[]; active: number; onChange: (i: number) => void }) {
  return (
    <div role="tablist" aria-label="Statements" className="flex h-8 shrink-0 items-center gap-0.5 overflow-x-auto border-b px-2 [scrollbar-width:none]">
      {results.map((r, i) => (
        <button key={i} type="button" role="tab" aria-selected={i === active} title={`${r.sql.slice(0, 500)}\n${outcome(r)}${timeText(r.elapsedMs)}`} onClick={() => onChange(i)}
          className={cx("flex h-6 max-w-52 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs", i === active ? "bg-active font-medium" : "text-muted hover:bg-hover")}>
          <StatusIcon r={r} /><span className="truncate">{i + 1} {r.sql.replace(/\s+/g, " ").slice(0, 60)}</span>
        </button>
      ))}
    </div>
  );
}

// One export at a time, also while another tab is shown.
const exporting = createStore<{ runId: string; rows: number } | null>(null);
type Kind = "csv" | "json" | "xlsx";

async function save(source: string, runsIn: RunsIn, name: string, kind: Kind, what: { sql: string } | { columns: string[]; rows: Cell[][] }) {
  if (exporting.get()) { toast("Another export is still running.", true); return; }
  try {
    const path = await window.desktop.chooseExport({ name, kind });
    if (!path) return;
    const runId = uid();
    exporting.set({ runId, rows: 0 });
    let rows = 0;
    await exportFile(source, { path, runId, ...runsIn, ...what }, (n) => { rows = n; exporting.set({ runId, rows: n }); });
    toast(`${rowsText(rows)} saved to ${path.split(/[\\/]/).at(-1)}`);
  } catch (e) {
    const error = toError(e);
    if (error.code === "CANCELLED") toast("Export stopped. No file was written.");
    else toastError(e);
  } finally { exporting.set(null); }
}

const KINDS: [Kind, string][] = [["csv", "CSV"], ["json", "JSON"], ["xlsx", "Excel"]];
const byValue = (a: Cell, b: Cell) => (typeof a === "number" && typeof b === "number" ? a - b : String(a).localeCompare(String(b), undefined, { numeric: true }));

export function Result({ r, name, source, runsIn, table, currency, dialect, onFix, onEditRows, children }: {
  r: Statement; name: string; source: string; runsIn: RunsIn; /** Its name in SQL, when the rows are of one table. */ table?: string; currency?: string; dialect: Schema["dialect"];
  onFix?: () => void; onEditRows?: () => void; children: React.ReactNode;
}) {
  const [mode, setMode] = useState<"table" | "chart">("table");
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState<Sort | null>(null);
  const range = useRef<Range | null>(null);
  const busy = exporting.use();
  const needle = useDeferredValue(filter.trim().toLowerCase());
  const { columns = [], rows = [] } = r;
  const shown = useMemo(() => {
    const hit = needle ? rows.filter((row) => row.some((v) => v !== null && String(typeof v === "object" ? JSON.stringify(v) : v).toLowerCase().includes(needle))) : rows;
    if (!sort) return hit;
    // Empty values stay at the end, whichever way it is sorted.
    return hit.toSorted((a, b) => { const x = a[sort.column], y = b[sort.column]; return x === null || y === null ? Number(x === null) - Number(y === null) : byValue(x, y) * (sort.down ? -1 : 1); });
  }, [rows, needle, sort]);
  const plan = r.kind === "Query plan" && (dialect === "postgres" || dialect === "duckdb");
  const grid = !!columns.length && !plan;

  const copy = (as: CopyAs, only: Range | null = range.current) => {
    const cols = only ? columns.slice(only.left, only.right + 1) : columns;
    const part = only ? shown.slice(only.top, only.bottom + 1).map((row) => row.slice(only.left, only.right + 1)) : shown;
    navigator.clipboard.writeText(copyRows(as, cols, part, dialect, table)).then(() => toast(`${rowsText(part.length)} copied`), toastError);
  };
  const files = (what: () => Parameters<typeof save>[4]) => KINDS.map(([kind, label]) => ({ label, disabled: !!busy, onSelect: () => void save(source, runsIn, name, kind, what()) }));

  return (
    <>
      <div className="flex min-h-9 shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b px-3 py-1 text-xs text-muted">
        {grid && <Segmented label="Show as" value={mode} onChange={setMode} options={[{ value: "table", label: "Table" }, { value: "chart", label: "Chart" }]} />}
        <span className="shrink-0 tabular-nums">{r.kind === "Query plan" ? "Query plan. The query was not run." : <>{needle ? `${shown.length.toLocaleString()} of ` : ""}{outcome(r)}{timeText(r.elapsedMs)}</>}</span>
        {grid && mode === "table" && <label className="flex h-6 w-40 min-w-24 items-center gap-1.5 rounded-md border px-2 focus-within:border-accent">
          <Search className="size-3 shrink-0" /><input type="search" aria-label="Filter these rows" placeholder="Filter rows" value={filter} onChange={(e) => { setFilter(e.target.value); range.current = null; }} className="min-w-0 flex-1 bg-transparent text-ink outline-none select-text focus-visible:outline-none" />
        </label>}
        <span className="flex-1" />
        {busy && <span className="flex items-center gap-1.5 tabular-nums">Exported {busy.rows.toLocaleString()}<IconButton label="Stop the export" icon={Square} onClick={() => api.cancel(busy.runId).catch(() => {})} /></span>}
        {onEditRows && <Button small variant="ghost" icon={Pencil} onClick={onEditRows}>Edit rows</Button>}
        {grid && <>
          <Menu align="end" trigger={<Button small variant="ghost" icon={Copy}>Copy</Button>} groups={[{ heading: "The selected cells, or all rows shown", items: [
            { label: "Rows", onSelect: () => copy("text") }, { label: "Rows with headings", onSelect: () => copy("headings") },
            { label: "INSERT statements", onSelect: () => copy("insert") }, { label: "JSON", onSelect: () => copy("json") }] }]} />
          <Menu align="end" trigger={<Button small variant="ghost" icon={Download}>Export</Button>} groups={[
            { heading: "The rows shown", items: files(() => ({ columns, rows: shown })) },
            { heading: "All rows of the query", items: r.kind ? [] : files(() => ({ sql: r.sql })) }]} />
        </>}
        {!r.kind && r.status === "ok" && <TerminalButton query={r.sql} />}
        {children}
      </div>
      <div className="min-h-0 flex-1">
        {r.error ? <div className="p-3"><ErrorNote error={r.error}>{onFix && <Button small icon={WandSparkles} onClick={onFix}>Fix with AI</Button>}</ErrorNote></div>
          : r.status === "skipped" ? <p className="grid h-full place-items-center text-faint">This statement was not run.</p>
            : r.status === "undone" ? <p className="grid h-full place-items-center text-muted">This change was undone, because a later statement of the run failed.</p>
              : r.status === "unknown" ? <p className="grid h-full place-items-center text-muted">It is not known whether this change was saved. Look at the data before you run it again.</p>
                : plan ? <pre className="selectable h-full overflow-auto p-3 font-mono text-xs leading-5">{rows.map((row) => row.at(-1)).join("\n")}</pre>
                  : !columns.length ? <p className="grid h-full place-items-center text-muted">{r.affected === null ? "Done." : `${rowsText(r.affected)} changed.`}</p>
                    : !rows.length ? <p className="grid h-full place-items-center text-muted">The query found no rows.</p>
                      : mode === "chart" ? <div className="h-full overflow-y-auto p-3"><ChartView columns={columns} rows={rows} truncated={r.truncated} currency={currency} table={false} /></div>
                        : <Grid columns={columns} rows={shown} sort={sort} onSelect={(x) => { range.current = x; }} onCopy={(x) => copy("text", x)}
                          onSort={(column) => { range.current = null; setSort((s) => (s?.column !== column ? { column, down: false } : s.down ? null : { column, down: true })); }} />}
      </div>
    </>
  );
}
