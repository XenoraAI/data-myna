import { ChevronDown, Database, FastForward, FileDown, FolderOpen, Lock, LockOpen, MessageSquare, MoreHorizontal, Play, Plus, Save, Search, Sparkles, Square, TextQuote, WandSparkles, X } from "lucide-react";
import { openSearchPanel } from "@codemirror/search";
import type { EditorView } from "@codemirror/view";
import { useEffect, useMemo, useRef, useState } from "react";
import { SourcePicker } from "@/ask/composer";
import { SchemaChip, SchemaStep } from "@/ask/schema-step";
import { inWords, look, several } from "@/ask/scope";
import type { Scope, Scopes } from "@/lib/nlsql/types";
import { api, toError, uid, type ApiError, type SavedQuery, type Statement } from "@/lib/api";
import { ai, chats, currentSource, loadSources, newQuery, sources, toast, toastError, view as screen } from "@/lib/state";
import { createSavedStore } from "@/lib/store";
import { Header } from "@/ui/header";
import { Button, cx, Dialog, ErrorNote, Field, IconButton, Input, Menu, Spinner, Confirm } from "@/ui/primitives";
import { catalogs, databases, keyOf, readCatalog, readDatabases, refreshSource, runsIn, type Place } from "./catalog";
import { CodeEditor, forgetCode, languageOf, markFailed, replaceText, selected } from "./code";
import { cannotChange, isReadOnly, TurnOffReadOnly, useConfirmedRun } from "./confirm-changes";
import { Panel } from "./panel";
import { Result, ResultTabs } from "./results";
import { forgetEdits, hasEdits, RowEditor } from "./row-editor";
import { firstRows, quoteName, tableName, template } from "./sql-text";
import { StructureView, type DbObject } from "./structure";
import { showSystem } from "./tree";

interface Tab { id: string; name: string; source: string; sql: string; savedId?: string; savedSql?: string; chat?: string; /* where the query came from */
  shows?: { schema: string; name: string; sql: string }; /* the "Show rows" query of one table: its rows can be edited */
  database?: string; schema?: string; /* where it runs, see Place; missing in tabs saved by older versions */
  scope?: Scope; /* the schemas that Ask AI may use in this tab, once confirmed */
  object?: DbObject; /* shown instead of a query */ }
const tabs = createSavedStore<{ list: Tab[]; active: string }>("editor-tabs", { list: [], active: "" });
const split = createSavedStore("editor-split", 44); // percent of the height for the query
const LIMITS = [100, 1000, 5000];
const limit = createSavedStore("editor-limit", 1000);

const patch = (id: string, change: Partial<Tab>) => tabs.set((t) => ({ ...t, list: t.list.map((x) => (x.id === id ? { ...x, ...change } : x)) }));

function addTab(source: string, sql = "", from?: Partial<Tab>) {
  const { list } = tabs.get();
  let n = 1;
  while (list.some((t) => t.name === `Query ${n}`)) n += 1;
  const tab: Tab = { id: uid(), name: `Query ${n}`, source, sql, ...from };
  tabs.set({ list: [...list, tab], active: tab.id });
  return tab;
}

/** `offset`: where the text that ran starts in the editor. `results` has one entry per statement. */
interface Run { runId?: string; kind?: "run" | "ai"; started?: number; results?: Statement[]; active?: number; offset?: number; error?: ApiError; note?: string; editing?: boolean }

function Elapsed({ since }: { since: number }) {
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 200); return () => clearInterval(t); }, []);
  return <span className="tabular-nums">{((Date.now() - since) / 1000).toFixed(1)} s</span>;
}

let seen = 0; // the last newQuery request this screen acted on

