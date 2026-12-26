import { APP_NAME } from "@/lib/name";
import { ArrowLeft, FileSpreadsheet, MoreHorizontal, Pencil, RefreshCw, Undo2, Sparkles, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { YamlEditor } from "@/editor/code";
import { api, toError, type ApiError, type Changes, type Connection, type DatasourceDetail, type FilePreview, type Moved, type Schema, type TestResult } from "@/lib/api";
import { CURRENCIES } from "@/lib/nlsql/format";
import { cannotChange, isReadOnly, TurnOffReadOnly } from "@/editor/confirm-changes";
import { ai, goneName, keys, loadSources, modelGone, toast, toastError, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, Checkbox, Confirm, cx, Dialog, ErrorNote, Field, IconButton, Input, Menu, Select, Spinner, StatusDot, useAction } from "@/ui/primitives";
import { Matches } from "@/ask/across";
import type { Match } from "@/lib/nlsql/types";
import { ConnectionForm, TestSteps, userMissing } from "./connection-form";
import { FilePicker, filesReady, toItems } from "./file-picker";
import { describe as startDescribing, forgetJob, jobs, stopDescribing } from "./describing";
import { emptyConnection, kindName } from "./kinds";
import { openings } from "./openings";
import { nounOf, purpose, TablePicker } from "./table-picker";

type Tabs = "data" | "context" | "connection" | "answers";
interface Props { s: DatasourceDetail; done: (s: DatasourceDetail, text?: string) => void; /** Goes to Business context, where the descriptions appear. Not a second time while it runs. */ describe: () => void; describing: boolean; /** Databases: reads the list of tables again. */ refresh: () => void; refreshing: boolean; news?: News }
/** What a saved connection or a refresh changed. It stays until the page is left. */
interface News { moved?: Moved | null; changes?: Changes }

const saved = (s: DatasourceDetail, text: string) => (s.enrichError ? `${text}, but the AI descriptions failed: ${s.enrichError}` : text);

function WhatChanged({ news: { moved, changes }, noun }: { news: News; noun: string }) {
  const some = (n: number) => `${n} ${noun}${n === 1 ? "" : "s"}`;
  const lines: string[] = [];
  if (moved) {
    lines.push(`Connected to ${moved.database}. Its ${noun}s were read just now.`);
    if (moved.back) lines.push(`${some(moved.back)} and what was written about ${moved.back === 1 ? "it" : "them"} came back from the last time.`);
    if (moved.stayed) lines.push(`${some(moved.stayed)} ${moved.stayed === 1 ? "is" : "are"} in both databases with the same columns, so ${moved.stayed === 1 ? "it stays" : "they stay"} selected, with ${moved.stayed === 1 ? "its" : "their"} descriptions.`);
    lines.push(moved.back || moved.stayed ? `Check which ${noun}s are selected. New ones have no description yet.` : `Select the ${noun}s to ask about, then describe them.`);
  }
  if (changes) {
    if (changes.new.length) lines.push(`New: ${changes.new.join(", ")}.`);
    if (changes.gone.length) lines.push(`Gone: ${changes.gone.join(", ")}.`);
    for (const c of changes.columns) lines.push(`${c.table}: ${[c.new.length && `new column ${c.new.join(", ")}`, c.gone.length && `no longer has ${c.gone.join(", ")}`].filter(Boolean).join("; ")}.`);
    if (!lines.length) lines.push("Nothing changed since the last time.");
  }
  if (!lines.length) return null;
  return <div role="status" className="selectable max-h-40 space-y-1 overflow-y-auto rounded-xl border px-4 py-3">{lines.map((l) => <p key={l} className="wrap-anywhere">{l}</p>)}</div>;
}

function Tables({ s, done, describe, describing, refresh, refreshing, news }: Props) {
  const [schema, setSchema] = useState<Schema>();
  const [failed, setFailed] = useState<ApiError>();
  const [chosen, setChosen] = useState(new Set(s.tables));
  const { busy, error, run } = useAction();
  const files = s.connector === "files", noun = nounOf(s.connector);
  useEffect(() => { api.schema(s.id).then((now) => {
    setSchema(now); setFailed(undefined);
    setChosen((c) => new Set([...c].filter((id) => now.tables.some((t) => t.id === id)))); // a table that is gone can't stay selected
  }, (e) => setFailed(toError(e))); }, [s.id, s.updatedAt]);
  if (failed) return <ErrorNote error={failed}>{!files && <Button small busy={refreshing} onClick={refresh}>Refresh</Button>}</ErrorNote>;
  if (!schema) return <Spinner label={`Reading the ${noun}s`} />;
  const changed = chosen.size !== s.tables.length || s.tables.some((t) => !chosen.has(t));
  const save = () => run(async () => done(await api.updateSource(s.id, { tables: [...chosen], enrich: false }), noun === "table" ? "Tables saved" : "Collections saved"));
  return (
    <div className="space-y-4">
      <div className="flex items-start gap-4">
        <div className="flex-1 space-y-1">
          <h2 className="font-medium">{purpose(noun).title}</h2>
          <p className="text-muted">{purpose(noun).text}{files && " Tables and views that you make there are listed here too."}</p>
        </div>
        {!files && <div className="shrink-0 space-y-1 text-right">
          <Button icon={RefreshCw} busy={refreshing} disabled={busy || describing} title={`Read the list of ${noun}s from the database again`} onClick={refresh}>Refresh</Button>
          {s.lastSyncedAt && <p className="text-xs text-muted">Last read {new Date(s.lastSyncedAt).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</p>}
        </div>}
      </div>
      {news && !refreshing && <WhatChanged news={news} noun={noun} />}
      <TablePicker noun={noun} tables={schema.tables} chosen={chosen} added={news?.changes?.new} onChange={setChosen} />
      {error && <ErrorNote error={error} />}
      <div className="flex items-center gap-2">
        <Button variant="primary" busy={busy} disabled={!changed || !chosen.size || describing} onClick={save}>Save {noun}s</Button>
        {!files && <Button icon={Sparkles} disabled={busy || !chosen.size} onClick={async () => { if (describing || !changed || await save()) describe(); }}>{describing ? "Describing…" : "Describe with AI"}</Button>}
        <span className="text-xs text-muted">{s.tables.length ? `${s.semanticCoverage}% described. ` : ""}{s.semanticCoverage < 100 && "Questions work without descriptions, but answers are better with them."}</span>
      </div>
      <p aria-live="polite" className="text-warn">{!chosen.size ? `Questions need at least one ${noun}. Select one to save.` : changed && `Not saved yet. Questions use the new selection after you click Save ${noun}s.`}</p>
    </div>
  );
}

function Files(props: Props) {
  const { s, done, describe, describing } = props;
  const [items, setItems] = useState<FilePreview[]>([]);
  const [removing, setRemoving] = useState<string>();
  const { busy, error, run } = useAction();
  const hasAi = !!ai.use()?.defaultModel;
  const list = s.connection.sources ?? [];
  const { load, dialog } = useLoading();
  return (
    <div className="space-y-5">
      <ul className="divide-y rounded-xl border">
        {list.map((f) => (
          <li key={f.table} className="flex items-center gap-3 px-3 py-2.5">
            <FileSpreadsheet className="size-5 shrink-0 text-accent" />
            <span className="min-w-0 flex-1"><span className="block truncate font-mono text-xs font-medium">{f.table}</span><span className="block truncate text-xs text-muted" title={f.path}>{f.file}{f.sheet && `, ${f.sheet}`}</span></span>
            {s.changedTables.includes(f.table) && <span className="shrink-0 text-xs text-warn">Changed in the SQL Editor</span>}
            {list.length > 1 && <IconButton label="Remove this table" icon={X} disabled={busy} onClick={() => setRemoving(f.table)} />}
          </li>
        ))}
      </ul>
      {s.canUndoLoad && <div className="flex items-center gap-3 rounded-xl border px-3 py-2">
        <p className="flex-1 text-muted">The tables from before the last load are still here.</p>
        <Button small icon={Undo2} disabled={busy} onClick={() => run(() => load(async (lose) => done(await api.undoLoad(s.id, lose), "The last load was undone"), true))}>Undo the last load</Button>
      </div>}
      <section className="space-y-3">
        <h2 className="font-medium">Add or replace files</h2>
        <p className="text-muted">A file with the same table name replaces that table.</p>
        <FilePicker items={items} taken={[]} onChange={setItems} />
        {error && <ErrorNote error={error} />}
        <div className="flex gap-2">
          {!!items.length && <Button variant="primary" busy={busy} disabled={!filesReady(items) || describing} onClick={() => run(() => load(async (lose) => { const n = await api.updateFiles(s.id, { items: toItems(items), enrich: hasAi, lose }); setItems([]); done(n, saved(n, "Files added")); }))}>Load {items.length} {items.length === 1 ? "table" : "tables"}</Button>}
          {!items.length && <Button icon={Sparkles} disabled={busy} onClick={describe}>{describing ? "Describing…" : "Describe tables with AI"}</Button>}
        </div>
      </section>
      <section className="space-y-3 border-t pt-5">
        <Tables key={s.updatedAt} {...props} news={undefined} />
      </section>
      <ReadOnly s={s} done={done} />
      {dialog}
      {removing && <Confirm title={`Remove ${removing}?`} text={`The table is removed from ${APP_NAME}${s.changedTables.includes(removing) ? ", with the changes you made in the SQL Editor" : ""}. The original file is not touched.`} action="Remove table" onClose={() => setRemoving(undefined)} onConfirm={async () => done(await api.updateFiles(s.id, { remove: [removing], lose: s.changedTables.filter((t) => t === removing) }), "Table removed")} />}
    </div>
  );
}

/** Which columns match those of other sources. The person confirmed each when asking about both. */
function MatchesWithOthers({ id }: { id: string }) {
  const [list, setList] = useState<Match[]>([]);
  useEffect(() => { api.matches(id).then(setList, toastError); }, [id]);
  if (!list.length) return null;
  return (
    <section className="max-w-[640px] space-y-3 border-t pt-5">
      <h2 className="font-medium">Matches with other sources</h2>
      <p className="text-muted">Used when you ask about both together. If you remove one, you are asked again.</p>
      <Matches list={list} onRemove={(m) => { api.removeMatch(m).then(() => setList((all) => all.filter((x) => x !== m)), toastError); }} />
    </section>
  );
}

/** Loads files. If that would replace what the person changed in the SQL Editor, the engine says so first, and they choose. */
function useLoading() {
  const [asking, setAsking] = useState<{ tables: string[]; undo: boolean; go: () => Promise<void> }>();
  async function load(request: (lose: string[]) => Promise<void>, undo = false) {
    try { await request([]); } catch (e) {
      const { code, tables } = toError(e);
      if (code !== "WOULD_LOSE") throw e;
      setAsking({ tables, undo, go: () => request(tables) });
    }
  }
  const names = asking?.tables.join(", ");
  return { load, dialog: asking && <Confirm title="Replace your changes?" onClose={() => setAsking(undefined)} onConfirm={asking.go} cancel="Keep my changes"
    action={asking.undo ? "Undo the load and lose them" : "Load and lose them"}
    text={asking.undo ? `You changed ${names} in the SQL Editor after the last load. Undoing that load brings the older tables back, without these changes.`
      : `You changed ${names} in the SQL Editor. Loading replaces ${asking.tables.length === 1 ? "this table" : "these tables"} with what is in the files. You can undo the load once, on the Files tab.`} /> };
}

/** How "Describe with AI" is going, or what came of it. */
function DescribeStatus({ id, unsaved, describe }: { id: string; unsaved: boolean; describe: () => void }) {
  const job = jobs.use()[id];
  if (!job) return null;
  const again = <Button small icon={Sparkles} disabled={unsaved} title={unsaved ? "Save your own changes first" : undefined} onClick={describe}>{job.state === "done" ? "Describe the rest" : "Try again"}</Button>;
  if (job.state === "running") {
    return <div className="flex items-center gap-4 rounded-xl border px-4 py-3"><div className="flex-1"><Spinner label="AI is describing your tables. This can take a minute. You can leave this page." /></div><Button small onClick={() => stopDescribing(id)}>Cancel</Button></div>;
  }
  if (job.state === "failed") {
    const setup = job.error!.code === "LLM_NOT_SET_UP" || job.error!.code === "MODEL_GONE";
    return <ErrorNote error={job.error!}><div className="flex gap-2 pt-1.5">{again}{setup && <Button small onClick={() => view.set({ name: "settings", tab: "ai" })}>AI settings</Button>}</div></ErrorNote>;
  }
  const added = job.result?.described ?? [], complete = job.result?.complete;
  const text = job.state === "stopped" ? "Stopped. Nothing was changed."
    : added.length ? "New descriptions were added and saved. Text that was already there did not change."
      : complete ? "Everything already has a description. Nothing was changed." : "The AI had nothing to add. You can write the missing descriptions below.";
  return (
    <div role="status" className="flex items-start gap-3 rounded-xl border px-4 py-3">
      <div className="min-w-0 flex-1 space-y-1.5">
        <p>{text}</p>
        {!!added.length && <ul className="selectable max-h-32 space-y-0.5 overflow-y-auto text-xs text-muted">{added.map((d) => <li key={d.table} className="wrap-anywhere"><span className="font-mono font-medium text-ink">{d.table}</span>: {[d.itself && "the table", ...d.columns].filter(Boolean).join(", ")}</li>)}</ul>}
        {(job.state === "stopped" || (!!added.length && !complete)) && again}
      </div>
      <IconButton label="Close" icon={X} onClick={() => forgetJob(id)} />
    </div>
  );
}

function Context({ s, done, describe, describing }: Props) {
  const [yaml, setYaml] = useState(s.semanticYaml);
  const { busy, error, run } = useAction();
  return (
    <div className="space-y-4">
      <p className="max-w-[640px] text-muted">What the AI knows about your data: what tables and columns mean, how a measure is calculated, and your verified questions. Correct a description here and answers follow it.</p>
      <DescribeStatus id={s.id} unsaved={yaml !== s.semanticYaml} describe={describe} />
      {!describing && <YamlEditor value={s.semanticYaml} onChange={setYaml} />}
      {error && <ErrorNote error={error} />}
      {!describing && <Button variant="primary" busy={busy} disabled={yaml === s.semanticYaml} onClick={() => run(async () => { done(await api.updateSource(s.id, { semanticYaml: yaml }), "Business context saved"); forgetJob(s.id); })}>Save</Button>}
      <MatchesWithOthers id={s.id} />
    </div>
  );
}

/** Read-only for the SQL Editor, one database at a time. The engine enforces it. */
function ReadOnly({ s, done }: Pick<Props, "s" | "done">) {
  const [turningOff, setTurningOff] = useState<string>();
  const { error, run } = useAction();
  const files = s.connector === "files";
  const database = files ? s.name : s.connection.database || s.location, never = cannotChange(s.connector);
  return (
    <section className="space-y-3 border-t pt-5">
      <h2 className="font-medium">SQL Editor</h2>
      {never ? <p className="text-muted">Read-only. {never}</p> : (
        <Checkbox checked={isReadOnly(s, "")} onChange={(on) => (on ? void run(async () => done(await api.setReadOnly(s.id, "", true), "Read-only is on")) : setTurningOff(""))}>
          Read-only
          <span className="block text-xs text-muted">{files ? "Turn it on to protect these tables. While it is off, you can add, edit and delete data" : "Turn it on for a database that must not change, such as a live one. While it is off, you can add, edit and delete data as far as the login may"}, and you confirm every change first. AI can only read, always.</span>
        </Checkbox>
      )}
      {!never && s.readOnly?.filter(Boolean).map((d) => <Checkbox key={d} checked onChange={() => setTurningOff(d)}>Read-only for {d} too</Checkbox>)}
      {error && <ErrorNote error={error} />}
      {turningOff !== undefined && <TurnOffReadOnly source={s} database={turningOff} shown={turningOff || database} onClose={() => setTurningOff(undefined)} onDone={(x) => done(x, "Read-only is off")} />}
    </section>
  );
}

function ConnectionTab({ s, done, onMoved }: Props & { onMoved: (m: Moved) => void }) {
  const [leaving, setLeaving] = useState<ApiError>();
  const [c, setC] = useState<Connection>(() => ({ ...emptyConnection(s.connector), ...s.connection, password: "", uri: "", clientCert: "" }));
  const [test, setTest] = useState<TestResult>();
  const [tried, setTried] = useState(false);
  const { busy, error, run: act } = useAction();
  const run = async (fn: () => Promise<unknown>) => { setTried(true); if (!userMissing(s.connector, c)) await act(fn); };
  const save = async (leave = false) => {
    setTest(undefined);
    try {
      const now = await api.updateSource(s.id, { connection: c, leave });
      done(now, "Connection saved");
      if (now.moved) onMoved(now.moved);
    } catch (e) {
      if (toError(e).code !== "LEAVES_TEXT" || leave) throw e;
      setLeaving(toError(e));
    }
  };
  return (
    <div className="max-w-[560px] space-y-6"><form className="space-y-5" onSubmit={(e) => { e.preventDefault(); void run(save); }}>
      <ConnectionForm kind={s.connector} value={c} onChange={setC} saved={s.id} tried={tried} />
      {test && <TestSteps result={test} />}
      {error && <ErrorNote error={error} />}
      <div className="flex gap-2">
        <Button type="submit" variant="primary" busy={busy}>Save connection</Button>
        <Button disabled={busy} onClick={() => run(async () => setTest(await api.testConnection(s.connector, c, s.id)))}>Test</Button>
        {busy && <Spinner label="Connecting and reading the database" />}
      </div>
    </form>{leaving && <Confirm title="Change the database?" text={`${leaving.message} ${leaving.hint}`} action="Change the database" onClose={() => setLeaving(undefined)} onConfirm={() => save(true)} />}<ReadOnly s={s} done={done} /></div>
  );
}

function Answers({ s, done }: Props) {
  const [v, setV] = useState(s.settings);
  const { busy, error, run } = useAction();
  const settings = ai.use();
  const currency = v.currency ?? s.currency;
  return (
    <div className="max-w-[560px] space-y-5">
      <Field label="Instructions" hint="Rules for every answer, such as: revenue excludes cancelled orders; the year starts in April.">
        {(id) => <textarea id={id} rows={5} maxLength={4000} value={v.instructions ?? ""} onChange={(e) => setV({ ...v, instructions: e.target.value })} className="field" />}
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Currency" hint="How money columns are shown. Nothing is converted.">{(id) => (
          <Select id={id} value={currency} onChange={(e) => setV({ ...v, currency: e.target.value })}>
            {CURRENCIES.map((c) => <option key={c.code} value={c.code}>{c.label}</option>)}
            {!CURRENCIES.some((c) => c.code === currency) && <option value={currency}>{currency}</option>}
          </Select>
        )}</Field>
        <Field label="Rows per answer" hint="More rows take longer.">{(id) => (
          <Select id={id} value={v.guardrails?.maxRows ?? 1000} onChange={(e) => setV({ ...v, guardrails: { ...v.guardrails, maxRows: Number(e.target.value) } })}>
            {[100, 500, 1000, 5000].map((n) => <option key={n} value={n}>{n.toLocaleString()}</option>)}
          </Select>
        )}</Field>
      </div>
      <Field label="AI model">{(id) => (
        <Select id={id} value={v.answers?.llmConfigId ?? ""} onChange={(e) => setV({ ...v, answers: { ...v.answers, llmConfigId: e.target.value || null } })}>
          <option value="">Default model</option>
          {modelGone(settings, v.answers?.llmConfigId) && <option value={v.answers!.llmConfigId!}>{goneName(v.answers!.llmConfigId!)}</option>}
          {settings?.providers.filter((p) => p.connected).map((p) => <optgroup key={p.id} label={p.name}>{p.models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}</optgroup>)}
        </Select>
      )}</Field>
      {error && <ErrorNote error={error} />}
      <Button variant="primary" busy={busy} disabled={JSON.stringify(v) === JSON.stringify(s.settings)} onClick={() => run(async () => done(await api.updateSource(s.id, { settings: v }), "Saved"))}>Save</Button>
    </div>
  );
}

