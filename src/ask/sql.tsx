import { Check, ChevronRight, Copy } from "lucide-react";
import { useState, type ReactNode } from "react";
import { toastError } from "@/lib/state";
import { cx, IconButton } from "@/ui/primitives";

export function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return <IconButton label={copied ? "Copied" : label} icon={copied ? Check : Copy} onClick={() => navigator.clipboard.writeText(text).then(() => {
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }, toastError)} />;
}

const TOKEN = /('(?:[^']|'')*')|\b(\d+(?:\.\d+)?)\b|\b(SELECT|FROM|WHERE|GROUP BY|ORDER BY|HAVING|LIMIT|LEFT|RIGHT|INNER|OUTER|FULL|CROSS|JOIN|ON|AS|AND|OR|NOT|IN|IS|NULL|WITH|UNION|ALL|DISTINCT|CASE|WHEN|THEN|ELSE|END|DESC|ASC|BETWEEN|LIKE|OVER|PARTITION BY|TOP|OFFSET|FETCH)\b/gi;
// New lines before the main clauses, but not inside a function or a string: the engine returns one long line.
const CLAUSE = /('(?:[^']|'')*'|\((?:[^()']|'(?:[^']|'')*'|\((?:[^()]|\([^()]*\))*\))*\))|\s+(?=(?:FROM|WHERE|GROUP BY|ORDER BY|HAVING|LIMIT|(?:LEFT |RIGHT |INNER |FULL |CROSS )?(?:OUTER )?JOIN|UNION)\s)(?<!(?:LEFT|RIGHT|INNER|FULL|CROSS|OUTER)\s+)/g;

/** One long line of SQL, broken before its main clauses. SQL that has line breaks stays as it is. */
export const breakSql = (sql: string) => (sql.includes("\n") ? sql : sql.replace(CLAUSE, (_m, kept) => kept ?? "\n"));

function colored(sql: string): ReactNode[] {
  const out: ReactNode[] = [];
  let at = 0;
  for (const m of sql.matchAll(TOKEN)) {
    out.push(sql.slice(at, m.index), <span key={m.index} style={{ color: `var(--code-${m[1] ? "string" : m[2] ? "number" : "keyword"})` }}>{m[0]}</span>);
    at = m.index + m[0].length;
  }
  return [...out, sql.slice(at)];
}

export function SqlDetails({ sql, actions }: { sql: string; actions?: ReactNode }) {
  const [open, setOpen] = useState(false);
  const text = breakSql(sql);
  return (
    <div>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="inline-flex items-center gap-1 text-muted hover:text-ink">
        <ChevronRight className={cx("size-3.5 transition-transform", open && "rotate-90")} />{open ? "Hide the query" : "Show the query"}
      </button>
      {open && (
        <div className="mt-2 rounded-lg border bg-sunken">
          <pre className="selectable overflow-x-auto px-3.5 pt-3 pb-2 font-mono text-xs leading-5 whitespace-pre-wrap">{colored(text)}</pre>
          <div className="flex items-center gap-1 px-2 pb-1.5"><CopyButton text={text} label="Copy the query" />{actions}</div>
        </div>
      )}
    </div>
  );
}
