import { FileSpreadsheet, Upload, X } from "lucide-react";
import { useId, useRef, useState, type DragEvent } from "react";
import { inWords } from "@/ask/scope";
import { api, toError } from "@/lib/api";
import { Button, Checkbox, cx, ErrorNote, IconButton, Input, Spinner } from "@/ui/primitives";
import { answer, differs, groupsOf, idOf, labelOf, question, replaceable, targetsOf, twice, type Group, type Picked, type There } from "./file-tables";

const OK = /\.(csv|tsv|txt|xlsx|xlsm|json|jsonl|ndjson)$/i;

/** Files to load, each table with a preview and a name that can be changed. */
export function FilePicker({ items, onChange, reading, setReading, there = [] }: { /** Until then the list is not complete: nothing goes on without the rest. */ reading: boolean; setReading: (on: boolean) => void; items: Picked[]; onChange: (f: (i: Picked[]) => Picked[]) => void; /** The tables that are in the data source. */ there?: There[] }) {
  const [over, setOver] = useState(false);
  const [errors, setErrors] = useState<{ message: string; hint: string | null }[]>([]);
  const [open, setOpen] = useState<string>();
  const [already, setAlready] = useState<string[]>([]);
  // The list as it is now, also for files that are chosen while others are still being read.
  const now = useRef(items), before = useRef(Promise.resolve());
  now.current = items;

  const add = (paths: string[]) => (before.current = before.current.then(() => read(paths)));
  async function read(paths: string[]) {
    setReading(true);
    setErrors([]);
    setAlready([]);
    for (const path of paths.filter(Boolean)) {
      const name = path.split(/[\\/]/).at(-1)!;
      if (now.current.some((i) => i.path === path)) { setAlready((all) => [...all, name]); continue; }
      if (!OK.test(name)) { setErrors((e) => [...e, { message: `${name} is not a CSV, Excel or JSON file.`, hint: null }]); continue; }
      try {
        const found = await api.previewFile(path, [...there.map((t) => t.name), ...now.current.map((i) => i.table)]);
        now.current = [...now.current, ...found];
        onChange((all) => [...all, ...found]);
      } catch (e) { const { message, hint } = toError(e); setErrors((all) => [...all, { message: message.includes(name) ? message : `${name}: ${message}`, hint }]); }
    }
    setReading(false);
  }
  const drop = (e: DragEvent) => { e.preventDefault(); setOver(false); void add([...e.dataTransfer.files].map((f) => window.desktop.pathOf(f))); };
  const targets = targetsOf(items, there), groups = groupsOf(items, there);
  const set = (i: Picked, to: Partial<Picked>) => onChange((all) => all.map((x) => (idOf(x) === idOf(i) ? { ...x, ...to } : x)));

  return (
    <div className="space-y-3">
      <div onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}
        className={cx("flex flex-col items-center gap-2 rounded-xl border border-dashed px-6 text-center transition-colors", items.length ? "py-4" : "py-10", over ? "border-accent bg-accent-soft" : "border-strong")}>
        <Upload className="size-5 text-accent" />
        <p>Drop CSV, Excel or JSON files here</p>
        <Button small onClick={async () => { const p = await window.desktop.chooseFiles(); if (p.length) void add(p); }}>Choose files</Button>
        <p className="text-xs text-muted">Hold {window.desktop.platform === "darwin" ? "Command" : "Ctrl"} to choose several files.</p>
      </div>
      {reading && <Spinner label="Reading the file" />}
      {!!already.length && <p role="status" className="wrap-anywhere text-muted">{inWords(already)} {already.length === 1 ? "is" : "are"} already in the list.</p>}
      {errors.map((e, i) => <ErrorNote key={i} error={e} />)}
      {!!items.length && (
        <ul className="divide-y overflow-hidden rounded-xl border">
          {items.map((i) => {
            const key = idOf(i), to = targets.get(key)!, old = replaceable(i, there), why = differs(i, items, there);
            return (
              <li key={key} className="p-3">
                <div className="flex items-center gap-3">
                  <FileSpreadsheet className="size-5 shrink-0 text-accent" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-medium" title={i.path}>{i.file}{i.sheet && <span className="font-normal text-muted">, {i.sheet}</span>}</p>
                    <button type="button" onClick={() => setOpen(open === key ? undefined : key)} aria-expanded={open === key} className="text-xs text-accent hover:underline">{open === key ? "Hide preview" : `Preview ${i.columns.length} columns`}</button>
                  </div>
                  {to.joined ? <p className="wrap-anywhere text-xs text-muted">{to.mode === "add" && !targetsMade(targets, to.table) ? "Adds rows to" : "Goes into"} <span className="font-mono text-ink">{to.table}</span></p>
                    : <TableName value={to.table} disabled={!to.mode} problem={to.problem} onChange={(table) => set(i, { table })} />}
                  <IconButton label="Leave out" icon={X} onClick={() => onChange((all) => all.filter((x) => idOf(x) !== key))} />
                </div>
                {!to.joined && to.problem && <p role="alert" className="mt-1.5 text-right text-xs text-bad">{to.problem}</p>}
                {!to.joined && !!there.length && !groups.some((g) => g.key === i.key) && to.mode && <p className="mt-1.5 text-xs text-muted">{i.key ? "Different columns: a new table." : "Its columns have no clear names to compare: a new table."}</p>}
                {!to.joined && old && <div className="mt-2 text-xs"><Checkbox checked={!!i.replace} onChange={(replace) => set(i, { replace })}>Replace the table <span className="font-mono">{old}</span> with this file. The rows it has now go away.</Checkbox></div>}
                {open === key && (
                  <>{why && <p className="mt-3 wrap-anywhere text-xs text-muted">{why}</p>}<div className="selectable mt-3 overflow-x-auto rounded-lg border">
                    <table className="text-xs whitespace-nowrap">
                      <thead><tr className="bg-sunken">{i.columns.map((c) => <th key={c.name} className="border-b px-2.5 py-1.5 text-left font-medium">{c.name} <span className="font-normal text-faint">{c.type}</span></th>)}</tr></thead>
                      <tbody>{i.rows.slice(0, 6).map((r, n) => <tr key={n}>{r.map((v, k) => <td key={k} className="max-w-60 truncate px-2.5 py-1">{v ?? <span className="text-faint">empty</span>}</td>)}</tr>)}</tbody>
                    </table>
                  </div></>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {groups.map((g) => <Together key={g.key} g={g} there={there} problem={g.files.map((i) => targets.get(idOf(i))!).find((t) => t.joined && t.problem)?.problem} onChange={onChange} />)}
    </div>
  );
}
/** Whether the files that are being added make this table themselves. */
const targetsMade = (all: ReturnType<typeof targetsOf>, table: string) => [...all.values()].some((t) => t.table === table && t.mode !== "add");

function TableName({ value, onChange, problem, disabled }: { value: string; onChange: (name: string) => void; problem?: string; disabled?: boolean }) {
  return <label className="flex items-center gap-2 text-xs whitespace-nowrap text-muted">Table name
    <Input value={value} disabled={disabled} aria-invalid={!!problem} maxLength={60} onChange={(e) => onChange(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"))} className={cx("h-7! w-44 font-mono", problem && "border-bad")} /></label>;
}

/** Files with the same columns: whether they go into one table, and which of them. */
function Together({ g, there, problem, onChange }: { g: Group; there: There[]; problem?: string; onChange: (f: (i: Picked[]) => Picked[]) => void }) {
  const name = useId(), several = g.files.length > 1, edit = (to: Partial<Picked>, i?: Picked) => onChange((all) => all.map((x) => (x.key === g.key && (!i || idOf(x) === idOf(i)) ? { ...x, ...to } : x)));
  const options = [...g.tables.map((t) => [`+${t}`, `Add to ${t}`]), ...(several ? [["one", g.tables.length ? "One new table" : "One table"]] : []), ["", several ? "Separate tables" : "A new table"]];
  return (
    <fieldset className="space-y-3 rounded-xl border border-strong p-4">
      <legend className="sr-only">{question(g)}</legend>
      <p aria-hidden className="wrap-anywhere font-medium">{question(g)}</p>
      <div className="flex flex-wrap gap-x-5 gap-y-2">
        {options.map(([v, label]) => <label key={v} className="flex items-center gap-2"><input type="radio" name={name} checked={g.pick === v} onChange={() => onChange((all) => answer(all, g, there, v))} className="accent-(--accent)" />{label}</label>)}
      </div>
      {g.pick === "one" && <div className="flex flex-wrap items-center gap-3"><TableName value={g.files[0].one ?? ""} problem={problem} onChange={(one) => edit({ one })} />{problem && <p role="alert" className="text-xs text-bad">{problem}</p>}</div>}
      {g.pick && (several || !g.files[0].joins || twice(g.files[0], g, there)) && <ul className="space-y-2">
        {g.files.map((i) => {
          const already = twice(i, g, there);
          return <li key={idOf(i)}>
            {several || !i.joins ? <Checkbox checked={!!i.joins} onChange={(joins) => edit({ joins, one: g.files[0].one }, i)}><span className="wrap-anywhere">{labelOf(i)}</span></Checkbox> : null}
            {already && <p role="status" className="wrap-anywhere text-xs text-warn">{labelOf(i)} {already === labelOf(i) ? "is in this list twice" : g.pick === `+${already}` ? `was already added to ${already}` : `is the same file as ${already}`}. {i.joins ? "Its rows will be there twice." : "With it, its rows would be there twice."}</p>}
          </li>;
        })}
      </ul>}
    </fieldset>
  );
}
