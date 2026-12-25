import { Check, ChevronRight, CircleAlert, CircleDashed, FileCode2, FlaskConical, Lightbulb, MessageSquare, MoreHorizontal, Pencil, Square, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { DataTable } from "@/ask/data-table";
import { breakSql, SqlDetails } from "@/ask/sql";
import { api, toError, type ApiError, type Attention, type Datasource, type Sample, type VerifiedQuestion, type VerifiedTest } from "@/lib/api";
import { REASONS } from "@/lib/nlsql/types";
import { loadQuality, modelLabel, onlySource, quality, startTests, stopTests, testError, testing, type ToTest } from "@/lib/quality";
import { ai, loadSources, openInEditor, sources, toastError, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, Confirm, cx, Dialog, ErrorNote, IconButton, Menu, Select, Spinner } from "@/ui/primitives";
import { HintDialog, VerifyDialog } from "./dialogs";

const when = (iso: string) => new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));
const count = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
const Meta = ({ parts }: { parts: (string | false | null | undefined)[] }) => <p className="text-xs text-muted">{parts.filter(Boolean).join(", ")}</p>;
const More = ({ label, ...p }: { label: string }) => <button type="button" aria-label={label} {...p} className="grid size-7 place-items-center rounded-md text-muted hover:bg-hover hover:text-ink"><MoreHorizontal className="size-4" /></button>;

function Empty({ title, text }: { title: string; text: string }) {
  return (
    <div className="rounded-xl border px-6 py-12 text-center">
      <p className="text-base font-medium">{title}</p>
      <p className="mx-auto mt-1 max-w-[440px] text-muted">{text}</p>
    </div>
  );
}

// ── needs attention ──

function why(a: Attention): string {
  if (a.vote === -1) return `Voted down${a.reason ? `: ${REASONS[a.reason].toLowerCase()}` : ""}${a.note ? `. “${a.note}”` : ""}`;
  return a.status === "failed" ? `No answer. ${a.error ?? ""}` : `The AI corrected its own query ${a.repairs} times`;
}

function AttentionRow({ a, names }: { a: Attention; names: Map<string, string> }) {
  const [dialog, setDialog] = useState<"correct" | "hint">();
  const [done, setDone] = useState(false);
  const several = a.others.length > 0;
  const resolve = (on: boolean) => api.resolveAnswer(a.chat, a.id, on).then(() => setDone(on), toastError);
  const chat = () => view.set({ name: "ask", chat: a.chat, at: a.id });
  if (done) {
    return <li className="flex items-center gap-3 px-4 py-2.5 text-muted"><Check className="size-4 shrink-0 text-good" /><span className="min-w-0 flex-1 truncate">{a.question}</span><span className="text-xs">Resolved</span><Button small variant="ghost" onClick={() => resolve(false)}>Undo</Button></li>;
  }
  return (
    <li className="flex items-start gap-3 px-4 py-3">
      <div className="min-w-0 flex-1 space-y-0.5">
        <button type="button" onClick={chat} title="Open the chat" className="line-clamp-2 text-left font-medium wrap-anywhere hover:underline">{a.question}</button>
        <p className="selectable line-clamp-3 wrap-anywhere">{why(a)}</p>
        <Meta parts={[[a.source, ...a.others].map((id) => names.get(id) ?? "a removed source").join(" and "), modelLabel(a.model), when(a.at)]} />
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {!several && <Button small onClick={() => setDialog("correct")}>Correct the query</Button>}
        <IconButton label="Mark as resolved" icon={Check} onClick={() => resolve(true)} />
        <Menu align="end" trigger={<More label={`More for ${a.question}`} />} groups={[{ items: [
          { label: "Open the chat", icon: MessageSquare, onSelect: chat },
          ...(several ? [] : [
            { label: "Open in SQL Editor", icon: FileCode2, disabled: !a.sql, onSelect: () => openInEditor(a.source, breakSql(a.sql!), a.chat) },
            { label: "Add a hint…", icon: Lightbulb, onSelect: () => setDialog("hint") }])] }]} />
      </div>
      {dialog === "correct" && <VerifyDialog source={a.source} title="Correct the query" question={a.question} sql={breakSql(a.sql ?? "")} onClose={() => setDialog(undefined)}
        onSaved={async () => { await api.resolveAnswer(a.chat, a.id, true); await loadQuality(); }} />}
      {dialog === "hint" && <HintDialog source={a.source} question={a.question} onClose={() => setDialog(undefined)} />}
    </li>
  );
}

// ── verified questions ──

const RESULT: Record<VerifiedTest["status"], [string, typeof Check, string]> = {
  passed: ["Passed", Check, "text-good"], different: ["Different result", CircleAlert, "text-warn"], failed: ["Failed", X, "text-bad"], skipped: ["Could not compare", CircleDashed, "text-muted"],
};

