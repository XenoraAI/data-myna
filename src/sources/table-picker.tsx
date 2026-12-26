import { useMemo, useState } from "react";
import type { Connector, TableInfo } from "@/lib/api";
import { Checkbox, Input } from "@/ui/primitives";

/** MongoDB has collections. A loaded file is a table. */
export const nounOf = (kind: Connector) => (kind === "mongodb" ? "collection" : "table");
/** What the choice is for. The engine holds the AI to it: its guard refuses a query on any other table. */
export const purpose = (noun: string) => ({
  title: `Select ${noun}s to ask questions about`,
  text: `The AI uses only the selected ${noun}s to answer your questions. The SQL Editor can still use every ${noun}.`,
});

export function TablePicker({ noun, tables, chosen, added = [], onChange }: { noun: string; tables: TableInfo[]; chosen: Set<string>; /** New since the list was last read. */ added?: string[]; onChange: (c: Set<string>) => void }) {
  const [q, setQ] = useState("");
  const shown = useMemo(() => tables.filter((t) => t.id.toLowerCase().includes(q.trim().toLowerCase())), [tables, q]);
  const schemas = new Set(tables.map((t) => t.schema)).size > 1;
  const picked = shown.filter((t) => chosen.has(t.id)).length;
  const set = (ids: string[], on: boolean) => { const n = new Set(chosen); ids.forEach((i) => (on ? n.add(i) : n.delete(i))); onChange(n); };
  return (
    <div className="overflow-hidden rounded-xl border">
      <div className="flex items-center gap-3 border-b bg-sunken px-3 py-2">
        <Checkbox label={`All ${noun}s`} checked={!!shown.length && picked === shown.length} some={picked > 0} onChange={(on) => set(shown.map((t) => t.id), on)} />
        <Input type="search" aria-label={`Find a ${noun}`} placeholder={`Find a ${noun}`} value={q} onChange={(e) => setQ(e.target.value)} className="h-7! max-w-64" />
        <span className="ml-auto text-xs text-muted tabular-nums">{chosen.size} of {tables.length} selected</span>
      </div>
      <ul className="max-h-[42vh] overflow-y-auto py-1">
        {shown.map((t) => (
          <li key={t.id} className="px-3 py-1.5 hover:bg-hover">
            <Checkbox checked={chosen.has(t.id)} onChange={(on) => set([t.id], on)}>
              <span className="font-medium">{schemas && <span className="font-normal text-muted">{t.schema}.</span>}{t.name}</span>
              <span className="ml-2 text-xs text-faint">{t.columns.length} columns{t.rowCount !== null && t.rowCount >= 0 && `, about ${t.rowCount.toLocaleString()} rows`}{t.kind === "view" && ", view"}</span>
              {added.includes(t.id) && <span className="ml-2 text-xs font-medium text-accent">New, not described yet</span>}
              {t.comment && <span className="block truncate text-xs text-muted">{t.comment}</span>}
            </Checkbox>
          </li>
        ))}
        {!shown.length && <li className="px-3 py-2 text-muted">{tables.length ? `No ${noun} matches.` : `This login sees no ${noun}s.`}</li>}
      </ul>
    </div>
  );
}
