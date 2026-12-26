import { useEffect, useRef, useState } from "react";
import { DataTable } from "@/ask/data-table";
import { api, uid } from "@/lib/api";
import type { Rows } from "@/lib/nlsql/types";
import { loadSources, sources, toast } from "@/lib/state";
import { Button, Dialog, ErrorNote, Field, useAction } from "@/ui/primitives";

/** A question and the query that answers it. `seen`: its rows were just shown, in the chat. A changed query has to run first. */
export function VerifyDialog({ source, title, question: first, sql: query, seen, replaces, onSaved, onClose }: {
  source: string; title: string; question: string; sql: string; seen?: boolean; /** The question before this edit. */ replaces?: string; onSaved: () => void | Promise<void>; onClose: () => void;
}) {
  const [question, setQuestion] = useState(first);
  const [sql, setSql] = useState(query);
  const [ran, setRan] = useState<string | undefined>(seen ? query : undefined);
  const [rows, setRows] = useState<Rows>();
  const found = useRef<HTMLDivElement>(null);
  useEffect(() => { if (rows) found.current?.scrollIntoView({ block: "end" }); }, [rows]);
  const running = useAction(), saving = useAction();
  const s = sources.use()?.find((x) => x.id === source);
  const busy = running.busy || saving.busy, error = saving.error ?? running.error;
  const run = () => { saving.setError(null); setRows(undefined); return running.run(async () => { setRows(await api.previewVerified(source, sql, uid())); setRan(sql); }); };
  const save = () => saving.run(async () => {
    await api.verify(source, question.trim(), sql, replaces);
    toast("Saved as a verified question");
    void loadSources().catch(() => {});
    await onSaved();
    onClose();
  });
  return (
    <Dialog open wide onClose={onClose} title={title} description={`Similar questions about ${s?.name ?? "this source"} then follow this query. The AI gets both with those questions.`} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button busy={running.busy} disabled={busy || !sql.trim()} onClick={run}>Run</Button>
      <Button variant="primary" busy={saving.busy} disabled={busy || question.trim().length < 3 || ran !== sql} title={ran !== sql ? "Run the query first, and look at its rows" : undefined} onClick={save}>Save</Button>
    </>}>
      <div className="space-y-4">
        <Field label="Question" hint="Make it complete on its own: “Revenue by month for 2025”, not “the same for 2025”.">
          {(id) => <textarea id={id} rows={2} maxLength={1000} value={question} onChange={(e) => setQuestion(e.target.value)} className="field" />}
        </Field>
        <Field label="Query" hint="Run it and look at the rows before you save.">
          {(id) => <textarea id={id} rows={6} maxLength={20_000} spellCheck={false} value={sql} onChange={(e) => setSql(e.target.value)} className="field font-mono text-xs!" />}
        </Field>
        {error && <ErrorNote error={error} />}
        {rows && ran === sql && (rows.rows.length ? (
          <div ref={found} className="space-y-1.5"><DataTable columns={rows.columns} rows={rows.rows} currency={s?.currency} partial />
            <p className="text-xs text-muted">{rows.truncated ? `The first ${rows.rows.length} rows` : `${rows.rows.length} ${rows.rows.length === 1 ? "row" : "rows"}`}</p></div>
        ) : <p className="text-muted">The query ran and found no rows.</p>)}
      </div>
    </Dialog>
  );
}

/** One rule for the business context. */
export function HintDialog({ source, question, onClose }: { source: string; question: string; onClose: () => void }) {
  const [text, setText] = useState("");
  const { busy, error, run } = useAction();
  const name = sources.use()?.find((s) => s.id === source)?.name ?? "this source";
  return (
    <Dialog open onClose={onClose} title="Add a hint" description={`It becomes a rule for ${name}, under Measures and rules in its settings. The AI gets it with every question about this source.`} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" busy={busy} disabled={text.trim().length < 3} onClick={() => run(async () => { await api.addHint(source, text.trim()); toast("Hint added to its rules"); onClose(); })}>Add hint</Button>
    </>}>
      <div className="space-y-4">
        <Field label={`What should the AI know for “${question.length > 60 ? `${question.slice(0, 59)}…` : question}”?`} hint="For example: revenue leaves out cancelled orders.">
          {(id) => <textarea id={id} autoFocus rows={3} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} className="field" />}
        </Field>
        {error && <ErrorNote error={error} />}
      </div>
    </Dialog>
  );
}