export function EditorScreen({ shown }: { shown: boolean }) {
  const list = sources.use() ?? [];
  const picked = currentSource.use();
  const asked = newQuery.use();
  const { list: open, active } = tabs.use();
  const hasAi = !!ai.use()?.defaultModel;
  const tab = open.find((t) => t.id === active);
  const source = list.find((s) => s.id === tab?.source);
  const from = chats.use().find((c) => c.id === tab?.chat);
  const [runs, setRuns] = useState<Record<string, Run>>({});
  const place: Place = { database: tab?.database ?? "", schema: tab?.schema ?? "" };
  const found = catalogs.use()[keyOf(tab?.source ?? "", place.database)]?.data;
  // Bare names mean the schema that the tab runs in.
  const schema = useMemo(() => found && { ...found, defaultSchema: place.schema || found.defaultSchema }, [found, place.schema]);
  const known = databases.use()[tab?.source ?? ""]?.data ?? [];
  const system = showSystem.use();
  const [turningOff, setTurningOff] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [step, setStep] = useState<{ tab: string; then?: "write" | "fix" }>(); // choosing the schemas for Ask AI
  const [focus, setFocus] = useState(0);
  const choose = (then?: "write" | "fix") => { setStep({ tab: active, then }); setFocus((n) => n + 1); };
  const [closing, setClosing] = useState<Tab>();
  const [catalog, setCatalog] = useState(0); // goes up when tables, views or routines may have changed
  const { send, dialog } = useConfirmedRun();
  const [saving, setSaving] = useState<string>();
  const [version, setVersion] = useState(0);
  const height = split.use();
  const maxRows = limit.use();
  const code = useRef<EditorView>(null);
  const run = tab ? runs[tab.id] ?? {} : {};
  const setRun = (id: string, change: Partial<Run>) => setRuns((r) => ({ ...r, [id]: { ...r[id], ...change } }));

  useEffect(() => {
    if (!shown) return;
    if (asked.n !== seen) {
      seen = asked.n;
      const to = list.find((s) => s.id === asked.source)?.id ?? tab?.source ?? picked; // it may have been removed since
      if (to) addTab(to, asked.sql, { chat: asked.chat });
    } else if (!tabs.get().list.length && picked) addTab(picked);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shown, asked, picked]);

  const load = async (id: string, quiet = false) => {
    await refreshSource(id, quiet);
    setCatalog((n) => n + 1);
    const was = list.find((s) => s.id === id);
    if (was?.connector !== "files") return;
    await loadSources().catch(toastError); // a change here can break what the AI knows about these tables
    const now = sources.get()?.find((s) => s.id === id);
    if (now?.statusMessage && now.statusMessage !== was.statusMessage) toast(`${now.statusMessage}${/[.]$/.test(now.statusMessage) ? "" : "."} See it in Data sources.`, true);
  };
  // lastSyncedAt: a changed connection or new files bring other tables.
  const synced = source?.lastSyncedAt;
  const lastSync = useRef(new Map<string, string | null | undefined>());
  const lastPlace = useRef(new Map<string, string>());
  useEffect(() => {
    if (!shown || !source) return;
    const changed = lastSync.current.has(source.id) && lastSync.current.get(source.id) !== synced;
    if (source.connector !== "files" && lastPlace.current.get(source.id) !== source.location) {
      if (lastPlace.current.has(source.id)) {
        // Rows of the database before must not look like, or be edited as, rows of this one. The SQL stays.
        const moved = open.filter((t) => t.source === source.id && !t.database).map((t) => t.id);
        setRuns((r) => Object.fromEntries(Object.entries(r).filter(([id]) => !moved.includes(id))));
        toast(`${source.name} is connected to ${source.location} now. Its tabs run there.`);
      }
      lastPlace.current.set(source.id, source.location);
    }
    lastSync.current.set(source.id, synced);
    if (changed) void load(source.id);
    else { void readDatabases(source.id); void readCatalog(source.id, place.database); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shown, source?.id, synced, place.database]);
  const lang = useMemo(() => languageOf(schema), [schema]);

  if (!list.length || !tab) {
    return (
      <div className="flex h-full flex-col"><Header />
        <div className="grid flex-1 place-items-center"><div className="max-w-80 text-center">
          <h1 className="text-base font-semibold">{list.length ? "No open queries" : "Connect data to write queries"}</h1>
          <p className="mt-1 mb-4 text-muted">{list.length ? "Open a tab to write SQL." : "Add a database or files, then run SQL on them here."}</p>
          {list.length ? <Button variant="primary" icon={Plus} onClick={() => addTab(picked ?? list[0].id)}>New query</Button>
            : <Button variant="primary" onClick={() => screen.set({ name: "sources", add: true })}>Add a data source</Button>}
        </div></div>
      </div>
    );
  }

  const { id } = tab;
  const busy = !!run.runId;
  const shownResult = run.results?.[run.active ?? 0];
  const mongo = source?.connector === "mongodb";

  const textNow = () => code.current!.state.doc.toString();
  /** Marks the first statement that failed, if the text is still the one that ran. */
  function mark(on: Tab, text: string, offset: number, results: Statement[]) {
    const bad = results.find((r) => r.status === "error");
    if (bad && tabs.get().active === on.id && code.current && textNow().slice(offset, offset + text.length) === text) {
      markFailed(code.current, { from: offset + bad.start, to: offset + bad.end, at: bad.position === null ? null : offset + bad.position });
    }
  }
  /** `at`: only the statement at this place of the text. */
  async function execute(on: Tab, sql: string, { at, offset = 0, plan }: { at?: number; offset?: number; plan?: boolean } = {}) {
    if (!sql.trim() || runs[on.id]?.runId) return;
    if (hasEdits(on.id)) { toast("Save or undo your row changes first.", true); return; }
    forgetEdits(on.id);
    const runId = uid(), started = Date.now();
    setRun(on.id, { runId, kind: "run", started, error: undefined, note: undefined, editing: false });
    if (code.current && on.id === tabs.get().active && !on.object) markFailed(code.current, null);
    try {
      if (plan) {
        const rows = await api.plan(on.source, { sql, at, runId, ...runsIn(on) });
        setRun(on.id, { runId: undefined, active: 0, offset, results: [{ ...rows, start: 0, end: 0, status: "ok", kind: "Query plan", affected: null, error: null, position: null }] });
        return;
      }
      const out = await send((agreed) => api.run(on.source, { sql, at, runId, maxRows: limit.get(), ...runsIn(on), ...agreed }));
      if (!out) { setRun(on.id, { runId: undefined }); return; } // the person said no
      const bad = out.results.findIndex((r) => r.status === "error");
      setRun(on.id, { runId: undefined, results: out.results, active: bad < 0 ? out.results.length - 1 : bad, offset });
      mark(on, sql, offset, out.results);
      if (out.structureChanged) void load(on.source, true);
    } catch (e) { setRun(on.id, { runId: undefined, results: undefined, error: toError(e) }); }
    setVersion((v) => v + 1);
  }
  /** The selection, or else the statement at the cursor; `all`: every statement of the tab. */
  function runNow(all = false, plan = false) {
    const v = code.current;
    if (!v || !source || tab!.object) return;
    const part = all || mongo ? null : selected(v);
    if (part) void execute(tab!, part.sql, { offset: part.offset, plan, at: plan ? 0 : undefined });
    else void execute(tab!, textNow(), { at: all || mongo ? undefined : v.state.selection.main.head, plan });
  }
  /** Text for the editor: into this tab if it is empty, else into a new one. */
  function put(sql: string, more: Partial<Tab>): Tab {
    if (tab!.object || tab!.sql.trim() || busy) return addTab(tab!.source, sql, more);
    replaceText(code.current!, sql);
    patch(id, more);
    code.current!.focus();
    return { ...tab!, ...more };
  }
  /** Runs this tab somewhere else. What it showed came from the old place. */
  function move(to: Place & { source?: string }) {
    if (busy) { toast("Stop the query first.", true); return; }
    if (hasEdits(id)) { toast("Save or undo your row changes first.", true); return; }
    forgetEdits(id);
    setRun(id, { results: undefined, error: undefined, note: undefined, editing: false });
    patch(id, { shows: undefined, ...to });
  }
  /** Bare names in a query that comes from the tree mean this schema: the tab's own, if it is in the same database. */
  const treePlace = (database: string) => {
    const at: Place = { database, schema: database === place.database ? place.schema : "" };
    const s = catalogs.get()[keyOf(tab!.source, database)]!.data!;
    return { at, schema: { ...s, defaultSchema: at.schema || s.defaultSchema } };
  };
  function openObject(object: DbObject) {
    const same = open.find((t) => t.source === tab!.source && (t.object?.database ?? "") === (object.database ?? "") && t.object?.name === object.name && t.object.schema === object.schema && t.object.id === object.id);
    if (same) tabs.set({ list: open, active: same.id });
    else addTab(tab!.source, "", { name: object.name, object, database: object.database });
  }

  async function format() {
    const v = code.current!, part = selected(v), text = part?.sql ?? textNow();
    try {
      const out = await api.format(tab!.source, text);
      const from = part?.offset ?? 0;
      if (code.current !== v || v.state.sliceDoc(from, from + text.length) !== text) return; // typed in the meantime
      if (out.sql !== text) replaceText(v, out.sql, from, from + text.length);
      if (out.skipped) toast(out.skipped === 1 ? "1 statement was left as it is." : `${out.skipped} statements were left as they are.`);
    } catch (e) { toastError(e); }
  }
  async function openFile() {
    try {
      const file = await window.desktop.openSql();
      if (file && "error" in file) toast(file.error, true);
      else if (file) put(file.text, { name: file.name });
    } catch (e) { toastError(e); }
  }
  async function saveFile() {
    try {
      const name = await window.desktop.saveSql({ name: tab!.name, text: textNow() });
      if (name) toast(`Saved to ${name}`);
    } catch (e) { toastError(e); }
  }

  async function assist(action: "write" | "explain" | "fix", scope = tab!.scope) {
    if (busy || !code.current) return;
    if (action === "write" && source && look(source, scope).need) { choose(action); return; }
    const runId = uid();
    // A fix is for the statement that failed; the others in the tab stay as they are.
    const bad = action === "fix" ? shownResult : undefined;
    const from = bad ? (run.offset ?? 0) + bad.start : 0;
    const only = bad && textNow().slice(from, from + bad.sql.length) === bad.sql;
    const sql = only ? bad.sql : textNow();
    const problem = bad?.error ?? run.error;
    setRun(id, { runId, kind: "ai", started: Date.now(), note: undefined });
    try {
      const out = await api.assist(tab!.source, { action, sql, prompt, schemas: source && several(source) ? scope?.use : undefined, error: problem ? `${problem.message} ${problem.hint ?? ""}` : undefined, runId });
      // The answer goes into the editor as one step, so one undo brings the old text back.
      if (out.sql) {
        const start = only ? from : 0;
        if (tabs.get().active === id && code.current) {
          if (only && textNow().slice(start, start + sql.length) !== sql) throw new Error("The query was changed in the meantime. Try again.");
          replaceText(code.current, out.sql, start, only ? start + sql.length : undefined);
        } else {
          const text = tabs.get().list.find((t) => t.id === id)?.sql ?? "";
          forgetCode(id);
          patch(id, { sql: only ? text.slice(0, start) + out.sql + text.slice(start + sql.length) : out.sql });
        }
        setPrompt("");
      }
      setRun(id, { runId: undefined, note: out.text || (out.sql ? "Here is the query. Check it, then run it." : ""), ...(out.sql ? { error: undefined, results: undefined } : {}) });
    } catch (e) {
      if (toError(e).code === "CHOOSE_SCHEMAS" && action === "fix") { setRun(id, { runId: undefined }); choose(action); return; } // the query does not say which
      setRun(id, { runId: undefined, results: undefined, error: toError(e) });
    }
  }

  function close(t: Tab, sure = false) {
    if (!sure && hasEdits(t.id)) { setClosing(t); return; }
    forgetEdits(t.id);
    if (runs[t.id]?.runId) void api.cancel(runs[t.id].runId!).catch(() => {});
    const i = open.indexOf(t);
    const rest = open.filter((x) => x !== t);
    tabs.set({ list: rest, active: t.id === active ? (rest[Math.min(i, rest.length - 1)]?.id ?? "") : active });
    setTimeout(() => forgetCode(t.id)); // after the editor of the tab has closed
  }

  async function save(name: string) {
    try {
      const sql = textNow();
      const q = await api.saveQuery(tab!.source, { name, sql, ...runsIn(place) }, tab!.savedId);
      patch(id, { name: q.name, savedId: q.id, savedSql: sql });
      setSaving(undefined);
      setVersion((v) => v + 1);
      toast("Query saved");
    } catch (e) { toast(toError(e).message, true); }
  }
  /** Back to the chat this query came from, or to a new question on the same data. */
  function goToChat() {
    if (!from && source) currentSource.set(source.id);
    screen.set({ name: "ask", chat: from?.id ?? null });
  }
  const openQuery = ({ sql, database, schema }: { sql: string } & Place, q?: SavedQuery) => {
    const already = q && open.find((t) => t.savedId === q.id);
    if (already) tabs.set({ list: open, active: already.id });
    else addTab(tab!.source, sql, { database, schema, ...(q && { name: q.name, savedId: q.id, savedSql: q.sql }) });
  };

  const drag = (e: React.PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget.parentElement!.getBoundingClientRect();
    const bar = e.currentTarget;
    bar.setPointerCapture(e.pointerId);
    bar.onpointermove = (m) => split.set(Math.round(Math.min(80, Math.max(15, ((m.clientY - box.top) / box.height) * 100))));
    bar.onpointerup = () => { bar.onpointermove = null; };
  };

  const own = known.find((d) => d.own)?.name;
  const database = place.database || own || (mongo && known.length ? "All databases" : source?.name) || "";
  const never = source ? cannotChange(source.connector) : "";
  const readOnly = !!never || (!!source && isReadOnly(source, place.database!));
  const all = mongo && !!known.length && !own; // the source uses every database, and a query of the AI names its own
  const elsewhere = !all && (!!place.database || !!place.schema); // AI knows only the source's own place
  const names = found?.schemas.filter((s) => !s.system || system || s.name === place.schema)
    .sort((a, b) => Number(b.name === found.defaultSchema) - Number(a.name === found.defaultSchema)) ?? [];
  const badge = source && (readOnly ? (
    <button type="button" onClick={() => (never ? toast(never) : setTurningOff(true))} title={never || `Nothing you run here can change ${database}. Click to turn Read-only off.`}
      className="ml-auto flex shrink-0 items-center gap-1 rounded-md bg-active px-1.5 py-0.5 text-xs font-medium hover:text-ink"><Lock className="size-3" />Read-only</button>
  ) : (
    <span className="ml-auto"><IconButton icon={LockOpen} label={`Make ${database} read-only`} onClick={() => {
      api.setReadOnly(source.id, place.database!, true).then(async () => { await loadSources(); toast(`${database} is read-only now`); }, toastError);
    }} /></span>
  ));
  const dialect = schema?.dialect ?? "postgres";
  const scopes: Scopes = source && tab.scope ? { [source.id]: tab.scope } : {};
  const saveNow = () => (tab.savedId ? void save(tab.name) : setSaving(tab.name));
  const keys = window.desktop.platform === "darwin" ? "⌘" : "Ctrl+";
  return (
    <div className="flex h-full" onKeyDown={(e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "s") { e.preventDefault(); if (!tab.object && tab.sql.trim()) saveNow(); }
    }}>
      <div className="flex w-[280px] shrink-0 flex-col border-r">
        <Header part="left" line><div className="min-w-0 flex-1 [&>button]:max-w-full"><SourcePicker list={list} value={tab.source} onChange={(s) => { if (s === tab.source) return; move({ source: s, database: "", schema: "" }); patch(id, { savedId: undefined, savedSql: undefined, scope: undefined }); setStep(undefined); currentSource.set(s); }} /></div>
          {!known.length && badge}
        </Header>
        {known.length > 0 && <div className="flex h-9 shrink-0 items-center gap-1.5 border-b px-3">
          <Menu trigger={<button type="button" aria-label="Runs in" disabled={!!tab.object} title={`This tab runs in ${[database, schema?.schemas.length && source?.connector === "postgres" ? schema.defaultSchema : ""].filter(Boolean).join(", schema ")}`}
            className="flex h-6 min-w-0 items-center gap-1.5 rounded-md px-1.5 text-xs hover:bg-hover disabled:hover:bg-transparent"><Database className="size-3.5 shrink-0 text-muted" />
            <span className="truncate">{database}{source?.connector === "postgres" && schema && <span className="text-muted"> / {schema.defaultSchema}</span>}</span><ChevronDown className="size-3 shrink-0 text-muted" /></button>}
            groups={[{ heading: source?.connector === "postgres" ? `Schema in ${database}` : "", items: source?.connector === "postgres" ? names.map((s) => ({ label: s.name, note: !place.database && s.name === found!.defaultSchema ? "default" : undefined, checked: s.name === schema!.defaultSchema, onSelect: () => move({ ...place, schema: s.name === found!.defaultSchema ? "" : s.name }) })) : [] },
              { heading: "Database", items: [...(all ? [{ label: "All databases", note: "default", checked: !place.database, onSelect: () => move({ database: "", schema: "" }) }] : []), ...known.filter((d) => !d.system || system || d.own || d.name === place.database).sort((a, b) => Number(b.own) - Number(a.own)).map((d) => ({ label: d.name, note: d.own ? "default" : undefined, checked: d.name === database, onSelect: () => move({ database: d.own ? "" : d.name, schema: "" }) }))] }]} />
          {badge}
        </div>}
        {source ? <Panel source={source} place={place} version={version} catalog={catalog} onRefresh={() => load(source.id)} onOpen={openQuery} onObject={openObject}
          onUse={tab.object ? undefined : move} onNew={(p) => addTab(tab.source, "", p)}
          onInsert={(name, database, t) => {
            const s = treePlace(database).schema;
            // In MySQL, another database's table is reached by its database's name.
            const text = mongo ? name : t ? tableName(t, s.dialect === "mysql" && schema ? schema : s) : quoteName(name, s.dialect);
            if (tab.object) { addTab(tab.source, text, place); return; }
            const v = code.current!;
            v.dispatch(v.state.replaceSelection(text));
            v.focus();
          }}
          onTemplate={(kind, t, database) => { const { at, schema } = treePlace(database); put(template(kind, t, schema), { name: t.name, shows: undefined, ...at }); }}
          onShow={(t, database) => {
            const { at, schema } = treePlace(database);
            const sql = firstRows(t, schema);
            void execute(put(sql, { name: t.name, shows: { schema: t.schema, name: t.name, sql }, ...at }), sql);
          }} />
          : <p className="p-4 text-muted">The data source of this tab was removed. Choose another one above.</p>}
      </div>

      <div className="flex min-w-0 flex-1 flex-col">
        <Header part="right" line>
          <div role="tablist" aria-label="Open queries" className="-ml-1 flex min-w-0 items-center gap-0.5 overflow-x-auto [scrollbar-width:none]">
            {open.map((t) => (
              <div key={t.id} ref={t.id === id ? (el) => el?.scrollIntoView({ block: "nearest", inline: "nearest" }) : undefined} className={cx("group flex h-7 max-w-44 shrink-0 items-center rounded-lg", t.id === id ? "bg-active" : "hover:bg-hover")}>
                <button type="button" role="tab" aria-selected={t.id === id} onClick={() => tabs.set({ list: open, active: t.id })} onDoubleClick={() => !t.object && setSaving(t.name)}
                  onAuxClick={(e) => e.button === 1 && close(t)} className={cx("h-full min-w-0 truncate rounded-lg pl-2.5", t.id === id ? "font-medium" : "text-muted")}>
                  {t.name}{t.savedId && t.sql !== t.savedSql && <span aria-label="Not saved"> •</span>}
                </button>
                <button type="button" aria-label={`Close ${t.name}`} onClick={() => close(t)} className={cx("mx-1 grid size-5 shrink-0 place-items-center rounded text-muted hover:bg-active hover:text-ink", t.id !== id && "opacity-0 group-hover:opacity-100 focus-visible:opacity-100")}><X className="size-3" /></button>
              </div>
            ))}
          </div>
          <IconButton label="New query" icon={Plus} onClick={() => (source ? addTab(tab.source, "", place) : addTab(picked ?? tab.source))} />
          <Button small icon={MessageSquare} className="ml-auto" onClick={goToChat}>{from ? "Back to chat" : "Ask in chat"}</Button>
        </Header>

        {tab.object ? <div className="min-h-0 flex-1"><StructureView key={id} source={tab.source} object={tab.object} lang={lang} version={catalog} /></div> : <>
        <form className="flex min-h-11 shrink-0 flex-wrap items-center gap-2 border-b px-3 py-1" onSubmit={(e) => { e.preventDefault(); if (prompt.trim() && !elsewhere) void assist("write"); }}>
          <Sparkles className="size-4 shrink-0 text-accent" />
          <input value={prompt} onChange={(e) => setPrompt(e.target.value)} disabled={!hasAi || elsewhere} aria-label="Ask AI" maxLength={4000}
            placeholder={elsewhere ? `AI writes queries only for ${own ?? "the source's own database"}, in its default schema` : hasAi ? (tab.sql.trim() ? "Ask AI to change this query" : "Ask AI to write a query") : "Add an API key in Settings to let AI write queries"} className="h-8 min-w-0 flex-[1_1_8rem] bg-transparent outline-none select-text focus-visible:outline-none" />
          {hasAi && !elsewhere && source && several(source) && <SchemaChip sources={[source]} scopes={scopes} onClick={() => choose()} />}
          {prompt.trim() && !elsewhere && <Button small type="submit" disabled={busy}>{tab.sql.trim() ? "Change" : "Write"}</Button>}
          <div className="ml-auto flex items-center gap-2">
          <span className="h-4 border-l" />
          <Menu align="end" trigger={<Button small variant="ghost" disabled={busy || !tab.sql.trim()}>Explain<ChevronDown className="size-3" /></Button>} groups={[{ items: [
            { label: "Explain with AI", icon: Sparkles, disabled: !hasAi, onSelect: () => void assist("explain") },
            { label: "Query plan", icon: TextQuote, disabled: mongo || !source, onSelect: () => runNow(false, true) }] }]} />
          <Button small variant="ghost" icon={Save} disabled={!tab.sql.trim()} onClick={saveNow}>Save</Button>
          <Menu align="end" trigger={<button type="button" aria-label="More" className="grid size-7 shrink-0 place-items-center rounded-md text-muted hover:bg-hover hover:text-ink"><MoreHorizontal className="size-4" /></button>} groups={[
            { items: [{ label: "Format", icon: WandSparkles, disabled: mongo || !source || !tab.sql.trim(), onSelect: () => void format() },
              { label: "Find and replace", icon: Search, note: `${keys}F`, onSelect: () => setTimeout(() => code.current && openSearchPanel(code.current)) }] },
            { items: [{ label: "Open a .sql file…", icon: FolderOpen, onSelect: () => void openFile() }, { label: "Save as a .sql file…", icon: FileDown, disabled: !tab.sql.trim(), onSelect: () => void saveFile() }] }]} />
          {busy ? <Button small icon={Square} className="w-20" onClick={() => api.cancel(run.runId!).catch(() => {})}>Stop</Button> : <>
            <Button small variant="primary" icon={Play} className="w-20" title={`Runs the selection, or the statement at the cursor (${keys}Enter)`} disabled={!source || !tab.sql.trim()} onClick={() => runNow()}>Run</Button>
            {!mongo && <IconButton label={`Run all (${window.desktop.platform === "darwin" ? "⇧⌘" : "Ctrl+Shift+"}Enter)`} icon={FastForward} disabled={!source || !tab.sql.trim()} onClick={() => runNow(true)} />}</>}
          </div>
        </form>

        {step?.tab === id && source && several(source) && <div className="max-h-[60%] shrink-0 overflow-y-auto border-b bg-sunken px-3 pt-3">
          <SchemaStep key={id} at={`tab ${id}`} sources={[source]} was={scopes} start={tab.scope ? undefined : { [source.id]: [schema?.defaultSchema ?? ""] }} waiting={step.then && (step.then === "write" ? prompt : "Fix this query")} focus={focus}
            onCancel={() => setStep(undefined)} onUse={(now) => { const scope = now[source.id]; patch(id, { scope }); setStep(undefined); if (step.then && (step.then === "fix" || prompt.trim())) void assist(step.then, scope); }} />
        </div>}
        {tab.scope && source && step?.tab !== id && !elsewhere && !!look(source, tab.scope).added.length && <p role="status" className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-xs text-muted">
          <span>New in {source.name}, and not used by Ask AI in this tab: {inWords(look(source, tab.scope).added)}.</span><Button small onClick={() => choose()}>Change</Button></p>}
        <div className="flex min-h-0 flex-1 flex-col">
          <div style={{ height: `${height}%` }} className="flex shrink-0 flex-col">
            {run.note && (
              <div className="selectable flex max-h-[45%] items-start gap-2 overflow-y-auto border-b bg-accent-soft px-3 py-2">
                <WandSparkles className="mt-0.5 size-4 shrink-0 text-accent" />
                <p className="flex-1 whitespace-pre-wrap">{run.note.replace(/\*\*/g, "")}</p>
                <button type="button" aria-label="Close the note" onClick={() => setRun(id, { note: undefined })} className="text-muted hover:text-ink"><X className="size-4" /></button>
              </div>
            )}
            <div className="min-h-0 flex-1"><CodeEditor id={id} text={tab.sql} lang={lang} onChange={(sql) => patch(id, { sql })} onRun={() => runNow()} onRunAll={() => runNow(true)} onReady={(v) => { code.current = v; }} /></div>
          </div>
          <div role="separator" aria-label="Resize" aria-orientation="horizontal" onPointerDown={drag} className="group relative z-10 -my-1 h-2 shrink-0 cursor-row-resize">
            <span className="absolute inset-x-0 top-1 border-t transition-colors group-hover:border-accent" />
          </div>

          <section aria-label="Results" className="flex min-h-0 flex-1 flex-col">
            {busy ? <div className="flex h-9 shrink-0 items-center gap-3 border-b px-3 text-xs text-muted"><Spinner label={run.kind === "ai" ? "AI is working on it" : "Running"} /><Elapsed since={run.started!} /></div>
              : run.editing && tab.shows ? <RowEditor key={id} tab={id} source={tab.source} table={{ ...tab.shows, database: place.database }} maxRows={maxRows} send={send}
                onSaved={(structureChanged) => { setRun(id, { results: undefined }); setVersion((v) => v + 1); if (structureChanged) void load(tab.source, true); }}
                onDone={() => { forgetEdits(id); setRun(id, { editing: false }); if (!run.results) void execute(tab, tab.shows!.sql); }} />
                : run.error ? <div className="p-3"><ErrorNote error={run.error}>{hasAi && !elsewhere && !!tab.sql.trim() && <Button small icon={WandSparkles} onClick={() => assist("fix")}>Fix with AI</Button>}</ErrorNote></div>
                  : !shownResult ? <p className="grid h-full place-items-center text-faint">Run a query to see its rows.</p> : <>
                    {run.results!.length > 1 && <ResultTabs results={run.results!} active={run.active ?? 0} onChange={(active) => setRun(id, { active })} />}
                    <Result key={`${id}${run.started}${run.active}`} r={shownResult} name={tab.name} source={tab.source} runsIn={runsIn(place)} dialect={dialect} currency={source?.currency}
                      table={tab.shows && shownResult.sql === tab.shows.sql ? tableName(tab.shows, { dialect, defaultSchema: schema?.defaultSchema ?? "" }) : undefined}
                      onFix={hasAi && !elsewhere ? () => void assist("fix") : undefined}
                      onEditRows={!readOnly && tab.shows && shownResult.status === "ok" && shownResult.sql === tab.shows.sql ? () => setRun(id, { editing: true }) : undefined}>
                      <label className="flex shrink-0 items-center gap-1.5">Up to
                        <select value={maxRows} onChange={(e) => limit.set(Number(e.target.value))} className="rounded-md bg-transparent py-0.5 text-ink">
                          {LIMITS.map((n) => <option key={n} value={n}>{n.toLocaleString()} rows</option>)}
                        </select>
                      </label>
                    </Result>
                  </>}
          </section>
        </div>
        </>}
      </div>

      {dialog}
      {turningOff && source && <TurnOffReadOnly source={source} database={place.database!} shown={database} onClose={() => setTurningOff(false)} onDone={async () => { await loadSources(); toast("Read-only is off"); }} />}
      {closing && <Confirm title={`Close ${closing.name}?`} text="Your changes to its rows have not been saved to the database." action="Discard and close" onClose={() => setClosing(undefined)} onConfirm={() => close(closing, true)} />}

      <Dialog open={saving !== undefined} onClose={() => setSaving(undefined)} title={tab.savedId ? "Rename query" : "Save query"}
        footer={<><Button onClick={() => setSaving(undefined)}>Cancel</Button><Button variant="primary" disabled={!saving?.trim() || !tab.sql.trim()} onClick={() => save(saving!.trim())}>Save</Button></>}>
        <Field label="Name">{(fid) => <Input id={fid} autoFocus maxLength={120} value={saving ?? ""} onFocus={(e) => e.target.select()} onChange={(e) => setSaving(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && saving?.trim()) void save(saving.trim()); }} />}</Field>
      </Dialog>
    </div>
  );
}
