import { APP_NAME } from "@/lib/name";
import { ArrowLeft, ChevronDown, FileSpreadsheet, MoreHorizontal, Pencil, RefreshCw, Undo2, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, toError, type Connection, type DatasourceDetail, type Moved, type Schema } from "@/lib/api";
import { CURRENCIES } from "@/lib/nlsql/format";
import { cannotChange, isReadOnly, TurnOffReadOnly } from "@/editor/confirm-changes";
import { ai, currentSource, goneName, ifSaved, keys, leaveNow, loadSources, modelGone, newQuery, setUnsaved, toast, toastError, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, Checkbox, Confirm, cx, Dialog, ErrorNote, Field, IconButton, Input, Menu, Select, Spinner, StatusDot, useAction } from "@/ui/primitives";
import { ConnectionStep } from "./connection-form";
import { FilePicker } from "./file-picker";
import { filesReady, labelOf, toItems, type Picked, type There } from "./file-tables";
import { forgetJob, jobs } from "./describing";
import { emptyConnection, kindName } from "./kinds";
import { openings } from "./openings";
import { Leaving, placesOf, ReadOnlyBox, Steps, type Place } from "./steps";
import { nounOf, purpose } from "./table-picker";
import { newsLines, TablesAndContext, type News, type Part, type Saver } from "./tables-and-context";

interface Props { s: DatasourceDetail; done: (s: DatasourceDetail, text?: string) => void; describing: boolean }

const saved = (s: DatasourceDetail, text: string) => (s.enrichError ? `${text}, but the AI descriptions failed: ${s.enrichError}` : text);

/** What belongs to loaded files, above the list of their tables. */
function Files({ s, done, describing, saver }: Props & { /** The source is being added: open at once, and "Continue" loads what was chosen. */ saver?: Saver }) {
  const [items, setItems] = useState<Picked[]>([]);
  const [reading, setReading] = useState(false);
  const [schema, setSchema] = useState<Schema>();
  const [open, setOpen] = useState(!!saver);
  const [removing, setRemoving] = useState<string>();
  const { busy, error, run } = useAction();
  const hasAi = !!ai.use()?.defaultModel;
  const from = s.connection.sources ?? [], list = [...new Set(from.map((f) => f.table))].map((table) => ({ table, files: from.filter((f) => f.table === table) }));
  const { load, dialog } = useLoading();
  useEffect(() => { api.schema(s.id).then(setSchema, () => {}); }, [s.id, s.updatedAt]); // without it, the engine still says when a name is taken
  const there: There[] = [...list.map((t) => t.table).filter((t) => !schema?.tables.some((x) => x.name.toLowerCase() === t)).map((name) => ({ name, columns: null })),
    ...(schema?.tables ?? []).map((t) => ({ name: t.name.toLowerCase(), columns: t.kind === "table" ? t.columns.map((c) => c.name) : null }))]
    .map((t) => ({ ...t, changed: s.changedTables.includes(t.name), from: from.filter((f) => f.table === t.name) }));
  const send = () => load(async (lose) => { const n = await api.updateFiles(s.id, { items: toItems(items, there), enrich: hasAi && !saver, lose }); setItems([]); done(n, saved(n, "Files added")); });
  const waiting = describing && "AI is describing the tables. You can load files when it is done.";
  const keep = () => setUnsaved(items.length ? () => setItems([]) : null, "files");
  useEffect(() => { keep(); return () => setUnsaved(null, "files"); }, [items]);
  const loadNow = () => {
    setUnsaved(null, "files"); // these are not lost: only other changes are asked about
    ifSaved(() => { setItems(items); void run(send); });
    keep();
  };
  useEffect(() => {
    if (!saver) return;
    saver.current.files = async () => {
      if (reading) throw new ApiError("The files are still being read.");
      if (!items.length) return true;
      if (waiting) throw new ApiError(waiting);
      if (!filesReady(items, there)) throw new ApiError("Give each table a name of its own first.");
      return send();
    };
    return () => { saver.current.files = undefined; };
  });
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
                <span className="min-w-0 flex-1"><span className="block truncate font-mono text-xs font-medium">{f.table}</span>{f.files.map((x, n) => <span key={n} className="block truncate text-xs text-muted" title={x.path}>{labelOf(x)}</span>)}</span>
                {s.changedTables.includes(f.table) && <span className="shrink-0 text-xs text-warn">Changed in the SQL Editor</span>}
                {list.length > 1 && <IconButton label="Remove this table" icon={X} disabled={busy} onClick={() => ifSaved(() => setRemoving(f.table))} />}
              </li>
            ))}
          </ul>
          <section className="space-y-3">
            <h2 className="font-medium">Add files</h2>
            <p className="text-muted">Each file becomes a new table. If a file has the same columns as a table, you can add its rows there.</p>
            <FilePicker items={items} reading={reading} setReading={setReading} there={there} onChange={setItems} />
            {error && <ErrorNote error={error} />}
            {!!items.length && !saver && <div className="flex flex-wrap items-center gap-3">
              <Button variant="primary" busy={busy} disabled={reading || !filesReady(items, there) || describing} onClick={loadNow}>Load {items.length} {items.length === 1 ? "file" : "files"}</Button>
              {waiting && <p className="text-muted">{waiting}</p>}
            </div>}
          </section>
          <section className="space-y-3 border-t pt-5"><h2 className="font-medium">SQL Editor</h2><ReadOnly s={s} done={done} /></section>
        </div>}
      </div>
      {s.canUndoLoad && <div className="flex items-center gap-3 rounded-xl border px-3 py-2">
        <p className="flex-1 text-muted">The tables from before the last load are still here.</p>
        <Button small icon={Undo2} disabled={busy} onClick={() => ifSaved(() => void run(() => load(async (lose) => done(await api.undoLoad(s.id, lose), "The last load was undone"), true)))}>Undo the last load</Button>
      </div>}
      {dialog}
      {removing && <Confirm title={`Remove ${removing}?`} text={`The table is removed from ${APP_NAME}${from.filter((f) => f.table === removing).length > 1 ? `, with the rows of all its ${from.filter((f) => f.table === removing).length} files` : ""}${s.changedTables.includes(removing) ? ", with the changes you made in the SQL Editor" : ""}. The original files are not touched.`} action="Remove table" onClose={() => setRemoving(undefined)} onConfirm={async () => done(await api.updateFiles(s.id, { remove: [removing], lose: s.changedTables.filter((t) => t === removing) }), "Table removed")} />}
    </div>
  );
}

