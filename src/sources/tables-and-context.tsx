// Which tables the AI uses and what they mean, in one place with one "Save changes".
import { RefreshCw, Sparkles, X } from "lucide-react";
import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { YamlEditor } from "@/editor/code";
import { api, ApiError, toError, type Changes, type DatasourceDetail, type Moved, type Schema, type TableInfo } from "@/lib/api";
import { ai, currentSource, leaveNow, leaving, setUnsaved, view as screen } from "@/lib/state";
import { Button, Checkbox, Confirm, ErrorNote, IconButton, Input, Segmented, Spinner } from "@/ui/primitives";
import { keyOf, problems as findProblems, progress, same, toContext, toDraft, withoutGone, type Context, type Draft, type Loaded, type TableText } from "./context";
import { AT_ONCE, describe as startDescribing, forgetJob, jobs, stopDescribing } from "./describing";
import { MeasuresAndRules } from "./measures";
import { MANY, MOST, nounOf } from "./table-picker";
import { TableRow, type Target } from "./table-row";

export type Part = "tables" | "measures" | "text";
/** What a saved connection or a refresh changed. It stays until the page is left or something is saved. */
export interface News { moved?: Moved | null; changes?: Changes }

const plural = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const names = (all: string[]) => (all.length > 6 ? `${all.slice(0, 6).join(", ")} and ${all.length - 6} more` : all.join(", "));

/** Empty: nothing is different. */
export function newsLines({ moved, changes }: News, noun: string): string[] {
  const lines: string[] = [];
  if (moved) {
    lines.push(`Connected to ${moved.database}. Its ${noun}s were read just now.`);
    if (moved.back) lines.push(`${plural(moved.back, noun)} and what was written about ${moved.back === 1 ? "it" : "them"} came back from the last time.`);
    if (moved.stayed) lines.push(`${plural(moved.stayed, noun)} ${moved.stayed === 1 ? "is" : "are"} ${noun === "collection" ? "there too with the same fields" : "in both databases with the same columns"}, so ${moved.stayed === 1 ? "it stays" : "they stay"} selected, with ${moved.stayed === 1 ? "its" : "their"} descriptions.`);
  }
  if (changes) {
    if (changes.new.length) lines.push(`New: ${names(changes.new)}.`);
    if (changes.gone.length) lines.push(`Gone: ${names(changes.gone)}.`);
    for (const c of changes.columns.slice(0, 6)) lines.push(`${c.table}: ${[c.new.length && `new column ${names(c.new)}`, c.gone.length && `no longer has ${names(c.gone)}`].filter(Boolean).join("; ")}.`);
    if (changes.columns.length > 6) lines.push(`${changes.columns.length - 6} more ${noun}s have other columns.`);
  }
  return lines;
}

interface Props { s: DatasourceDetail; done: (s: DatasourceDetail, text?: string) => void; refresh: () => void; refreshing: boolean; news?: News; onNews: (n?: News) => void; first: Part; /** Loaded files: what belongs to them, above the list. */ files?: ReactNode; /** The source is being added: the steps have the buttons, and save with this. */ saver?: Saver }
/** What a step has to save before the next one. Throws what is wrong. */
export type Saver = RefObject<{ data?: () => Promise<void>; answers?: () => Promise<void>; /** The tables are there. */ onRead: () => void }>;

