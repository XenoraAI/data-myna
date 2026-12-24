import { ArrowDown, ArrowUp } from "lucide-react";
import { useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import type { Cell } from "@/lib/nlsql/types";
import { CopyButton } from "@/ask/sql";
import { cx, Dialog } from "@/ui/primitives";

const ROW = 28;
export interface Range { top: number; left: number; bottom: number; right: number }
export interface Sort { column: number; down: boolean }
/** A row being edited: "changed" cells and "new" or "deleted" rows stand out. */
export interface Editing {
  mark: (r: number, c: number) => "changed" | "new" | "deleted" | "unset" | null;
  can: (r: number, c: number) => boolean;
  onEdit: (r: number, c: number, text: string) => void;
}

const show = (v: Cell) => (v === null ? "NULL" : typeof v === "string" ? v.replace(/\s+/g, " ") : typeof v === "object" ? JSON.stringify(v) : String(v));
const whole = (v: Cell) => {
  if (typeof v === "object" && v !== null) return JSON.stringify(v, null, 2);
  if (typeof v === "string" && /^\s*[[{]/.test(v)) {
    try { return JSON.stringify(JSON.parse(v), null, 2); } catch { /* not JSON after all */ }
  }
  return v === null ? "NULL" : String(v);
};
const clamp = (n: number, max: number) => Math.min(max, Math.max(0, n));

/** Rows as the database sent them. Only the rows on screen are drawn, so thousands stay quick. */
export function Grid({ columns, rows, sort, onSort, onSelect, onCopy, editing }: {
  columns: string[]; rows: Cell[][]; sort?: Sort | null; onSort?: (column: number) => void;
  onSelect?: (range: Range | null) => void; onCopy?: (range: Range) => void; editing?: Editing;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(0);
  const [from, setFrom] = useState<{ r: number; c: number } | null>(null); // where the selection began
  const [cell, setCell] = useState<{ r: number; c: number } | null>(null); // where it ends: the active cell
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<string | null>(null); // the text of the active cell while it is edited
  const number = useMemo(() => columns.map((_, i) => typeof rows.find((r) => r[i] !== null)?.[i] === "number"), [columns, rows]);
  const widths = useMemo(() => columns.map((c, i) => {
    const longest = rows.slice(0, 200).reduce((n, r) => Math.max(n, show(r[i]).length), c.length + 2);
    return Math.min(360, Math.max(72, Math.round(longest * 7.3) + 26));
  // Edits must not make the columns jump.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [columns, editing ? rows.length : rows]);
  const first = Math.max(0, Math.floor(top / ROW) - 12);
  const last = Math.min(rows.length, first + 80);
  const gutter = String(rows.length).length * 8 + 22;
  const value = cell ? rows[cell.r]?.[cell.c] ?? null : null;
  const range = cell && from && { top: Math.min(from.r, cell.r), bottom: Math.max(from.r, cell.r), left: Math.min(from.c, cell.c), right: Math.max(from.c, cell.c) };
  const one = range && range.top === range.bottom && range.left === range.right;

  function select(a: { r: number; c: number }, b = a) {
    setFrom(a);
    setCell(b);
    onSelect?.({ top: Math.min(a.r, b.r), bottom: Math.max(a.r, b.r), left: Math.min(a.c, b.c), right: Math.max(a.c, b.c) });
  }
  function begin(at = cell) {
    if (!at) return;
    if (!editing) setOpen(true);
    else if (editing.can(at.r, at.c)) { const v = rows[at.r][at.c]; setDraft(v === null || editing.mark(at.r, at.c) === "unset" ? "" : String(v)); }
  }
  function finish(keep: boolean) {
    if (keep && cell && draft !== null) editing!.onEdit(cell.r, cell.c, draft);
    setDraft(null);
    box.current?.focus();
  }
  function press(e: MouseEvent, r: number, c: number) {
    if (e.button === 2 && range && r >= range.top && r <= range.bottom && c >= range.left && c <= range.right) return; // the menu is for the selection
    select(e.shiftKey && from ? from : { r, c }, { r, c });
  }

  function keys(e: KeyboardEvent) {
    const mod = e.metaKey || e.ctrlKey;
    if (draft !== null || !rows.length) return;
    if (mod && e.key === "a") { e.preventDefault(); select({ r: 0, c: 0 }, { r: rows.length - 1, c: columns.length - 1 }); return; }
    if (!cell || !range) return;
    if (mod && e.key === "c" && !getSelection()?.toString()) {
      if (one || !onCopy) void navigator.clipboard.writeText(value === null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value));
      else onCopy(range);
      return;
    }
    if (e.key === "Enter" || (e.key === "F2" && editing)) { e.preventDefault(); begin(); return; }
    const d = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[e.key];
    if (!d) return;
    e.preventDefault();
    const r = clamp(cell.r + d[0], rows.length - 1), c = clamp(cell.c + d[1], columns.length - 1);
    select(e.shiftKey ? from! : { r, c }, { r, c });
    const el = box.current!;
    if (r * ROW < el.scrollTop) el.scrollTop = r * ROW;
    if ((r + 2) * ROW > el.scrollTop + el.clientHeight - 12) el.scrollTop = (r + 2) * ROW - el.clientHeight + 12;
    const x = widths.slice(0, c).reduce((a, b) => a + b, 0);
    if (x < el.scrollLeft) el.scrollLeft = x;
    if (x + widths[c] + gutter > el.scrollLeft + el.clientWidth) el.scrollLeft = x + widths[c] + gutter - el.clientWidth + 12;
  }

  const td = "h-7 truncate border-r border-b px-2.5 font-mono text-xs";
  return (
    <>
      <div ref={box} tabIndex={0} role="group" aria-label="Rows" onKeyDown={keys} onScroll={(e) => setTop(e.currentTarget.scrollTop)} className="h-full overflow-auto outline-none">
        <table className="table-fixed border-separate border-spacing-0" style={{ width: widths.reduce((a, b) => a + b, gutter) }} aria-rowcount={rows.length + 1}>
          <colgroup><col style={{ width: gutter }} />{widths.map((w, i) => <col key={i} style={{ width: w }} />)}</colgroup>
          <thead><tr>
            <th className="sticky top-0 left-0 z-20 border-r border-b bg-sunken" aria-label="Row number" />
            {columns.map((c, i) => {
              const on = sort?.column === i;
              const text = <><span className="truncate">{c}</span>{on && (sort.down ? <ArrowDown className="size-3 shrink-0" /> : <ArrowUp className="size-3 shrink-0" />)}</>;
              const look = cx("flex h-7 w-full items-center gap-1 px-2.5", number[i] && "justify-end");
              return (
                <th key={i} scope="col" title={onSort ? `${c}: click to sort` : c} aria-label={c} aria-sort={on ? (sort.down ? "descending" : "ascending") : undefined}
                  className="sticky top-0 z-10 h-7 border-r border-b bg-sunken p-0 text-xs font-medium">
                  {onSort ? <button type="button" className={cx(look, "hover:bg-hover")} onClick={() => onSort(i)}>{text}</button> : <span className={look}>{text}</span>}
                </th>
              );
            })}
          </tr></thead>
          <tbody>
            {first > 0 && <tr aria-hidden><td style={{ height: first * ROW }} /></tr>}
            {rows.slice(first, last).map((row, k) => {
              const r = first + k;
              return (
                <tr key={r} aria-rowindex={r + 2} className="hover:bg-hover">
                  <td onMouseDown={(e) => { if (columns.length) select(e.shiftKey && from ? { r: from.r, c: 0 } : { r, c: 0 }, { r, c: columns.length - 1 }); }}
                    className="sticky left-0 h-7 border-r border-b bg-bg px-2 text-right text-xs text-faint tabular-nums">{r + 1}</td>
                  {row.map((v, c) => {
                    const active = cell?.r === r && cell.c === c, mark = editing?.mark(r, c);
                    if (active && draft !== null) {
                      return <td key={c} className="h-7 border-r border-b p-0"><input autoFocus aria-label={`Edit ${columns[c]}`} value={draft} onChange={(e) => setDraft(e.target.value)} onBlur={() => finish(true)}
                        onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); }}
                        className="h-7 w-full bg-panel px-2.5 font-mono text-xs outline-2 -outline-offset-2 outline-accent select-text" /></td>;
                    }
                    return (
                      <td key={c} onMouseDown={(e) => press(e, r, c)} onMouseEnter={(e) => { if (e.buttons === 1 && from) select(from, { r, c }); }} onDoubleClick={() => begin({ r, c })} data-mark={mark ?? undefined}
                        className={cx(td, number[c] && "text-right tabular-nums", (v === null || mark === "unset") && "text-faint",
                          mark === "changed" && "bg-warn-soft", (mark === "new" || mark === "unset") && "bg-accent-soft", mark === "deleted" && "bg-bad-soft line-through",
                          range && r >= range.top && r <= range.bottom && c >= range.left && c <= range.right && "bg-accent-soft",
                          active && "outline-2 -outline-offset-2 outline-accent")}>{mark === "unset" ? "default" : show(v)}</td>
                    );
                  })}
                </tr>
              );
            })}
            {last < rows.length && <tr aria-hidden><td style={{ height: (rows.length - last) * ROW }} /></tr>}
          </tbody>
        </table>
      </div>
      <Dialog wide open={open && !!cell} onClose={() => setOpen(false)} title={cell ? columns[cell.c] : ""} footer={<CopyButton text={whole(value)} label="Copy the value" />}>
        <pre className="selectable font-mono text-xs leading-5 wrap-anywhere whitespace-pre-wrap">{whole(value)}</pre>
      </Dialog>
    </>
  );
}
