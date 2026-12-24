import { APP_NAME } from "@/lib/name";
import { KeyRound } from "lucide-react";
import type { Extension } from "@codemirror/state";
import { useEffect, useState, type ReactNode } from "react";
import { CopyButton } from "@/ask/sql";
import { api, toError, type ApiError, type Structure } from "@/lib/api";
import { ErrorNote, Spinner } from "@/ui/primitives";
import { SqlText } from "./code";

/** What a tab shows instead of a query: how a table, view or routine is built. */
export interface DbObject { kind: "table" | "view" | "function" | "procedure"; schema: string; name: string; id?: string; database?: string }

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto rounded-xl border">
      <table className="w-full text-left text-xs">
        <thead className="bg-sunken text-muted"><tr>{head.map((h) => <th key={h} scope="col" className="px-3 py-1.5 font-medium">{h}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i} className="border-t">{r.map((v, k) => <td key={k} className="selectable px-3 py-1.5 align-top font-mono wrap-anywhere">{v}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}
const Part = ({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) => (
  <section><div className="mb-2 flex h-7 items-center justify-between"><h2 className="font-medium">{title}</h2>{action}</div>{children}</section>
);

export function StructureView({ source, object: o, lang, version }: { source: string; object: DbObject; lang: Extension; /** Read again when it goes up. */ version: number }) {
  const [s, setS] = useState<Partial<Structure> & { create: string }>();
  const [error, setError] = useState<ApiError>();
  useEffect(() => {
    let live = true;
    (o.id ? api.definition(source, o.id, o.database) : api.structure(source, o.schema, o.name, o.database)).then((x) => { if (live) { setS(x); setError(undefined); } }, (e) => live && setError(toError(e)));
    return () => { live = false; };
  }, [source, o.id, o.schema, o.name, o.database, version]);
  return (
    <div className="h-full overflow-y-auto"><div className="max-w-[920px] space-y-6 px-6 py-5">
      <h1 className="text-base font-semibold">{o.database && o.database !== o.schema && `${o.database}.`}{o.schema && `${o.schema}.`}{o.name} <span className="text-sm font-normal text-muted">{o.kind}</span></h1>
      {error ? <ErrorNote error={error} /> : !s ? <Spinner label="Reading the structure" /> : <>
        {s.columns && <Part title="Columns"><Table head={["Name", "Type", "Empty allowed", "Default", "Comment"]} rows={s.columns.map((c) => [
          <span className="flex items-center gap-1.5">{c.name}{s.primaryKey!.includes(c.name) && <KeyRound aria-label="Primary key" className="size-3 shrink-0 text-warn" />}</span>,
          c.type, c.nullable ? "yes" : "no", c.auto === "generated" ? `made from ${c.default ?? "other columns"}` : c.auto ? "next number" : c.default, c.comment])} /></Part>}
        {!!s.primaryKey?.length && <Part title="Primary key"><p className="selectable font-mono text-xs">{s.primaryKey.join(", ")}</p></Part>}
        {!!s.foreignKeys?.length && <Part title="Foreign keys"><Table head={["Name", "Columns", "Points to"]} rows={s.foreignKeys.map((f) => [f.name, f.columns.join(", "), `${f.table} (${f.references.join(", ")})`])} /></Part>}
        {!!s.indexes?.length && <Part title="Indexes"><Table head={["Name", "Columns", "Unique"]} rows={s.indexes.map((i) => [i.name, i.columns.join(", "), i.unique ? "yes" : "no"])} /></Part>}
        {!!s.checks?.length && <Part title="Checks"><Table head={["Name", "Rule"]} rows={s.checks.map((c) => [c.name, c.definition])} /></Part>}
        <Part title="CREATE statement" action={<CopyButton text={s.create} label="Copy the statement" />}>
          {s.createIsBuilt && <p className="mb-2 text-xs text-muted">Built by {APP_NAME} from the catalog. The database keeps no statement of its own, so details such as storage options are missing.</p>}
          <div className="overflow-hidden rounded-xl border"><SqlText text={s.create} lang={lang} /></div>
        </Part>
      </>}
    </div></div>
  );
}
