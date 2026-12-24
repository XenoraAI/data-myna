import { Clock, FileCode2, MoreHorizontal, RefreshCw, Trash2 } from "lucide-react";
import { useDeferredValue, useEffect, useState } from "react";
import { api, type Datasource, type HistoryEntry, type SavedQuery } from "@/lib/api";
import { toastError } from "@/lib/state";
import { Confirm, IconButton, Input, Menu, Segmented } from "@/ui/primitives";
import { databases, type Place } from "./catalog";
import { showSystem, Tree, type TreeActions } from "./tree";

const ago = (iso: string) => {
  const m = Math.round((Date.now() - Date.parse(iso)) / 60_000);
  return m < 1 ? "now" : m < 60 ? `${m} min` : m < 1440 ? `${Math.round(m / 60)} h` : new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
};

const PAST: Record<string, string> = { failed: "failed", changed: "changed data", undone: "change undone", unknown: "change, not known if saved" };

export function Panel({ source, place, onRefresh, onOpen, version, catalog, ...tree }: TreeActions & {
  source: Datasource; place: Place; onRefresh: () => void; onOpen: (q: { sql: string } & Place, saved?: SavedQuery) => void; /** Goes up after a run or a save. */ version: number;
  /** Goes up when the tables may have changed. */ catalog: number;
}) {
  const [tab, setTab] = useState<"tables" | "saved" | "history">("tables");
  const [filter, setFilter] = useState("");
  const needle = useDeferredValue(filter.trim().toLowerCase());
  const system = showSystem.use(), names = databases.use()[source.id]?.data;
  const [saved, setSaved] = useState<SavedQuery[]>();
  const [past, setPast] = useState<HistoryEntry[]>();
  const [removing, setRemoving] = useState<SavedQuery>();

  useEffect(() => {
    let live = true;
    if (tab === "saved") api.saved(source.id).then((r) => live && setSaved(r), toastError);
    if (tab === "history") api.history(source.id).then((r) => live && setPast(r), toastError);
    return () => { live = false; };
  }, [tab, source.id, version]);

  const match = (s: string) => !needle || s.toLowerCase().includes(needle);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="space-y-2 px-3 pt-2.5 pb-2">
        <Segmented label="Panel" value={tab} onChange={setTab} options={[{ value: "tables", label: "Tables" }, { value: "saved", label: "Saved" }, { value: "history", label: "History" }]} />
        <div className="flex gap-1">
          <Input aria-label="Filter" type="search" placeholder={tab === "tables" ? "Find a table or column" : "Filter"} value={filter} onChange={(e) => setFilter(e.target.value)} className="h-7!" />
          {tab === "tables" && <IconButton label="Read the tables again" icon={RefreshCw} onClick={onRefresh} />}
          {tab === "tables" && !!names?.length && <Menu align="end" trigger={<button type="button" aria-label="Tree options" className="grid size-7 shrink-0 place-items-center rounded-md text-muted hover:bg-hover hover:text-ink"><MoreHorizontal className="size-4" /></button>}
            groups={[{ items: [{ label: "Show system schemas", checked: system, onSelect: () => showSystem.set(!system) }] }]} />}
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        {tab === "tables" && <Tree key={source.id} source={source} place={place} needle={needle} version={catalog} {...tree} />}
        {tab === "saved" && (!saved?.length ? <p className="px-2 py-1 text-xs text-faint">Save a query to find it here.</p>
          : <ul>{saved.filter((q) => match(q.name + q.sql)).map((q) => (
            <li key={q.id} className="group flex items-center rounded-md hover:bg-hover">
              <button type="button" onClick={() => onOpen(q, q)} title={q.sql} className="flex h-7 min-w-0 flex-1 items-center gap-2 px-2 text-left"><FileCode2 className="size-3.5 shrink-0 text-muted" /><span className="truncate">{q.name}</span></button>
              <button type="button" aria-label={`Delete ${q.name}`} onClick={() => setRemoving(q)} className="mr-1 grid size-6 place-items-center text-muted opacity-0 group-hover:opacity-100 hover:text-bad focus-visible:opacity-100"><Trash2 className="size-3.5" /></button>
            </li>
          ))}</ul>)}
        {tab === "history" && (!past?.length ? <p className="px-2 py-1 text-xs text-faint">Queries you run are listed here.</p>
          : <ul className="space-y-0.5">{past.filter((h) => match(`${h.question ?? ""}${h.sql}`)).map((h) => (
            <li key={h.id}><button type="button" onClick={() => onOpen(h)} title={h.sql} className="w-full rounded-md px-2 py-1.5 text-left hover:bg-hover">
              <span className="block truncate font-mono text-xs">{h.sql.replace(/\s+/g, " ")}</span>
              <span className="mt-0.5 flex items-center gap-1 text-xs text-faint"><Clock className="size-3 shrink-0" />{ago(h.createdAt)}{(h.database || h.schema) && <span className="truncate">, {[h.database, h.schema].filter(Boolean).join(".")}</span>}
                {PAST[h.status] ? <span className={h.status === "failed" ? "text-bad" : "font-medium text-warn"}>, {PAST[h.status]}</span> : null}{h.rowCount !== null && h.status !== "failed" && `, ${h.rowCount} ${h.rowCount === 1 ? "row" : "rows"}`}{h.question && ", from a question"}</span>
            </button></li>
          ))}</ul>)}
      </div>
      {removing && <Confirm title={`Delete "${removing.name}"?`} text="The saved query is removed. This can't be undone." action="Delete query" onClose={() => setRemoving(undefined)}
        onConfirm={async () => { await api.deleteQuery(source.id, removing.id); setSaved((s) => s?.filter((q) => q.id !== removing.id)); }} />}
    </div>
  );
}
