import { FileSpreadsheet, Upload, X } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";
import { inWords } from "@/ask/scope";
import { api, toError, type FilePreview } from "@/lib/api";
import { Button, cx, ErrorNote, IconButton, Input, Spinner } from "@/ui/primitives";

const OK = /\.(csv|tsv|txt|xlsx|xlsm|json|jsonl|ndjson)$/i;

/** Files to load, each table with a preview and a name that can be changed. */
export function FilePicker({ items, onChange, taken }: { items: FilePreview[]; onChange: (f: (i: FilePreview[]) => FilePreview[]) => void; taken: string[] }) {
  const [reading, setReading] = useState(false);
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
        const found = await api.previewFile(path, [...taken, ...now.current.map((i) => i.table)]);
        now.current = [...now.current, ...found];
        onChange((all) => [...all, ...found]);
      } catch (e) { const { message, hint } = toError(e); setErrors((all) => [...all, { message: message.includes(name) ? message : `${name}: ${message}`, hint }]); }
    }
    setReading(false);
  }
  const drop = (e: DragEvent) => { e.preventDefault(); setOver(false); void add([...e.dataTransfer.files].map((f) => window.desktop.pathOf(f))); };
  const same = (i: FilePreview) => items.filter((x) => x.table === i.table).length > 1;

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
            const key = `${i.path} ${i.sheet ?? ""}`;
            return (
              <li key={key} className="p-3">
                <div className="flex items-center gap-3">
                  <FileSpreadsheet className="size-5 shrink-0 text-accent" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-medium" title={i.path}>{i.file}{i.sheet && <span className="font-normal text-muted">, {i.sheet}</span>}</p>
                    <button type="button" onClick={() => setOpen(open === key ? undefined : key)} aria-expanded={open === key} className="text-xs text-accent hover:underline">{open === key ? "Hide preview" : `Preview ${i.columns.length} columns`}</button>
                  </div>
                  <label className="flex items-center gap-2 text-xs text-muted">Table
                    <Input value={i.table} aria-invalid={same(i)} maxLength={60} onChange={(e) => { const table = e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"); onChange((all) => all.map((x) => (x.path === i.path && x.sheet === i.sheet ? { ...x, table } : x))); }} className={cx("h-7! w-44 font-mono", same(i) && "border-bad")} /></label>
                  <IconButton label="Leave out" icon={X} onClick={() => onChange((all) => all.filter((x) => x.path !== i.path || x.sheet !== i.sheet))} />
                </div>
                {open === key && (
                  <div className="selectable mt-3 overflow-x-auto rounded-lg border">
                    <table className="text-xs whitespace-nowrap">
                      <thead><tr className="bg-sunken">{i.columns.map((c) => <th key={c.name} className="border-b px-2.5 py-1.5 text-left font-medium">{c.name} <span className="font-normal text-faint">{c.type}</span></th>)}</tr></thead>
                      <tbody>{i.rows.slice(0, 6).map((r, n) => <tr key={n}>{r.map((v, k) => <td key={k} className="max-w-60 truncate px-2.5 py-1">{v ?? <span className="text-faint">empty</span>}</td>)}</tr>)}</tbody>
                    </table>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
export const filesReady = (items: FilePreview[]) => items.length > 0 && items.every((i) => i.table) && new Set(items.map((i) => i.table)).size === items.length;
export const toItems = (items: FilePreview[]) => items.map(({ columns: _c, rows: _r, ...i }) => i);