/** Loads files. If that would replace what the person changed in the SQL Editor, the engine says so first, and they choose. */
function useLoading() {
  const [asking, setAsking] = useState<{ tables: string[]; undo: boolean; go: () => Promise<void> }>();
  /** False: it is not done yet, the person is being asked. */
  async function load(request: (lose: string[]) => Promise<void>, undo = false) {
    try { await request([]); return true; } catch (e) {
      const { code, tables } = toError(e);
      if (code !== "WOULD_LOSE") throw e;
      setAsking({ tables, undo, go: () => request(tables) });
      return false;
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
  const database = s.connector === "files" ? s.name : s.connection.database || s.location;
  return <>
    <ReadOnlyBox kind={s.connector} checked={isReadOnly(s, "")} onChange={(on) => (on ? void run(async () => done(await api.setReadOnly(s.id, "", true), "Read-only is on")) : setTurningOff(""))} />
    {!cannotChange(s.connector) && s.readOnly?.filter(Boolean).map((d) => <Checkbox key={d} checked onChange={() => setTurningOff(d)}>Read-only for {d} too</Checkbox>)}
    {error && <ErrorNote error={error} />}
    {turningOff !== undefined && <TurnOffReadOnly source={s} database={turningOff} shown={turningOff || database} onClose={() => setTurningOff(undefined)} onDone={(x) => done(x, "Read-only is off")} />}
  </>;
}

/** `onNext`: while the source is being added, where to go once the connection is saved. */
function ConnectionTab({ s, done, onMoved, onNext }: Props & { onMoved: (m: Moved) => void; onNext?: () => void }) {
  const [leaving, setLeaving] = useState<ApiError>();
  const blank = (x: DatasourceDetail): Connection => ({ ...emptyConnection(x.connector), ...x.connection, password: "", uri: "", clientCert: "" });
  const [c, setC] = useState(() => blank(s));
  const save = async (now: Connection, leave = false) => {
    if (onNext && JSON.stringify(now) === JSON.stringify(blank(s))) return onNext();
    try {
      const next = await api.updateSource(s.id, { connection: now, leave });
      done(next, "Connection saved");
      setC(blank(next));
      if (next.moved) onMoved(next.moved);
      onNext?.();
    } catch (e) {
      if (toError(e).code !== "LEAVES_TEXT" || leave) throw e;
      setLeaving(toError(e));
    }
  };
  return <>
    <ConnectionStep kind={s.connector} value={c} onChange={setC} saved={s.id} label={onNext ? "Continue" : "Save connection"} onSubmit={(now) => save(now)}><ReadOnly s={s} done={done} /></ConnectionStep>
    {leaving && <Confirm title="Change the database?" text={`${leaving.message} ${leaving.hint}`} action="Change the database" onClose={() => setLeaving(undefined)} onConfirm={() => save(c, true)} />}
  </>;
}

const EXAMPLES = `Revenue means paid orders only, without cancelled or returned ones.
Our financial year starts in April, so Q1 is April to June.
An active customer has ordered in the last 90 days.
Leave out test accounts, whose names start with TEST.
When I say "store", I mean a row in the branches table.`;

function Answers({ s, done, saver }: Props & { saver?: Saver }) {
  const [v, setV] = useState(s.settings);
  const box = useRef<HTMLTextAreaElement>(null);
  const { busy, error, run } = useAction();
  const settings = ai.use();
  const currency = v.currency ?? s.currency;
  const dirty = JSON.stringify(v) !== JSON.stringify(s.settings), save = async () => done(await api.updateSource(s.id, { settings: v }), "Saved");
  if (saver) saver.current.answers = async () => { if (dirty) await save(); };
  useEffect(() => { // in the settings the Save button is right there
    if (!saver) return;
    setUnsaved(dirty ? () => setV(s.settings) : null, "answers");
    return () => setUnsaved(null, "answers");
  }, [saver, dirty, s.settings]);
  return (
    <div className="max-w-[560px] space-y-5">
      <Field label="Instructions" hint={<>Write one rule per line, in plain words. The AI reads them for every question on this data source. Hints from the Quality page are kept under {s.connector === "mongodb" ? "Collections" : "Tables"} and context, in Business terms.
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
      {!saver && <Button variant="primary" busy={busy} disabled={!dirty} onClick={() => run(save)}>Save</Button>}
    </div>
  );
}

/** What opens first: the connection, or what needs a change. */
const firstTab = (s: DatasourceDetail): Place =>
  s.connector === "files" || !s.tables.length || (s.status === "Needs attention" && !s.locked) ? "data" : "connection";
/** Where the message of a source that needs attention can be acted on. */
const firstPart = (s: DatasourceDetail): Part => (s.status === "Needs attention" && /: (metric|term) /.test(s.statusMessage ?? "") ? "terms" : "tables");

/** `adding`: the steps after the first one, for a source that was just saved. Every step stays there, so that going back keeps what was typed. */
export function SourceDetail({ id, part, adding = false }: { id: string; part?: "tables"; adding?: boolean }) {
  const off = !!keys.use()?.problem; // the bar at the top says it then
  const [s, setS] = useState<DatasourceDetail>();
  const [missing, setMissing] = useState<ApiError>();
  const job = jobs.use()[id], describing = job?.state === "running";
  const [tab, setTab] = useState<Place | undefined>(job || part || adding ? "data" : undefined); // back to what is going on, or what came of it
  const [dialog, setDialog] = useState<"rename" | "delete">();
  const [name, setName] = useState("");
  const { busy, run } = useAction();
  const { load, dialog: losing } = useLoading();
  const [news, setNews] = useState<News>();
  useEffect(() => { api.source(id).then((now) => { setS(now); setTab((t) => t ?? firstTab(now)); }, (e) => setMissing(toError(e))); }, [id, job?.result]); // again when descriptions were added
  const [read, setRead] = useState(false);
  const saver: Saver = useRef({ onRead: () => setRead(true) });
  const [round, setRound] = useState(0); // another database: its tables start anew
  const [title, setTitle] = useState<string>();
  const [ready, setReady] = useState(false), [stopping, setStopping] = useState(false);
  const steps = useAction();
  const done: Props["done"] = (next, text) => { setS(next); if (text && !adding) toast(text, !!next.enrichError); loadSources().catch(toastError); };
  const back = <button type="button" onClick={() => view.set({ name: "sources" })} className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-muted hover:bg-hover hover:text-ink"><ArrowLeft className="size-4" />Data sources</button>;
  if (!s) return <Page back={back} title="Data source">{missing ? <ErrorNote error={missing} /> : <Spinner label="Opening" />}</Page>;

  const files = s.connector === "files";
  const rename = () => { setDialog(undefined); void run(async () => done(await api.updateSource(id, { name }), "Renamed")).then((ok) => { if (!ok) toast("That name is taken or not valid", true); }); };
  const afterSaving = (go: () => void) => (adding ? void (saver.current.data?.() ?? Promise.resolve()).catch(() => {}).then(go) : ifSaved(go)); // the steps save by themselves
  const refresh = () => afterSaving(() => {
    if (!files) setTab("data");
    void run(() => load(async (lose) => {
      const now = await api.refreshSource(id, lose);
      if (now.moved) { setNews({ moved: now.moved }); forgetJob(id); setRound((n) => n + 1); return done(now); }
      const changes = now.changes, some = changes && newsLines({ changes }, nounOf(s.connector)).length > 0;
      setNews(some ? { changes } : undefined);
      done(now, now.status === "Error" ? undefined : files ? "Files loaded again" : some ? undefined : "Nothing changed since the last time");
    }).catch(toastError));
  });
  const props = { s, done, describing };
  const connection = <ConnectionTab {...props} onNext={adding ? () => setTab("data") : undefined} onMoved={(moved) => { setNews({ moved }); forgetJob(id); setRound(round + 1); setTab("data"); }} />;
  const data = <TablesAndContext key={round} s={s} done={done} refresh={refresh} refreshing={busy} news={news} onNews={setNews} first={firstPart(s)} files={files && (adding ? <></> : <Files {...props} />)} saver={adding ? saver : undefined} />;
  const deleteNow = async () => { await api.deleteSource(id); leaveNow(); await loadSources(); view.set({ name: "sources" }); };

  if (ready) {
    return (
      <Page back={back} title={`${s.name} is ready`} text="What would you like to do first?">
        <div className="flex flex-wrap gap-2">{openings(s).map((o, i) => <Button key={o.label} variant={i ? "secondary" : "primary"} icon={o.icon} disabled={o.disabled} onClick={o.onSelect}>{o.label}</Button>)}</div>
      </Page>
    );
  }
  if (adding && tab) {
    const typed = title?.trim() || s.name;
    const finish = () => { currentSource.set(id); newQuery.set({ n: newQuery.get().n + 1, sql: "", source: id }); setReady(true); }; // the SQL Editor opens on it next time, not on the last tab
    /** Saves what is there, then goes on. What cannot be saved is shown in its step. */
    const goOn = (to: Place | "end") => void steps.run(async () => {
      if (tab === "connection" && (await saver.current.files?.()) === false) return;
      for (const p of ["data", "answers"] as const) {
        if (tab === "connection" || (p === "answers" && to === "answers")) continue;
        try { await saver.current[p]?.(); } catch (e) { setTab(p); throw e; }
      }
      if (typed !== s.name) done(await api.updateSource(id, { name: typed }));
      if (to === "end") finish(); else setTab(to);
    });
    /** What was chosen is kept, also when the connection or the files change then. What cannot be saved yet stays in its step. */
    const goBack = () => void steps.run(async () => { if (tab === "data") await saver.current.data?.().catch(() => {}); setTab(tab === "data" ? "connection" : "data"); });
    const select = purpose(nounOf(s.connector));
    return (
      <Page back={<Button small variant="ghost" onClick={() => setStopping(true)}>Cancel</Button>}
        title={tab === "data" ? select.title : tab === "answers" ? "Say how to answer" : files ? "Add files" : `Connect to ${kindName(s.connector)}`}
        text={tab === "data" ? select.text : tab === "answers" ? "Optional. You can change this later in the settings." : files ? "Files are copied into a private database on this computer. The originals stay as they are." : "Your password is encrypted and stays on this computer."}>
        <Steps kind={s.connector} now={tab} />
        {tab === "connection" && (files ? <Files {...props} saver={saver} /> : connection)}
        <div hidden={tab !== "data"}>{data}</div>
        <div hidden={tab !== "answers"}><Answers {...props} saver={saver} /></div>
        {(files || tab !== "connection") && <div className="sticky bottom-4 z-10 mt-5 space-y-2.5 rounded-xl border bg-panel p-3 shadow-pop">
          {steps.error && <ErrorNote error={steps.error} />}
          <div className="flex flex-wrap items-center gap-2">
            {tab !== "connection" && <Button disabled={steps.busy} onClick={goBack}>Back</Button>}
            <label className="mr-auto flex items-center gap-2">Name<Input maxLength={80} value={title ?? s.name} onChange={(e) => setTitle(e.target.value)} className="w-56" /></label>
            {tab !== "connection" && <Button variant={tab === "answers" ? "primary" : "secondary"} busy={steps.busy} disabled={!read} onClick={() => goOn("end")}>Finish</Button>}
            {tab !== "answers" && <Button variant="primary" busy={steps.busy} disabled={!read} onClick={() => goOn(tab === "connection" ? "data" : "answers")}>Continue</Button>}
          </div>
        </div>}
        {losing}
        <Leaving text={`"${s.name}" is in your list of data sources, but your last changes in these steps are not saved.`} />
        <Dialog open={stopping} onClose={() => setStopping(false)} title={`Keep "${s.name}"?`} footer={<>
          <Button variant="danger" busy={busy} onClick={() => run(deleteNow).then((ok) => { if (!ok) toast("It could not be removed. Delete it in the list of data sources.", true); })}>Remove it</Button>
          <Button variant="primary" onClick={() => { leaveNow(); view.set({ name: "sources" }); }}>Keep it for later</Button></>}
          description={`${files ? "The files are loaded" : "The connection works and is saved"}. Keep it, and go on later in its settings; what you changed since the last step is not saved. Or remove it from this computer. ${files ? "Your original files stay." : "The database itself is not touched."}`} />
      </Page>
    );
  }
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
        {placesOf(s.connector).map(([k, label]) => <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => { if (tab !== k) ifSaved(() => setTab(k)); }} className={cx("-mb-px border-b-2 pb-2", tab === k ? "border-accent font-medium" : "border-transparent text-muted hover:text-ink")}>{label}</button>)}
      </div>
      <div role="tabpanel" key={tab}>
        {tab === "data" && data}
        {tab === "connection" && connection}
        {tab === "answers" && <Answers {...props} />}
      </div>
      {losing}
      <Leaving text="What you changed here is not saved yet, and files you chose are not loaded." />
      <Dialog open={dialog === "rename"} onClose={() => setDialog(undefined)} title="Rename data source" footer={<><Button onClick={() => setDialog(undefined)}>Cancel</Button><Button variant="primary" disabled={!name.trim()} onClick={rename}>Rename</Button></>}>
        <Input autoFocus aria-label="Name" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) rename(); }} />
      </Dialog>
      {dialog === "delete" && <Confirm title={`Delete "${s.name}"?`} action="Delete data source" onClose={() => setDialog(undefined)}
        text={`Its connection, business context, verified questions, chats with your votes, saved queries and history are removed from this computer. ${files ? "Your original files stay." : "The database itself is not touched."} This can't be undone.`}
        onConfirm={deleteNow} />}
    </Page>
  );
}
