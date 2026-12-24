import { memo, useMemo, useState } from "react";
import { columnKinds, dotClass, formatCell, type Kind } from "@/lib/nlsql/format";
import { totalsOf } from "@/lib/nlsql/chart";
import type { Cell } from "@/lib/nlsql/types";

const Status = ({ value, label }: { value: Cell; label?: string }) => (
  <span className="inline-flex items-center gap-1.5"><span aria-hidden className={`size-1.5 rounded-full ${dotClass(value)}`} />{label ?? String(value)}</span>
);

const RIGHT: Kind[] = ["money", "percent", "number", "id"];
const label = (c: string) => c.replace(/_/g, " ").replace(/^\w/, (m) => m.toUpperCase());

/** Memoized: up to 5,000 rows, which must not render again on every key typed in the question box.
 *  partial: the result was cut off, so its rows have no true total. */
export const DataTable = memo(function DataTable({ columns, rows, currency, partial }: { columns: string[]; rows: Cell[][]; currency?: string; partial?: boolean }) {
  const kinds = useMemo(() => columnKinds(columns, rows), [columns, rows]);
  const whole = useMemo(() => columns.map((_, i) => rows.every((r) => r[i] === null || Number.isInteger(r[i]))), [columns, rows]);
  const totals = useMemo(() => (partial ? undefined : totalsOf(columns, rows)), [columns, rows, partial]);
  const [sort, setSort] = useState<{ col: number; dir: 1 | -1 } | null>(null);

  // Low stock: rows carrying both qty_on_hand and reorder_level.
  const qtyIdx = columns.indexOf("qty_on_hand");
  const reorderIdx = columns.indexOf("reorder_level");

  const sorted = useMemo(() => {
    if (!sort) return rows;
    const { col, dir } = sort;
    return [...rows].sort((a, b) => {
      const x = a[col], y = b[col];
      if (x === y) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * dir;
    });
  }, [rows, sort]);

  const toggle = (col: number) =>
    setSort((s) => (s?.col === col ? (s.dir === 1 ? { col, dir: -1 } : null) : { col, dir: 1 }));

  return (
    <div className="max-h-[420px] overflow-auto selectable rounded-xl border bg-panel">
      <table className="w-full border-collapse text-sm">
        <thead className="sticky top-0 z-10 bg-panel shadow-[inset_0_-1px_0_var(--line)]">
          <tr>
            {columns.map((c, i) => {
              const active = sort?.col === i;
              return (
                <th
                  key={c + i}
                  scope="col"
                  aria-sort={active ? (sort!.dir === 1 ? "ascending" : "descending") : undefined}
                  className={`whitespace-nowrap px-3.5 py-2.5 font-medium text-muted ${RIGHT.includes(kinds[i]) ? "text-right" : "text-left"}`}
                >
                  <button
                    onClick={() => toggle(i)}
                    className={`inline-flex items-center gap-1 hover:text-ink ${active ? "text-ink" : ""}`}
                  >
                    {label(c)}
                    <svg viewBox="0 0 8 10" className={`h-2.5 w-2 ${active ? "opacity-100" : "opacity-0"}`} aria-hidden>
                      <path d={sort?.dir === -1 ? "M4 10 0 4h8z" : "M4 0 8 6H0z"} fill="currentColor" />
                    </svg>
                  </button>
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.map((row, ri) => {
            const lowStock = qtyIdx >= 0 && reorderIdx >= 0 && Number(row[qtyIdx]) <= Number(row[reorderIdx]);
            return (
              <tr key={ri} className="border-t  first:border-t-0 hover:bg-hover">
                {row.map((v, ci) => {
                  const k = kinds[ci];
                  const warn = lowStock && ci === qtyIdx;
                  let content: React.ReactNode = formatCell(v, k, currency, whole[ci]);
                  if (k === "badge" && v !== null) content = <Status value={v} />;
                  else if (k === "active") content = <Status value={v ? "active" : "discontinued"} label={v ? "Active" : "Discontinued"} />;
                  else if (warn)
                    content = (
                      <span className="inline-flex items-center gap-1 font-semibold text-bad" title="At or below reorder level">
                        {content}
                        <span className="rounded bg-bad-soft px-1 text-xs font-medium">Low</span>
                      </span>
                    );
                  return (
                    <td
                      key={ci}
                      className={`whitespace-nowrap px-3.5 py-2 ${RIGHT.includes(k) ? "text-right tabular-nums" : "text-left"} ${k === "id" ? "text-faint" : ""}`}
                    >
                      {content}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
        {totals && (
          <tfoot className="sticky bottom-0 bg-panel shadow-[inset_0_1px_0_var(--line)]">
            <tr className="font-semibold">
              {totals.map((v, i) => (
                <td key={i} className={`whitespace-nowrap px-3.5 py-2.5 ${RIGHT.includes(kinds[i]) ? "text-right tabular-nums" : "text-left"}`}>
                  {i === 0 ? "Total" : v === null ? "" : formatCell(v, kinds[i], currency, whole[i])}
                </td>
              ))}
            </tr>
          </tfoot>
        )}
      </table>
    </div>
  );
});