export function TablesAndContext({ s, done, refresh, refreshing, news, onNews, first, files, saver }: Props) {
  const noun = nounOf(s.connector), hasAi = !!ai.use()?.defaultModel;
  const [schema, setSchema] = useState<Schema>();
  const [failed, setFailed] = useState<ApiError>();
  const [saved, setSaved] = useState<Loaded>();
  const [draft, setDraft] = useState<Draft>();
  const [text, setText] = useState("");
  const [part, setPart] = useState<Part>(first);
  const [error, setError] = useState<ApiError>();
  const [losing, setLosing] = useState<{ why: string; go: () => Promise<void> }>();
  const [busy, setBusy] = useState(false);
  const job = jobs.use()[s.id], describing = job?.state === "running", locked = busy || describing;

  const start = (l: Loaded) => { setSaved(l); setDraft(toDraft(l)); setText(l.text); setError(undefined); };
  const dirty = useMemo(() => !!saved && !!draft && (part === "text" ? text !== saved.text : draft.from !== saved.text || !same(toContext(draft), saved.context)), [saved, draft, text, part]);
  const now = useRef({ dirty });
  now.current = { dirty };
  useEffect(() => {
    Promise.all([api.schema(s.id), api.context(s.id)]).then(([live, l]) => {
      setSchema(live); setFailed(undefined); saver?.current.onRead();
      if (now.current.dirty) return; // saving finds out that it changed
      start(l);
      // A new source with few tables starts with all. With many the person picks, because the AI reads a description of each.
      if (saver && !Object.keys(l.context.tables).length && live.tables.length <= MANY) setDraft({ ...toDraft(l), context: { ...l.context, tables: Object.fromEntries(live.tables.map((t) => [keyOf(t, live.defaultSchema), l.kept[keyOf(t, live.defaultSchema)] ?? {}])) } });
    }, (e) => setFailed(toError(e)));
  }, [s.id, s.updatedAt]);
  useEffect(() => {
    setUnsaved(dirty ? () => saved && start(saved) : null);
    return () => setUnsaved(null);
  }, [dirty, saved]);

  const failure = useRef<ApiError>(null);
  if (saver) saver.current.data = async () => { throw failed ?? new ApiError(`The ${noun}s are still being read.`); };
  const wrong = useMemo(() => (draft && schema ? findProblems(draft, schema) : []), [draft, schema]);
  if (failed) return <div className="space-y-5">{files}<ErrorNote error={failed}>{!files && <Button small busy={refreshing} onClick={refresh}>Refresh</Button>}</ErrorNote></div>;
  if (!schema || !draft || !saved) return <Spinner label={`Reading the ${noun}s`} />;

  const change = (f: (d: Draft) => Draft) => { setError(undefined); setDraft((d) => d && f(d)); };
  /** Runs it; a question from the engine becomes a dialog, and anything else the error below. */
  const attempt = async (go: (lose: boolean) => Promise<void>, lose = false) => {
    setBusy(true); setError(undefined);
    try { await go(lose); return true; } catch (e) {
      const x = failure.current = toError(e);
      if (x.code === "LOSES_COMMENTS" && !lose) setLosing({ why: x.message, go: async () => { await attempt(go, true); } });
      else setError(x);
      return false;
    } finally { setBusy(false); }
  };
  const save = async (over = saved.text) => {
    let context: Context | undefined;
    const ok = await attempt(async (lose) => {
      const next = await api.saveContext(s.id, part === "text" ? { saved: over, base: text } : { saved: over, base: draft.from, context: toContext(draft), lose });
      const l = await api.context(s.id);
      start(l); context = l.context;
      onNews(undefined);
      if (!describing) forgetJob(s.id);
      done(next, "Changes saved");
      setUnsaved(null);
      if (leaving.get()) leaveNow(); // they were asked while it was being saved
    });
    return ok ? context : undefined;
  };
  const go = (to: Part) => {
    if (to === part || locked) return;
    void attempt(async (lose) => {
      if (part === "text" && text !== draft.from) setDraft(toDraft(await api.contextFromText(s.id, text)));
      if (to === "text") {
        const context = toContext(draft);
        const as = same(context, toContext(toDraft({ text: "", context: saved.context }))) && draft.from === saved.text ? draft.from : (await api.contextAsText(s.id, draft.from, context, lose)).text;
        setText(as); setDraft((d) => d && { ...toDraft({ text: as, context }) });
      }
      setPart(to);
    });
  };
  /** Saves first: the AI fills in what is empty in the saved text. */
  const describe = async (only?: string) => {
    const context = dirty ? await save() : saved.context;
    if (context) void startDescribing(s.id, s.name, only ? [only] : undescribed(context));
  };

  const selected = Object.keys(draft.context.tables).length;
  const blocked = part !== "text" && (wrong[0]?.text ?? (selected > MOST ? `Select at most ${MOST} ${noun}s.` : !selected ? `Questions need at least one ${noun}.` : undefined));
  if (saver) saver.current.data = async () => {
    if (blocked) throw new ApiError(blocked);
    if (dirty) { if (!(await save())) throw failure.current!; } else if (!Object.keys(saved.context.tables).length) throw new ApiError(`Questions need at least one ${noun}.`);
  };
  return (
    <div className="space-y-5">
      <div className="flex items-center gap-3">
        <Segmented label="Part" value={part} onChange={go} options={[{ value: "tables", label: noun === "table" ? "Tables" : "Collections" }, { value: "measures", label: "Measures and rules" }, { value: "text", label: "Edit as text" }]} />
        {!files && part === "tables" && <div className="ml-auto flex items-center gap-2.5">
          {s.lastSyncedAt && <span className="truncate text-xs text-muted">Last read {new Date(s.lastSyncedAt).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</span>}
          <Button small icon={RefreshCw} busy={refreshing} disabled={locked} title={`Read the list of ${noun}s from the database again`} onClick={refresh}>Refresh</Button>
        </div>}
      </div>
      {part === "tables" && <TablesPart {...{ s, schema, saved, draft, change, locked, dirty, noun, hasAi, wrong, news, onNews, describe, files, keep: saver && (() => saver.current.data!()) }} onRead={(t) => setSchema((x) => x && { ...x, tables: x.tables.map((o) => (o.id === t.id ? t : o)) })} />}
      {part !== "tables" && describing && <Spinner label={`AI is describing your ${noun}s. You can change this afterwards.`} />}
      {part === "measures" && <MeasuresAndRules id={s.id} d={draft} busy={locked} problems={wrong} onChange={change} />}
      {part === "text" && !describing && <>
        <p className="text-muted">Everything about this data source as one text (YAML), to copy or to change many things at once. A column that is not listed is kept from the AI.</p>
        <YamlEditor key={saved.text} value={text} onChange={(t) => { setError(undefined); setText(t); }} />
      </>}
      {(saver ? error?.code === "CONFLICT" : dirty || error) && <div className="sticky bottom-4 z-10 space-y-2.5 rounded-xl border bg-panel p-3 shadow-pop">
        {error && <ErrorNote error={error}>{error.code === "CONFLICT" && <div className="flex gap-2">
          <Button small onClick={() => attempt(async () => start(await api.context(s.id)))}>Load the newer one</Button>
          <Button small variant="danger" onClick={() => attempt(async () => { const { text: newer } = await api.context(s.id); await save(newer); })}>Replace it with mine</Button>
        </div>}</ErrorNote>}
        {dirty && !saver && <div className="flex items-center gap-3">
          <p role="status" className={`min-w-0 flex-1 ${blocked ? "text-bad" : "text-warn"}`}>{blocked || "Not saved yet. Questions use your changes after you save."}</p>
          <Button disabled={locked} onClick={() => start(saved)}>Discard</Button>
          <Button variant="primary" busy={busy} disabled={!!blocked || describing} onClick={() => save()}>Save changes</Button>
        </div>}
      </div>}
      {losing && <Confirm title="Lose your comments?" text={losing.why} action="Go on without them" onClose={() => setLosing(undefined)} onConfirm={losing.go} />}
    </div>
  );
}

/** As the engine counts it, in a saved context. */
const undescribed = (c: Context) => Object.entries(c.tables).filter(([, t]) => [t, ...Object.values(t?.columns ?? {}).filter((x) => !x?.pii || x.pii === "none" || x.pii === "mask")].some((x) => !String(x?.description ?? "").trim())).map(([k]) => k);

interface PartProps {
  s: DatasourceDetail; schema: Schema; saved: Loaded; draft: Draft; change: (f: (d: Draft) => Draft) => void; locked: boolean; dirty: boolean; noun: string; hasAi: boolean;
  wrong: ReturnType<typeof findProblems>; news?: News; onNews: (n?: News) => void; /** A collection got its fields. */ onRead: (t: TableInfo) => void; describe: (only?: string) => void; files?: ReactNode; /** While the source is being added: saves this step. */ keep?: () => Promise<void>;
}

function TablesPart(p: PartProps) {
  const { schema, saved, draft, change, locked, dirty, noun, wrong } = p;
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<string>();
  const [asking, setAsking] = useState<string[]>();
  const list = useRef<HTMLUListElement>(null);
  const aside = useRef(new Map<string, TableText | null>()); // what was typed about a table that was unselected before saving
  const moved = useRef<{ key: string; near: Element | null; top: number } | null>(null);
  const tables = draft.context.tables;

  const all = useMemo(() => {
    const live = schema.tables.map((t) => ({ key: keyOf(t, schema.defaultSchema), t: t as typeof t | undefined }));
    const there = new Set(live.map((x) => x.key));
    return { live, gone: Object.keys(tables).filter((k) => !there.has(k)).map((key) => ({ key, t: undefined })) };
  }, [schema, tables]);
  const manySchemas = useMemo(() => new Set(schema.tables.map((t) => t.schema)).size > 1, [schema]);
  // Many collections: only their names were read. Those that are selected get their fields one after the other.
  const missing = useRef(new Set<string>());
  const [unread, setUnread] = useState<ApiError>();
  useEffect(() => { missing.current.clear(); }, [p.s.updatedAt]);
  const next = all.live.find((x) => x.t!.read === false && Object.hasOwn(tables, x.key) && !missing.current.has(x.t!.id))?.t!.id;
  useEffect(() => {
    if (!next) return;
    let here = true;
    api.fields(p.s.id, next).then((t) => { if (here) { setUnread(undefined); p.onRead(t); } }, (e) => { if (here) { missing.current.add(next); setUnread(toError(e)); } });
    return () => { here = false; };
  }, [next, p.s.id]);
  const targets: Target[] = useMemo(() => all.live.filter((x) => Object.hasOwn(tables, x.key)).map((x) => ({ table: x.key, columns: x.t!.columns.map((c) => c.name).filter((c) => !c.includes(".")) /* the engine reads table.column */ })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [all.live, Object.keys(tables).join("\n")]);
  const isFresh = (key: string) => !Object.hasOwn(saved.context.tables, key) && !Object.hasOwn(saved.kept, key);
  const needing = useMemo(() => all.live.filter((x) => Object.hasOwn(tables, x.key) && progress(x.t, tables[x.key], isFresh(x.key)).needs).length, [all, tables, saved]);
  const byTable = useMemo(() => Map.groupBy(wrong.filter((w) => w.table), (w) => w.table!), [wrong]);
  const news = useMemo(() => new Set(p.news?.changes?.new), [p.news]);

  const find = q.trim().toLowerCase();
  const shown = [...all.gone, ...all.live].filter((x) => (x.t?.id ?? x.key).toLowerCase().includes(find));
  const on = shown.filter((x) => Object.hasOwn(tables, x.key)), off = shown.filter((x) => !Object.hasOwn(tables, x.key));

  const put = useCallback((keys: string[], select: boolean) => change((d) => {
    const next = { ...d.context.tables };
    for (const k of keys) {
      if (!select) { aside.current.set(k, next[k]); delete next[k]; } else if (!Object.hasOwn(next, k)) next[k] = aside.current.get(k) ?? saved.kept[k] ?? saved.context.tables[k] ?? {};
    }
    return { ...d, context: { ...d.context, tables: next } };
  }), [saved]);
  const select = useCallback((key: string, yes: boolean) => {
    const row = list.current?.querySelector(`[data-table="${CSS.escape(key)}"]`), near = row?.nextElementSibling ?? row?.previousElementSibling ?? null;
    moved.current = { key, near, top: near?.getBoundingClientRect().top ?? 0 };
    put([key], yes);
    setOpen((o) => (yes ? key : o === key ? undefined : o));
  }, [put]);
  const toggle = useCallback((key: string) => setOpen((o) => (o === key ? undefined : key)), []);
  const edit = useCallback((key: string, f: (t: TableText) => TableText) => change((d) => ({ ...d, context: { ...d.context, tables: { ...d.context.tables, [key]: f(d.context.tables[key] ?? {}) } } })), []);
  const describeRef = useRef(p.describe);
  describeRef.current = p.describe;
  const describeOne = useCallback((key: string) => describeRef.current(key), []);

  // A table that was just ticked goes to the other group. The focus goes with it. In a long list the page stays where
  // it is, so that the next table can be ticked; else the opened table comes into view.
  useLayoutEffect(() => {
    const m = moved.current, row = m && list.current?.querySelector(`[data-table="${CSS.escape(m.key)}"]`);
    if (!m) return;
    moved.current = null;
    const byKeys = "tabbing" in document.documentElement.dataset;
    row?.querySelector("input")?.focus({ preventScroll: true });
    if (!row) return;
    if (byKeys || shown.length <= 12) { row.scrollIntoView({ block: "nearest" }); return; }
    let page = list.current!.parentElement;
    while (page && getComputedStyle(page).overflowY !== "auto") page = page.parentElement;
    if (page && m.near?.isConnected) page.scrollTop += m.near.getBoundingClientRect().top - m.top;
  }, [tables]);

  const together = (some: typeof shown, name: string, on: boolean) => <li className="border-t bg-sunken px-3 py-1 text-xs font-medium"><Checkbox label={`All of ${name}, ${on ? "selected" : "not selected"}`} checked={on} disabled={locked} onChange={() => choose(some.filter((x) => x.t?.schema === name).map((x) => x.key), !on)}>{name}</Checkbox></li>;
  const rows = (some: typeof shown, on: boolean) => some.map(({ key, t }, i) => <Fragment key={key}>
    {noun === "collection" && manySchemas && t && t.schema !== some[i - 1]?.t?.schema && together(some, t.schema, on)}
    <TableRow name={key} info={t} spec={Object.hasOwn(tables, key) ? tables[key] : undefined} kept={aside.current.get(key) ?? saved.kept[key] ?? saved.context.tables[key]} fresh={isFresh(key)} open={open === key} busy={locked}
      isNew={!!t && news.has(t.id)} noun={noun} showSchema={manySchemas} problems={byTable.get(key)} targets={open === key ? targets : NONE} describeLabel={`${dirty ? "Save and describe" : "Describe"} this ${noun} with AI`}
      onSelect={select} onOpen={toggle} onChange={edit} onDescribe={describeOne} />
  </Fragment>);
  const selectAll = (yes: boolean) => choose(shown.filter((x) => x.t || !yes).map((x) => x.key), yes);
  function choose(keys: string[], yes: boolean) {
    const total = new Set([...Object.keys(tables), ...keys]).size;
    setOpen(undefined);
    if (yes && total > MANY) setAsking(keys);
    else put(keys, yes);
  }
  const count = Object.keys(tables).length;
  return (
    <>
      <NextStep {...p} selected={count} needing={needing} onDescribe={() => p.describe()} onRemoveGone={() => change((d) => withoutGone(d, schema))} />
      {p.files}
      {unread && <ErrorNote error={unread} />}
      <div className="overflow-clip rounded-xl border">
        <div className="sticky top-0 z-[5] flex items-center gap-3 bg-sunken px-3 py-2">
          <Checkbox label={`All ${noun}s`} disabled={locked} checked={!!shown.length && !off.length} some={!!on.length} onChange={selectAll} />
          <Input type="search" aria-label={`Find a ${noun}`} placeholder={`Find a ${noun}`} value={q} onChange={(e) => setQ(e.target.value)} className="h-7! max-w-64" />
          <span className="ml-auto text-xs text-muted tabular-nums">{targets.length} of {schema.tables.length} selected</span>
        </div>
        <ul ref={list} aria-label={noun === "table" ? "Tables" : "Collections"}>
          {!!on.length && <li key=" on" className="border-t bg-sunken px-3 py-1.5 text-xs font-medium text-muted">Selected: the AI uses only these</li>}
          {rows(on, true)}
          {!!off.length && <li key=" off" className="border-t bg-sunken px-3 py-1.5 text-xs font-medium text-muted">Not selected: only the SQL Editor uses these</li>}
          {rows(off, false)}
          {!shown.length && <li key=" none" className="border-t px-3 py-2 text-muted">{schema.tables.length ? `No ${noun} matches.` : `This login sees no ${noun}s.`}</li>}
        </ul>
      </div>
      {asking && <Confirm title={`Select ${asking.length} ${noun}s?`} action={`Select ${asking.length} ${noun}s`} onClose={() => setAsking(undefined)} onConfirm={() => put(asking, true)}
        text={`The AI gets a description of the selected ${noun}s with your questions. With only the ones you need, answers are better, faster and cheaper.`} />}
    </>
  );
}
const NONE: Target[] = [];

/** One box that always says what to do next. What just happened is said here too. */
function NextStep({ s, noun, selected, needing, dirty, locked, hasAi, wrong, news, onNews, onDescribe, onRemoveGone, keep }: PartProps & { selected: number; needing: number; onDescribe: () => void; onRemoveGone: () => void }) {
  const aiSettings = async () => { await keep?.().catch(() => {}); screen.set({ name: "settings", tab: "ai" }); }; // what could not be saved is asked about
  const job = jobs.use()[s.id], requests = Math.ceil(needing / AT_ONCE);
  const box = (lines: ReactNode, button?: ReactNode, close?: () => void) => (
    <div role="status" aria-label="Next step" className="flex items-center gap-4 rounded-xl bg-accent-soft px-4 py-3">
      <div className="selectable max-h-48 min-w-0 flex-1 space-y-1 overflow-y-auto wrap-anywhere">{lines}</div>
      {button}{close && <IconButton label="Close" icon={X} onClick={close} className="self-start" />}
    </div>
  );
  if (job?.state === "running") {
    const many = job.tables.length > AT_ONCE;
    return box(<Spinner label={`AI is describing ${job.tables.length === 1 ? job.tables[0] : many ? `${noun}s ${job.asked + 1} to ${Math.min(job.asked + AT_ONCE, job.tables.length)} of ${job.tables.length}` : `your ${noun}s`}. This can take a minute. You can leave this page.`} />, <Button small onClick={() => stopDescribing(s.id)}>Cancel</Button>);
  }
  const added = job?.result?.described ?? [];
  const said = [
    ...(news ? newsLines(news, noun) : []),
    ...(added.length ? [`The AI described ${names(added.map((d) => d.table))}. It is saved. Read it and correct what is wrong: text that was there before did not change.`] : []),
    ...(job?.state === "stopped" ? [added.length ? "Then you stopped it." : "Stopped. Nothing was changed."] : []),
    ...(job?.state === "done" && !added.length ? ["The AI had nothing to add. You can write the missing descriptions yourself."] : []),
  ].map((l) => <p key={l}>{l}</p>);
  const close = said.length ? () => { onNews(undefined); forgetJob(s.id); } : undefined;
  const gone = wrong.filter((w) => w.table);
  const step = (text: string, button?: ReactNode) => box(<>{said}<p className={said.length ? "font-medium" : undefined}>{text}</p></>, button, close);
  const describe = (label: string) => <Button variant="primary" icon={Sparkles} disabled={locked || gone.length > 0} onClick={onDescribe}>{label}</Button>;

  if (job?.state === "failed") {
    const setup = job.error!.code === "LLM_NOT_SET_UP" || job.error!.code === "MODEL_GONE";
    return <div className="space-y-2">{!!said.length && box(said)}<ErrorNote error={job.error!}><div className="flex shrink-0 items-center gap-2">
      {!!needing && <Button small icon={Sparkles} disabled={locked} onClick={onDescribe}>Try again</Button>}{setup && <Button small onClick={aiSettings}>AI settings</Button>}
      <IconButton label="Close" icon={X} onClick={() => forgetJob(s.id)} /></div></ErrorNote></div>;
  }
  if (gone.length) return step(`${gone.slice(0, 3).map((w) => w.text).join(" ")}${gone.length > 3 ? ` And ${gone.length - 3} more.` : ""} Remove this from the selection, then save.`, <Button variant="primary" disabled={locked} onClick={onRemoveGone}>Remove</Button>);
  if (!selected) return step(`Select the ${noun}s you want to ask about. Questions need at least one ${noun}.`);
  if (needing) {
    return step(`${selected === 1 ? `The selected ${noun} needs` : `${needing} of ${selected} selected ${noun}s ${needing === 1 ? "needs" : "need"}`} a description. Answers are better when the AI knows what your data means. ${hasAi ? `This uses ${plural(requests, "AI request")}.` : `Click a ${noun} to write it, or set up an AI model that does.${keep ? ` You can also go on without it, and do this later in the settings of ${s.name}.` : ""}`}`,
      hasAi ? describe(dirty ? "Save and describe with AI" : "Describe with AI") : <Button onClick={aiSettings}>AI settings</Button>);
  }
  if (keep) return step(`All selected ${noun}s are described.`);
  return step(`All selected ${noun}s are described. You can ask your ${s.queries7d ? "next" : "first"} question now.`, <Button variant="primary" onClick={() => { currentSource.set(s.id); screen.set({ name: "ask", chat: null }); }}>New question</Button>);
}
