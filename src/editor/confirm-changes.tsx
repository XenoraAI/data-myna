import { AlertTriangle, FileSpreadsheet } from "lucide-react";
import { useState } from "react";
import { api, type Agreed, type Confirmation, type Datasource, type DatasourceDetail, type RunAnswer } from "@/lib/api";
import { Button, Confirm, cx, Dialog, Field, Input } from "@/ui/primitives";

function Ask({ c, onAnswer }: { c: Confirmation; onAnswer: (a: Agreed | null) => void }) {
  const [typed, setTyped] = useState("");
  const n = c.statements.length;
  const strong = c.statements.some((s) => s.strong);
  const ready = typed.trim() === c.typeToConfirm;
  const where = c.shared ? `on "${c.source}", for everyone who uses it` : `in "${c.source}"`;
  const go = () => ready && onAnswer({ confirm: c.token, typed });
  return (
    <Dialog wide open onClose={() => onAnswer(null)} title={`${n === 1 ? "Run this change" : `Run these ${n} changes`} in ${c.database || c.source}?`}
      description={n === 1 ? `It changes data ${where}.` : `They change data ${where}.${c.together ? " All are saved together, or none if one fails." : ""}`}
      footer={<><Button autoFocus onClick={() => onAnswer(null)}>Cancel</Button><Button variant="danger" disabled={!ready} onClick={go}>{n === 1 ? "Run the change" : `Run ${n} changes`}</Button></>}>
      <div className="space-y-3">
        <ul aria-label="Changes" className="max-h-[34vh] space-y-2 overflow-y-auto">
          {c.statements.slice(0, 200).map((s, i) => (
            <li key={i} className={cx("rounded-lg border px-3 py-2", s.strong && "bg-bad-soft")}>
              <p className="flex items-center gap-2 text-xs"><span className="font-semibold">{s.kind}</span><span className="truncate text-muted">{s.tables.join(", ")}</span></p>
              <pre className="selectable mt-1 max-h-32 overflow-y-auto font-mono text-xs leading-5 wrap-anywhere whitespace-pre-wrap">{s.sql}</pre>
              {s.why && <p className="mt-1 flex items-start gap-1.5 text-xs text-bad"><AlertTriangle className="mt-0.5 size-3.5 shrink-0" />{s.why}</p>}
            </li>
          ))}
        </ul>
        {n > 200 && <p className="text-xs text-muted">And {n - 200} more, not shown here.</p>}
        {c.reads > 0 && <p className="text-xs text-muted">{c.reads === 1 ? "1 query that only reads also runs." : `${c.reads} queries that only read also run.`}</p>}
        {c.copy && <p className="flex items-start gap-1.5 rounded-lg bg-accent-soft px-3 py-2 text-xs"><FileSpreadsheet className="mt-0.5 size-3.5 shrink-0 text-accent" />{c.copy}</p>}
        {c.notes.map((t) => <p key={t} className="flex items-start gap-1.5 rounded-lg bg-warn-soft px-3 py-2 text-xs"><AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warn" />{t}</p>)}
        {strong && <Field label={`Type ${c.typeToConfirm} to confirm`}>{(id) => <Input id={id} value={typed} onChange={(e) => setTyped(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") go(); }} />}</Field>}
      </div>
    </Dialog>
  );
}

/** Why nothing can be changed in this kind of source. The engine enforces it. */
export const cannotChange = (connector: string) => connector === "mongodb" ? "This version can only read MongoDB. Change its data with another tool, such as mongosh." : "";

/** `database`: "" is the source's own. Some servers take a name in any case, and so does the engine. */
export const isReadOnly = (s: Datasource, database: string) => !!s.readOnly?.some((d) => d.toLowerCase() === database.toLowerCase());

/** Before Read-only is turned off in one database. `shown`: its name for people. */
export function TurnOffReadOnly({ source, database, shown, onDone, onClose }: {
  source: Datasource; database: string; shown: string; onDone: (s: DatasourceDetail) => Promise<void> | void; onClose: () => void;
}) {
  return <Confirm title={`Turn off Read-only for ${shown}?`} text={`Statements you run in the SQL Editor on "${source.name}" can then change or delete data in ${shown}${source.connector === "files" ? "" : ", as far as its login may"}. You confirm each change first. AI can still only read.`}
    action="Turn off Read-only" onClose={onClose} onConfirm={async () => onDone(await api.setReadOnly(source.id, database, false))} />;
}

/** Sends a run. If it changes data, the engine answers with a summary first; once the person agrees, it is sent again
 *  with the engine's token. Null: the person said no. */
export function useConfirmedRun() {
  const [asking, setAsking] = useState<{ c: Confirmation; answer: (a: Agreed | null) => void }>();
  async function send(request: (agreed?: Agreed) => Promise<RunAnswer>): Promise<RunAnswer | null> {
    const first = await request();
    if (!first.confirm) return first;
    const agreed = await new Promise<Agreed | null>((answer) => setAsking((before) => { before?.answer(null); return { c: first.confirm!, answer }; }));
    setAsking(undefined);
    return agreed && request(agreed);
  }
  return { send, dialog: asking && <Ask key={asking.c.token} c={asking.c} onAnswer={asking.answer} /> };
}
