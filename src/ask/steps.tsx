import { ChevronRight } from "lucide-react";
import { useState } from "react";
import type { Step } from "@/lib/nlsql/types";
import { cx, Spinner } from "@/ui/primitives";
import { SqlDetails } from "./sql";

const LABEL: Record<Step["tool"], string> = { find_values: "Looked up", run_sql: "Ran a query", forecast: "Made a forecast" };

/** What an investigation did, in order. Every query can be opened and checked. */
export function Steps({ steps, live = false, answerSql }: { steps: Step[]; live?: boolean; answerSql?: string }) {
  const [open, setOpen] = useState(live);
  const answer = steps.findLastIndex((s) => !!answerSql && !s.error && s.sql === answerSql);
  return (
    <div className="rounded-xl border">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full items-center gap-2 rounded-xl px-3.5 py-2.5 text-left text-muted hover:text-ink">
        <ChevronRight className={cx("size-4 transition-transform", open && "rotate-90")} />
        {live ? "Looking into it" : `Looked into it in ${steps.length} ${steps.length === 1 ? "step" : "steps"}`}
      </button>
      {open && (
        <ol className="space-y-3 px-4 pb-3.5">
          {steps.map((s, i) => (
            <li key={i} className="flex gap-3">
              <span className={cx("mt-1.5 size-2 shrink-0 rounded-full", s.error ? "bg-bad" : "bg-accent")} />
              <div className="selectable min-w-0 flex-1 space-y-1">
                <p><span className="font-medium">{LABEL[s.tool] ?? s.tool}</span>{" "}
                  <span className="text-muted">{s.tool === "find_values" ? `"${String(s.input.text ?? "")}"` : s.tool === "run_sql" ? s.summary : ""}</span></p>
                {s.error ? <p className="text-xs wrap-anywhere text-bad">{s.error}</p>
                  : <p className="text-xs wrap-anywhere text-muted">{s.tool === "run_sql" ? `${s.row_count} ${s.row_count === 1 ? "row" : "rows"}${i === answer ? ", used for the answer" : ""}` : s.summary}</p>}
                {s.sql && <SqlDetails sql={s.sql} />}
              </div>
            </li>
          ))}
          {live && <li><Spinner label="Working out the next step" /></li>}
        </ol>
      )}
    </div>
  );
}