function Side({ title, res, source }: { title: string; res: Sample; source: Datasource }) {
  return (
    <section className="min-w-0 space-y-2">
      <h4 className="font-medium">{title}<span className="font-normal text-muted">, {count(res.rowCount, "row")}</span></h4>
      {res.rows.length ? <DataTable columns={res.columns} rows={res.rows} currency={source.currency} partial /> : <p className="text-muted">No rows</p>}
      {res.rowCount > res.rows.length && <p className="text-xs text-muted">The first {res.rows.length} are shown.</p>}
      <SqlDetails sql={res.sql} />
    </section>
  );
}

function VerifiedRow({ v, source, onTest }: { v: VerifiedQuestion; source: Datasource; onTest: () => void }) {
  const [open, setOpen] = useState(false);
  const [dialog, setDialog] = useState<"edit" | "remove">();
  const now = testing.use();
  const mine = now?.list.findIndex((t) => t.source === source.id && t.question === v.question) ?? -1;
  const waiting = !!now && mine >= now.at;
  const t = v.test, [label, Mark, color] = t ? RESULT[t.status] : ["Not tested yet", CircleDashed, "text-faint"] as const;
  return (
    <li>
      <div className="flex items-start gap-3 px-4 py-3">
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex min-w-0 flex-1 items-start gap-2.5 text-left">
          <ChevronRight className={cx("mt-0.5 size-4 shrink-0 text-muted transition-transform", open && "rotate-90")} />
          <span className="min-w-0 space-y-0.5">
            <span className="block font-medium wrap-anywhere">{v.question}</span>
            {waiting ? <span className="block text-xs text-muted">{mine === now.at ? "Testing now" : "Waiting"}</span> : (
              <span className="flex items-center gap-1.5 text-xs text-muted"><Mark className={cx("size-3.5 shrink-0", color)} />{[label, t && when(t.at), t && t.status !== "skipped" && modelLabel(t.model)].filter(Boolean).join(", ")}</span>)}
          </span>
        </button>
        <Button small disabled={!!now} onClick={onTest}>Test</Button>
        <Menu align="end" trigger={<More label={`More for ${v.question}`} />} groups={[
          { items: [{ label: "Edit…", icon: Pencil, disabled: !!now, onSelect: () => setDialog("edit") }, { label: "Open in SQL Editor", icon: FileCode2, onSelect: () => openInEditor(source.id, breakSql(v.sql)) }] },
          { items: [{ label: "Remove", icon: Trash2, danger: true, disabled: !!now, onSelect: () => setDialog("remove") }] }]} />
      </div>
      {open && (
        <div className="space-y-3 px-4 pb-4 pl-[2.6rem]">
          {t?.message && <p className="selectable wrap-anywhere">{t.message}</p>}
          {t?.expected && t.actual && t.status === "different"
            ? <div className="grid grid-cols-[repeat(auto-fit,minmax(240px,1fr))] gap-4"><Side title="Saved query" res={t.expected} source={source} /><Side title="Query of the AI" res={t.actual} source={source} /></div>
            : <pre className="selectable overflow-x-auto rounded-lg border bg-sunken px-3.5 py-3 font-mono text-xs leading-5 whitespace-pre-wrap">{breakSql(v.sql)}</pre>}
        </div>
      )}
      {dialog === "edit" && <VerifyDialog source={source.id} title="Edit the verified question" question={v.question} sql={v.sql} seen replaces={v.question} onSaved={loadQuality} onClose={() => setDialog(undefined)} />}
      {dialog === "remove" && <Confirm title="Remove this verified question?" text={`“${v.question}” and its last test are removed. Answers no longer follow its query. The chat it came from stays.`} action="Remove" onClose={() => setDialog(undefined)}
        onConfirm={async () => { await api.removeVerified(source.id, v.question); void loadSources().catch(() => {}); await loadQuality(); }} />}
    </li>
  );
}

/** Says what a test costs before it starts. */
function AskToTest({ list, byId, onClose }: { list: ToTest[]; byId: Map<string, Datasource>; onClose: () => void }) {
  const settings = ai.use();
  const refs = [...new Set(list.map((t) => byId.get(t.source)?.llmConfigId ?? settings?.defaultModel ?? ""))];
  const n = list.length;
  return (
    <Dialog open onClose={onClose} title={n === 1 ? "Test this question?" : `Test ${n} questions?`}
      description={`The AI is asked ${n === 1 ? "the question" : "each question"} again, without seeing your saved query. Then both queries run, read-only, and their results are compared.`} footer={<>
        <Button onClick={onClose}>Cancel</Button>
        {refs.includes("") ? <Button variant="primary" onClick={() => view.set({ name: "settings", tab: "ai" })}>Add an AI model</Button>
          : <Button variant="primary" onClick={() => { onClose(); void startTests(list); }}>Start {n === 1 ? "the test" : "the tests"}</Button>}
      </>}>
      <p>{refs.includes("") ? "A test needs an AI model." : <><b className="font-semibold">{count(n, "AI request")}</b>, or up to {n * 3} if the AI has to correct its queries. {n === 1 ? "It goes" : "They go"} to {refs.map(modelLabel).join(" and ")}. A cloud provider charges you for each.</>}</p>
    </Dialog>
  );
}

