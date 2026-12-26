import { APP_NAME } from "@/lib/name";
import { ArrowLeft, ChevronDown, FileSpreadsheet, MoreHorizontal, Pencil, RefreshCw, Undo2, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, toError, type ApiError, type Connection, type DatasourceDetail, type FilePreview, type Moved, type TestResult } from "@/lib/api";
import { CURRENCIES } from "@/lib/nlsql/format";
import { cannotChange, isReadOnly, TurnOffReadOnly } from "@/editor/confirm-changes";
import { ai, goneName, ifSaved, keys, leaveNow, leaving, loadSources, modelGone, setUnsaved, toast, toastError, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, Checkbox, Confirm, cx, Dialog, ErrorNote, Field, IconButton, Input, Menu, Select, Spinner, StatusDot, useAction } from "@/ui/primitives";
import { ConnectionForm, TestSteps, userMissing } from "./connection-form";
import { FilePicker, filesReady, toItems } from "./file-picker";
import { forgetJob, jobs } from "./describing";
import { emptyConnection, kindName } from "./kinds";
import { openings } from "./openings";
import { nounOf } from "./table-picker";
import { newsLines, TablesAndContext, type News, type Part } from "./tables-and-context";

type Tabs = "data" | "connection" | "answers";
interface Props { s: DatasourceDetail; done: (s: DatasourceDetail, text?: string) => void; describing: boolean }

const saved = (s: DatasourceDetail, text: string) => (s.enrichError ? `${text}, but the AI descriptions failed: ${s.enrichError}` : text);

/** What belongs to loaded files, above the list of their tables. */
function Files({ s, done, describing }: Props) {
  const [items, setItems] = useState<FilePreview[]>([]);
  const [open, setOpen] = useState(false);
  const [removing, setRemoving] = useState<string>();
  const { busy, error, run } = useAction();
  const hasAi = !!ai.use()?.defaultModel;
  const list = s.connection.sources ?? [];
  const { load, dialog } = useLoading();
  return (
    <div className="space-y-5">
      <div className="rounded-xl border">
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left hover:bg-hover">
          <FileSpreadsheet className="size-5 shrink-0 text-accent" />
          <span className="min-w-0 flex-1"><span className="block font-medium">Files and Read-only</span>
            <span className="block truncate text-xs text-muted">{`${list.length} ${list.length === 1 ? "table" : "tables"} from files. Add, replace or remove files, or protect the tables.`}</span></span>
          {!open && !!s.changedTables.length && <span className="shrink-0 text-xs text-warn">Changed in the SQL Editor</span>}
          <ChevronDown className={cx("size-4 shrink-0 text-muted transition-transform", !open && "-rotate-90")} />
        </button>
        {open && <div className="space-y-5 border-t p-4">
          <ul className="divide-y rounded-xl border">
            {list.map((f) => (
              <li key={f.table} className="flex items-center gap-3 px-3 py-2.5">
                <FileSpreadsheet className="size-5 shrink-0 text-accent" />
                <span className="min-w-0 flex-1"><span className="block truncate font-mono text-xs font-medium">{f.table}</span><span className="block truncate text-xs text-muted" title={f.path}>{f.file}{f.sheet && `, ${f.sheet}`}</span></span>
                {s.changedTables.includes(f.table) && <span className="shrink-0 text-xs text-warn">Changed in the SQL Editor</span>}
                {list.length > 1 && <IconButton label="Remove this table" icon={X} disabled={busy} onClick={() => ifSaved(() => setRemoving(f.table))} />}
              </li>
            ))}
          </ul>
          <section className="space-y-3">
            <h2 className="font-medium">Add or replace files</h2>
            <p className="text-muted">A file with the same table name replaces that table.</p>
            <FilePicker items={items} taken={[]} onChange={setItems} />
            {error && <ErrorNote error={error} />}
            {!!items.length && <Button variant="primary" busy={busy} disabled={!filesReady(items) || describing} onClick={() => ifSaved(() => void run(() => load(async (lose) => { const n = await api.updateFiles(s.id, { items: toItems(items), enrich: hasAi, lose }); setItems([]); done(n, saved(n, "Files added")); })))}>Load {items.length} {items.length === 1 ? "table" : "tables"}</Button>}
          </section>
          <ReadOnly s={s} done={done} />
        </div>}
      </div>
      {s.canUndoLoad && <div className="flex items-center gap-3 rounded-xl border px-3 py-2">
        <p className="flex-1 text-muted">The tables from before the last load are still here.</p>
        <Button small icon={Undo2} disabled={busy} onClick={() => ifSaved(() => void run(() => load(async (lose) => done(await api.undoLoad(s.id, lose), "The last load was undone"), true)))}>Undo the last load</Button>
      </div>}
      {dialog}
      {removing && <Confirm title={`Remove ${removing}?`} text={`The table is removed from ${APP_NAME}${s.changedTables.includes(removing) ? ", with the changes you made in the SQL Editor" : ""}. The original file is not touched.`} action="Remove table" onClose={() => setRemoving(undefined)} onConfirm={async () => done(await api.updateFiles(s.id, { remove: [removing], lose: s.changedTables.filter((t) => t === removing) }), "Table removed")} />}
    </div>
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
      : `You changed ${names} in the SQL Editor. Loading replaces ${asking.tables.length === 1 ? "this table" : "these tables"} with what is in the files. You can undo the load once, under Tables and context.`} /> };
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

