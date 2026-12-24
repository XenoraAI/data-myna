import { useMemo, useState } from "react";
import type { TableInfo } from "@/lib/api";
import { Checkbox, Input } from "@/ui/primitives";

export function TablePicker({ tables, chosen, onChange }: { tables: TableInfo[]; chosen: Set<string>; onChange: (c: Set<string>) => void }) {
  const [q, setQ] = useState("");
  const shown = useMemo(() => tables.filter((t) => t.id.toLowerCase().includes(q.trim().toLowerCase())), [tables, q]);
  const schemas = new Set(tables.map((t) => t.schema)).size > 1;
  const picked = shown.filter((t) => chosen.has(t.id)).length;
  const set = (ids: string[], on: boolean) => { const n = new Set(chosen); ids.forEach((i) => (on ? n.add(i) : n.delete(i))); onChange(n); };
  return (
    <div className="overflow-hidden rounded-xl border">
      <div className="flex items-center gap-3 border-b bg-sunken px-3 py-2">
        <Checkbox label="All tables" checked={!!shown.length && picked === shown.length} some={picked > 0} onChange={(on) => set(shown.map((t) => t.id), on)} />
        <Input type="search" aria-label="Find a table" placeholder="Find a table" value={q} onChange={(e) => setQ(e.target.value)} className="h-7! max-w-64" />
        <span className="ml-auto text-xs text-muted tabular-nums">{chosen.size} of {tables.length} chosen</span>
      </div>
      <ul className="max-h-[42vh] overflow-y-auto py-1">
        {shown.map((t) => (
          <li key={t.id} className="px-3 py-1.5 hover:bg-hover">
            <Checkbox checked={chosen.has(t.id)} onChange={(on) => set([t.id], on)}>
              <span className="font-medium">{schemas && <span className="font-normal text-muted">{t.schema}.</span>}{t.name}</span>
              <span className="ml-2 text-xs text-faint">{t.columns.length} columns{t.rowCount !== null && t.rowCount >= 0 && `, about ${t.rowCount.toLocaleString()} rows`}{t.kind === "view" && ", view"}</span>
              {t.comment && <span className="block truncate text-xs text-muted">{t.comment}</span>}
            </Checkbox>
          </li>
        ))}
        {!shown.length && <li className="px-3 py-2 text-muted">{tables.length ? "No table matches." : "This login sees no tables."}</li>}
      </ul>
    </div>
  );
}