// ── the page ──

export function QualityScreen({ tab }: { tab: "attention" | "verified" }) {
  const page = quality.use(), only = onlySource.use(), now = testing.use(), stopped = testError.use();
  const list = sources.use() ?? [];
  ai.use(); // for the names of the models
  const [failed, setFailed] = useState<ApiError>();
  const [asking, setAsking] = useState<ToTest[]>();
  useEffect(() => { setFailed(undefined); loadQuality().catch((e) => setFailed(toError(e))); }, [only]);
  useEffect(() => { if (only && !list.some((s) => s.id === only)) onlySource.set(""); }, [only, list]);
  const byId = new Map(list.map((s) => [s.id, s])), names = new Map(list.map((s) => [s.id, s.name]));
  const verified = (page?.verified ?? []).filter((s) => byId.has(s.source));
  const all = verified.flatMap((s) => s.questions.map((v) => ({ source: s.source, question: v.question, test: v.test })));
  const tested = all.filter((v) => v.test && v.test.status !== "skipped"), passed = tested.filter((v) => v.test!.status === "passed");

  return (
    <Page title="Quality" text="Answers to look at again, and questions whose query you trust. Votes and notes stay on this computer. The AI gets only the verified questions and hints that you save."
      actions={list.length > 1 && <Select aria-label="Data source" className="w-48 shrink-0" value={only} onChange={(e) => onlySource.set(e.target.value)}><option value="">All data sources</option>{list.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</Select>}>
      {failed && <ErrorNote error={failed} />}
      {!page && !failed && <Spinner label="Opening" />}
      {page && (
        <>
          <p className="mb-6 text-base">
            {count(page.answers, "answer")} in the last 30 days, {page.votes ? `${page.good} of ${count(page.votes, "vote")} good` : "no votes yet"}. {!all.length ? "No verified questions yet."
              : tested.length ? `${passed.length} of ${count(all.length, "verified question")} passed at the last test.` : `${count(all.length, "verified question")}, not tested yet.`}
          </p>
          <div role="tablist" aria-label="Quality" className="tabs mb-5 flex gap-5 border-b">
            {([["attention", "Needs attention", page.attention.length], ["verified", "Verified questions", all.length]] as const).map(([k, label, n]) => (
              <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => view.set({ name: "quality", tab: k })} className={cx("-mb-px border-b-2 pb-2", tab === k ? "border-accent font-medium" : "border-transparent text-muted hover:text-ink")}>{label}{n > 0 && <span className="ml-1.5 text-xs font-normal text-muted tabular-nums">{n}</span>}</button>
            ))}
          </div>
          {tab === "attention" && (page.attention.length ? <>
            <ul className="divide-y rounded-xl border">{page.attention.map((a) => <AttentionRow key={a.chat + a.id} a={a} names={names} />)}</ul>
            {page.attention.length >= 200 && <p className="mt-3 text-xs text-muted">The newest 200 are shown. Resolve some to see older ones.</p>}
            {page.attention.some((a) => a.others.length) && <p className="mt-3 text-xs text-muted">Answers from several sources can't be saved as verified questions yet.</p>}
          </> : <Empty title="Nothing needs attention" text="Answers that you vote down, that failed, or where the AI corrected its query two times or more are listed here." />)}
          {tab === "verified" && (all.length ? (
            <div className="space-y-6">
              {now ? <div className="flex items-center gap-4 rounded-xl border px-4 py-3"><div className="min-w-0 flex-1"><Spinner label={`Testing ${now.at + 1} of ${now.list.length}. You can leave this page.`} /></div><Button small icon={Square} onClick={stopTests}>Stop</Button></div>
                : <div className="flex items-center gap-3"><p className="flex-1 text-muted">A test asks the AI the question again and compares the result with that of your saved query.</p><Button icon={FlaskConical} onClick={() => setAsking(all)}>Test all</Button></div>}
              {stopped && <ErrorNote error={{ message: `The tests stopped. ${stopped.message}`, hint: stopped.hint }} />}
              {verified.map((s) => (
                <section key={s.source} aria-label={names.get(s.source)}>
                  <h2 className="mb-2 font-medium">{names.get(s.source)}</h2>
                  <ul className="divide-y rounded-xl border">{s.questions.map((v) => <VerifiedRow key={v.question} v={v} source={byId.get(s.source)!} onTest={() => setAsking([{ source: s.source, question: v.question }])} />)}</ul>
                </section>
              ))}
            </div>
          ) : <Empty title="No verified questions yet" text="When an answer is right, choose the thumb up below it, then “Save as a verified question”. Similar questions follow its query, and you can test it here at any time." />)}
        </>
      )}
      {asking && <AskToTest list={asking} byId={byId} onClose={() => setAsking(undefined)} />}
    </Page>
  );
}