const EXAMPLES = `Revenue means paid orders only, without cancelled or returned ones.
Our financial year starts in April, so Q1 is April to June.
An active customer has ordered in the last 90 days.
Leave out test accounts, whose names start with TEST.
When I say "store", I mean a row in the branches table.`;

function Answers({ s, done }: Props) {
  const [v, setV] = useState(s.settings);
  const box = useRef<HTMLTextAreaElement>(null);
  const { busy, error, run } = useAction();
  const settings = ai.use();
  const currency = v.currency ?? s.currency;
  return (
    <div className="max-w-[560px] space-y-5">
      <Field label="Instructions" hint={<>Write one rule per line, in plain words. The AI reads them for every question on this data source. Hints from the Quality page are kept under {s.connector === "mongodb" ? "Collections" : "Tables"} and context, in Measures and rules.
        {!v.instructions && <> <button type="button" onClick={() => { setV({ ...v, instructions: EXAMPLES }); box.current?.focus(); }} className="font-medium text-accent hover:underline">Insert examples</button></>}</>}>
        {(id) => <textarea ref={box} id={id} rows={6} maxLength={4000} value={v.instructions ?? ""} placeholder={`For example:\n${EXAMPLES}`} onChange={(e) => setV({ ...v, instructions: e.target.value })} className="field placeholder:text-muted" />}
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
  s.connector === "files" || !s.tables.length || (s.status === "Needs attention" && !s.locked) ? "data" : "connection";
/** Where the message of a source that needs attention can be acted on. */
const firstPart = (s: DatasourceDetail): Part => (s.status === "Needs attention" && /: metric /.test(s.statusMessage ?? "") ? "measures" : "tables");

export function SourceDetail({ id, part }: { id: string; part?: "tables" }) {
  const off = !!keys.use()?.problem; // the bar at the top says it then
  const [s, setS] = useState<DatasourceDetail>();
  const [missing, setMissing] = useState<ApiError>();
  const job = jobs.use()[id], describing = job?.state === "running";
  const [tab, setTab] = useState<Tabs | undefined>(job || part ? "data" : undefined); // back to what is going on, or what came of it
  const [dialog, setDialog] = useState<"rename" | "delete">();
  const [name, setName] = useState("");
  const { busy, run } = useAction();
  const { load, dialog: losing } = useLoading();
  const [news, setNews] = useState<News>();
  useEffect(() => { api.source(id).then((now) => { setS(now); setTab((t) => t ?? firstTab(now)); }, (e) => setMissing(toError(e))); }, [id, job?.result]); // again when descriptions were added
  const away = leaving.use();
  const done: Props["done"] = (next, text) => { setS(next); if (text) toast(text, !!next.enrichError); loadSources().catch(toastError); };
  const back = <button type="button" onClick={() => view.set({ name: "sources" })} className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-muted hover:bg-hover hover:text-ink"><ArrowLeft className="size-4" />Data sources</button>;
  if (!s) return <Page back={back} title="Data source">{missing ? <ErrorNote error={missing} /> : <Spinner label="Opening" />}</Page>;

  const files = s.connector === "files";
  const list: [Tabs, string][] = [...(files ? [] : [["connection", "Connection"] as [Tabs, string]]), ["data", s.connector === "mongodb" ? "Collections and context" : "Tables and context"], ["answers", "Answers"]];
  const rename = () => { setDialog(undefined); void run(async () => done(await api.updateSource(id, { name }), "Renamed")).then((ok) => { if (!ok) toast("That name is taken or not valid", true); }); };
  const refresh = () => ifSaved(() => {
    if (!files) setTab("data");
    void run(() => load(async (lose) => {
      const now = await api.refreshSource(id, lose);
      const changes = now.changes, some = changes && newsLines({ changes }, nounOf(s.connector)).length > 0;
      setNews(some ? { changes } : undefined);
      done(now, now.status === "Error" ? undefined : files ? "Files loaded again" : some ? undefined : "Nothing changed since the last time");
    }).catch(toastError));
  });
  const props = { s, done, describing };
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
      {s.locked && !off && <div className="mb-5"><ErrorNote error={{ message: "The saved password can't be opened.", hint: "Enter it again under Connection." }}><Button small onClick={() => ifSaved(() => setTab("connection"))}>Open Connection</Button></ErrorNote></div>}
      {/* On that tab the box with the next step says these two, and what to do. */}
      {s.statusMessage && !(tab === "data" && (!s.tables.length || /^The tables changed: (table|column) \S+ is not in the database$/.test(s.statusMessage))) && <div className="mb-5"><ErrorNote error={{ message: s.statusMessage }} /></div>}
      <div role="tablist" aria-label="Data source" className="tabs mb-5 flex gap-5 border-b">
        {list.map(([k, label]) => <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => { if (tab !== k) ifSaved(() => setTab(k)); }} className={cx("-mb-px border-b-2 pb-2", tab === k ? "border-accent font-medium" : "border-transparent text-muted hover:text-ink")}>{label}</button>)}
      </div>
      <div role="tabpanel" key={`${tab}${tab === "connection" ? s.updatedAt : ""}`}>
        {tab === "data" && <TablesAndContext s={s} done={done} refresh={refresh} refreshing={busy} news={news} onNews={setNews} first={firstPart(s)} files={files && <Files {...props} />} />}
        {tab === "connection" && <ConnectionTab {...props} onMoved={(moved) => { setNews({ moved }); forgetJob(id); setTab("data"); }} />}
        {tab === "answers" && <Answers {...props} />}
      </div>
      {losing}
      {away && <Confirm title="Leave without saving?" text="Your changes to the tables, descriptions and rules are not saved yet." action="Leave without saving" cancel="Stay here" onClose={() => leaving.set(null)} onConfirm={leaveNow} />}
      <Dialog open={dialog === "rename"} onClose={() => setDialog(undefined)} title="Rename data source" footer={<><Button onClick={() => setDialog(undefined)}>Cancel</Button><Button variant="primary" disabled={!name.trim()} onClick={rename}>Rename</Button></>}>
        <Input autoFocus aria-label="Name" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) rename(); }} />
      </Dialog>
      {dialog === "delete" && <Confirm title={`Delete "${s.name}"?`} action="Delete data source" onClose={() => setDialog(undefined)}
        text={`Its connection, business context, verified questions, chats with your votes, saved queries and history are removed from this computer. ${files ? "Your original files stay." : "The database itself is not touched."} This can't be undone.`}
        onConfirm={async () => { await api.deleteSource(id); setUnsaved(null); await loadSources(); view.set({ name: "sources" }); }} />}
    </Page>
  );
}
