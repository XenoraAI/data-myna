import { Plus, RotateCcw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, toError, uid, type ApiError, type EditableRows, type RowEdit, type RunAnswer, type Agreed } from "@/lib/api";
import { createStore } from "@/lib/store";
import { toast } from "@/lib/state";
import { Button, Confirm, ErrorNote, Spinner } from "@/ui/primitives";
import { Grid, type Range } from "./grid";

type Values = Record<string, string | null>;
interface Pending { data: EditableRows; changed: Record<number, Values>; added: Values[]; deleted: number[] }
/** Edits that are not saved yet, by query tab, so that switching tabs keeps them. */
const pending = createStore<Record<string, Pending>>({});
export const forgetEdits = (tab: string) => pending.set(({ [tab]: _gone, ...rest }) => rest);
const count = (p: Pending) => Object.keys(p.changed).length + p.added.length + p.deleted.length;
export const hasEdits = (tab: string) => !!pending.get()[tab] && count(pending.get()[tab]) > 0;

const isText = (type: string) => /char|text|clob|enum|set\(|name|citext/i.test(type);

/** The rows of one table as cells to change. Nothing reaches the database before "Review changes". */
export function RowEditor({ tab, source, table, maxRows, send, onDone, onSaved }: {
  tab: string; source: string; table: { database?: string; schema: string; name: string }; maxRows: number;
  send: (request: (agreed?: Agreed) => Promise<RunAnswer>) => Promise<RunAnswer | null>; onDone: () => void; onSaved: (structureChanged: boolean) => void;
}) {
  const p = pending.use()[tab];
  const [error, setError] = useState<ApiError>();
  const [busy, setBusy] = useState<string>(); // the id of the run
  const [leaving, setLeaving] = useState(false);
  const [range, setRange] = useState<Range | null>(null);
  const alive = useRef(true);
  const { database, schema, name } = table;
  const set = (change: Partial<Pending>) => pending.set((all) => ({ ...all, [tab]: { ...all[tab], ...change } }));
  const load = useCallback(async () => {
    setError(undefined);
    try {
      const data = await api.tableRows(source, { database, schema, name, maxRows, runId: uid() });
      if (alive.current) pending.set((all) => ({ ...all, [tab]: { data, changed: {}, added: [], deleted: [] } }));
    } catch (e) { setError(toError(e)); }
  }, [source, database, schema, name, maxRows, tab]);
  useEffect(() => {
    alive.current = true;
    if (!pending.get()[tab]) void load();
    return () => { alive.current = false; };
  }, [tab, load]);

  if (!p) return <div className="p-3">{error ? <ErrorNote error={error}><Button small onClick={onDone}>Back</Button></ErrorNote> : <Spinner label="Reading the rows" />}</div>;
  const { data, changed, added, deleted } = p;
  const { columns } = data;
  const old = data.rows.length;
  const n = count(p);
  const rows = [...data.rows.map((r, i) => (changed[i] ? r.map((v, c) => (columns[c].name in changed[i] ? changed[i][columns[c].name] : v)) : r)),
    ...added.map((a) => columns.map((c) => a[c.name] ?? null))];

  function edit(r: number, c: number, value: string | null) {
    const col = columns[c];
    if (!col.editable || (r < old && deleted.includes(r))) return;
    if (r >= old) { set({ added: added.map((a, i) => (i === r - old ? { ...a, [col.name]: value } : a)) }); return; }
    const { [col.name]: _was, ...rest } = changed[r] ?? {};
    const next = value === data.rows[r][c] ? rest : { ...rest, [col.name]: value };
    const { [r]: _row, ...others } = changed;
    set({ changed: Object.keys(next).length ? { ...others, [r]: next } : others });
  }
  /** Text typed into a cell. Leaving a cell as it was is no edit, and an empty number or date means NULL. */
  function typed(r: number, c: number, text: string) {
    const isNew = r >= old, before = rows[r][c];
    if (text === (before ?? "") && !(isNew && before !== null)) return;
    edit(r, c, text === "" && !isText(columns[c].type) ? null : text);
  }
  function setNull() {
    if (!range) return;
    let next = p!;
    for (let r = range.top; r <= range.bottom; r++) for (let c = range.left; c <= range.right; c++) {
      const col = columns[c];
      if (!col.editable || !col.nullable || deleted.includes(r)) continue;
      if (r >= old) next = { ...next, added: next.added.map((a, i) => (i === r - old ? { ...a, [col.name]: null } : a)) };
      else if (data.rows[r][c] !== null) next = { ...next, changed: { ...next.changed, [r]: { ...next.changed[r], [col.name]: null } } };
    }
    set(next);
  }
  function remove() {
    if (!range) return;
    const inside = (r: number) => r >= range.top && r <= range.bottom;
    const picked = data.rows.map((_, i) => i).filter(inside);
    const all = picked.length > 0 && picked.every((r) => deleted.includes(r));
    set({
      deleted: all ? deleted.filter((r) => !inside(r)) : [...new Set([...deleted, ...picked])],
      added: added.filter((_, i) => !inside(old + i)), changed: Object.fromEntries(Object.entries(changed).filter(([r]) => all || !inside(Number(r)))),
    });
  }

  async function review() {
    const keyOf = (r: number) => Object.fromEntries(columns.flatMap((c, i) => (c.key ? [[c.name, data.rows[r][i]]] : [])));
    const edits: RowEdit[] = [
      ...deleted.map((r) => ({ type: "delete" as const, key: keyOf(r) })),
      ...Object.entries(changed).map(([r, values]) => ({ type: "update" as const, key: keyOf(Number(r)), set: values,
        was: Object.fromEntries(Object.keys(values).map((k) => [k, data.rows[Number(r)][columns.findIndex((c) => c.name === k)]])) })),
      ...added.map((values) => ({ type: "insert" as const, set: values }))];
    const runId = uid();
    setBusy(runId);
    setError(undefined);
    try {
      const out = await send((agreed) => api.editRows(source, { database, schema, name, edits, runId, ...agreed }));
      const bad = out?.results.find((r) => r.error);
      if (bad) setError(toError(Object.assign(new Error(), bad.error)));
      else if (out) { toast(edits.length === 1 ? "1 change saved" : `${edits.length} changes saved`); await load(); }
      if (out) onSaved(out.structureChanged);
    } catch (e) { setError(toError(e)); }
    setBusy(undefined);
  }

  const readOnly = !!data.reason;
  const shown = columns.filter((c) => !c.hidden); // hidden ones are last
  return (
    <>
      <div className="flex h-9 shrink-0 items-center gap-2 border-b px-3 text-xs text-muted">
        <span className="min-w-0 truncate"><span className="font-medium text-ink">{name}</span>{data.truncated ? `, first ${old.toLocaleString()} rows` : `, ${old.toLocaleString()} ${old === 1 ? "row" : "rows"}`}</span>
        {!readOnly && <>
          <Button small variant="ghost" icon={Plus} disabled={!!busy} onClick={() => set({ added: [...added, {}] })}>Add row</Button>
          <Button small variant="ghost" icon={Trash2} disabled={!!busy || !range} onClick={remove}>Delete rows</Button>
          <Button small variant="ghost" disabled={!!busy || !range} onClick={setNull}>Set NULL</Button>
        </>}
        <span className="flex-1" />
        {n > 0 && <Button small variant="ghost" icon={RotateCcw} disabled={!!busy} onClick={() => set({ changed: {}, added: [], deleted: [] })}>Undo all</Button>}
        {!readOnly && <Button small variant="primary" busy={!!busy} disabled={!n} onClick={review}>{n ? `Review ${n} ${n === 1 ? "change" : "changes"}` : "Review changes"}</Button>}
        {busy ? <Button small onClick={() => api.cancel(busy).catch(() => {})}>Stop</Button> : <Button small onClick={() => (n ? setLeaving(true) : onDone())}>Done</Button>}
      </div>
      {readOnly && <p className="shrink-0 border-b bg-warn-soft px-3 py-2 text-xs">{data.reason}</p>}
      {error && <div className="shrink-0 p-3"><ErrorNote error={error}>{error.code === "ROW_CHANGED" && <Button small onClick={load}>Load the rows again</Button>}</ErrorNote></div>}
      <div className="min-h-0 flex-1">
        <Grid columns={shown.map((c) => c.name)} rows={rows.map((r) => r.slice(0, shown.length))} onSelect={setRange} editing={{
          can: (r, c) => !readOnly && !busy && columns[c].editable && !deleted.includes(r),
          onEdit: typed,
          mark: (r, c) => (r >= old ? (columns[c].name in added[r - old] ? "new" : "unset") : deleted.includes(r) ? "deleted" : changed[r] && columns[c].name in changed[r] ? "changed" : null),
        }} />
      </div>
      {leaving && <Confirm title={`Discard ${n} ${n === 1 ? "change" : "changes"}?`} text="They have not been saved to the database." action="Discard" onClose={() => setLeaving(false)} onConfirm={onDone} />}
    </>
  );
}