/** What opens first: the connection, or what needs a change. */
const firstTab = (s: DatasourceDetail): Tabs =>
  s.connector === "files" || !s.tables.length ? "data" : s.status === "Needs attention" && !s.locked ? "context" : "connection";

export function SourceDetail({ id }: { id: string }) {
  const off = !!keys.use()?.problem; // the bar at the top says it then
  const [s, setS] = useState<DatasourceDetail>();
  const [missing, setMissing] = useState<ApiError>();
  const job = jobs.use()[id], describing = job?.state === "running";
  const [tab, setTab] = useState<Tabs | undefined>(job && "context"); // back to what is going on, or what came of it
  const [dialog, setDialog] = useState<"rename" | "delete">();
  const [name, setName] = useState("");
  const { busy, run } = useAction();
  const { load, dialog: losing } = useLoading();
  const [news, setNews] = useState<News>();
  useEffect(() => { api.source(id).then((now) => { setS(now); setTab((t) => t ?? firstTab(now)); }, (e) => setMissing(toError(e))); }, [id, job?.result]); // again when descriptions were added
  const done: Props["done"] = (next, text) => { setS(next); if (text) toast(text, !!next.enrichError); loadSources().catch(toastError); };
  const back = <button type="button" onClick={() => view.set({ name: "sources" })} className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-muted hover:bg-hover hover:text-ink"><ArrowLeft className="size-4" />Data sources</button>;
  if (!s) return <Page back={back} title="Data source">{missing ? <ErrorNote error={missing} /> : <Spinner label="Opening" />}</Page>;

  const files = s.connector === "files";
  const list: [Tabs, string][] = [...(files ? [] : [["connection", "Connection"] as [Tabs, string]]), ["data", files ? "Files" : s.connector === "mongodb" ? "Collections" : "Tables"], ["context", "Business context"], ["answers", "Answers"]];
  const rename = () => { setDialog(undefined); void run(async () => done(await api.updateSource(id, { name }), "Renamed")).then((ok) => { if (!ok) toast("That name is taken or not valid", true); }); };
  const describe = () => { setTab("context"); void startDescribing(id, s.name); };
  const refresh = () => {
    if (!files) setTab("data");
    void run(() => load(async (lose) => {
      const now = await api.refreshSource(id, lose);
      setNews({ changes: now.changes });
      done(now, files && now.status === "Connected" ? "Files loaded again" : undefined);
    }).catch(toastError));
  };
  const props = { s, done, describe, describing, refresh, refreshing: busy, news };
  return (
    <Page back={back} title={s.name}
      text={<span className="flex items-center gap-2"><StatusDot status={s.status} />{s.status}, {kindName(s.connector)}, <span className="selectable truncate">{s.location}</span></span>}
      actions={<div className="flex items-center gap-1.5">
        {openings(s).slice(0, 2).map((o) => <Button key={o.label} icon={o.icon} disabled={o.disabled} onClick={o.onSelect}>{o.label}</Button>)}
        <Menu align="end" trigger={<button type="button" aria-label="More" className="grid size-8 place-items-center rounded-lg text-muted hover:bg-hover hover:text-ink"><MoreHorizontal className="size-4" /></button>} groups={[
          { items: [{ label: files ? "Load the files again" : `Refresh ${nounOf(s.connector)}s`, icon: RefreshCw, disabled: busy || describing, onSelect: refresh },
            { label: "Rename", icon: Pencil, onSelect: () => { setName(s.name); setDialog("rename"); } }] },
          { items: [{ label: "Delete", icon: Trash2, danger: true, onSelect: () => setDialog("delete") }] }]} />
      </div>}>
      {s.locked && !off && <div className="mb-5"><ErrorNote error={{ message: "The saved password can't be opened.", hint: "Enter it again under Connection." }}><Button small onClick={() => setTab("connection")}>Open Connection</Button></ErrorNote></div>}
      {s.statusMessage && <div className="mb-5"><ErrorNote error={{ message: s.statusMessage }} /></div>}
      <div role="tablist" aria-label="Data source" className="tabs mb-5 flex gap-5 border-b">
        {list.map(([k, label]) => <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => setTab(k)} className={cx("-mb-px border-b-2 pb-2", tab === k ? "border-accent font-medium" : "border-transparent text-muted hover:text-ink")}>{label}</button>)}
      </div>
      <div role="tabpanel" key={`${tab}${tab === "connection" || tab === "context" ? s.updatedAt : ""}`}>
        {tab === "data" && (files ? <Files {...props} /> : <Tables {...props} />)}
        {tab === "context" && <Context {...props} />}
        {tab === "connection" && <ConnectionTab {...props} onMoved={(moved) => { setNews({ moved }); forgetJob(id); setTab("data"); }} />}
        {tab === "answers" && <Answers {...props} />}
      </div>
      {losing}
      <Dialog open={dialog === "rename"} onClose={() => setDialog(undefined)} title="Rename data source" footer={<><Button onClick={() => setDialog(undefined)}>Cancel</Button><Button variant="primary" disabled={!name.trim()} onClick={rename}>Rename</Button></>}>
        <Input autoFocus aria-label="Name" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) rename(); }} />
      </Dialog>
      {dialog === "delete" && <Confirm title={`Delete "${s.name}"?`} action="Delete data source" onClose={() => setDialog(undefined)}
        text={`Its connection, business context, verified questions, chats with your votes, saved queries and history are removed from this computer. ${files ? "Your original files stay." : "The database itself is not touched."} This can't be undone.`}
        onConfirm={async () => { await api.deleteSource(id); await loadSources(); view.set({ name: "sources" }); }} />}
    </Page>
  );
}
