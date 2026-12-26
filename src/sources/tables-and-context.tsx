// Which tables the AI uses and what they mean, in one place with one "Save changes".
import { ChevronRight, RefreshCw, Sparkles, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from "react";
import { YamlEditor } from "@/editor/code";
import { api, ApiError, toError, type Changes, type DatasourceDetail, type Moved, type Schema, type TableInfo } from "@/lib/api";
import { several } from "@/ask/scope";
import { ai, currentSource, leaveNow, leaving, setUnsaved, view as screen } from "@/lib/state";
import { Button, Checkbox, cx, Confirm, ErrorNote, IconButton, Input, Segmented, Spinner } from "@/ui/primitives";
import { inOrder, keyOf, exampleTerm, likelyLinks, problems as findProblems, progress, same, startBranches, termCount, toContext, toDraft, withoutGone, type Branches, type Context, type Draft, type Loaded, type TableText } from "./context";
import { AT_ONCE, describe as startDescribing, forgetJob, jobs, stopDescribing } from "./describing";
import { suggest, suggestions, termsSeen } from "./suggesting";
import { MANY, MOST, nounOf } from "./table-picker";
import { TableRow, type Target } from "./table-row";
import { BusinessTerms, withNewTerm } from "./terms";

export type Part = "tables" | "terms" | "text";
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
export type Saver = RefObject<{ data?: () => Promise<void>; answers?: () => Promise<void>; /** Loads the files that were chosen. False: the person is asked something first. */ files?: () => Promise<boolean>; /** The tables are there. */ onRead: () => void }>;

export function TablesAndContext({ s, done, refresh, refreshing, news, onNews, first, files, saver }: Props) {
  const noun = nounOf(s.connector), hasAi = !!ai.use()?.defaultModel;
  const [schema, setSchema] = useState<Schema>();
  const [failed, setFailed] = useState<ApiError>();
  const [saved, setSaved] = useState<Loaded>();
  const [draft, setDraft] = useState<Draft>();
  const [text, setText] = useState("");
  const [part, setPart] = useState<Part>(first);
  const [branches, setBranches] = useState<Branches>();
  const [error, setError] = useState<ApiError>();
  const [losing, setLosing] = useState<{ why: string; go: () => Promise<void> }>();
  const [busy, setBusy] = useState(false);
  const job = jobs.use()[s.id], describing = job?.state === "running", locked = busy || describing;
  const [guide, setGuide] = useState(() => !termsSeen.get()[s.id]), [picking, setPicking] = useState(false);

  const start = (l: Loaded) => { setSaved(l); setDraft(toDraft(l)); setText(l.text); setError(undefined); };
  const dirty = useMemo(() => !!saved && !!draft && (part === "text" ? text !== saved.text : draft.from !== saved.text || !same(toContext(draft), saved.context)), [saved, draft, text, part]);
  const now = useRef({ dirty });
  now.current = { dirty };
  useEffect(() => {
    Promise.all([api.schema(s.id), api.context(s.id)]).then(([live, l]) => {
      setSchema(live); setFailed(undefined); saver?.current.onRead();
      if (now.current.dirty) return; // saving finds out that it changed
      start(l);
      const whole = !!saver && !Object.keys(l.context.tables).length && live.tables.length <= MANY;
      setBranches((was) => was ?? startBranches(live.tables, (t) => whole || Object.hasOwn(l.context.tables, keyOf(t, live.defaultSchema))));
      // A new source with few tables starts with all. With many the person picks, because the AI reads a description of each.
      if (whole) setDraft({ ...toDraft(l), context: { ...l.context, tables: Object.fromEntries(live.tables.map((t) => [keyOf(t, live.defaultSchema), l.kept[keyOf(t, live.defaultSchema)] ?? {}])) } });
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
  if (!schema || !draft || !saved || !branches) return <Spinner label={`Reading the ${noun}s`} />;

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

  const suggestTerms = async (schemas: string[]) => { if (!dirty || (await save())) void suggest(s.id, schemas); };
  const terms: Guide = {
    open: guide && !draft.metrics.length, example: () => exampleTerm(schema, draft.context),
    add: () => { change(withNewTerm); go("terms"); }, look: () => go("terms"),
    suggest: () => { go("terms"); if (several(s)) setPicking(true); else if (suggestions.get()[s.id]?.state !== "running") void suggestTerms([]); },
    skip: () => { termsSeen.set((all) => ({ ...all, [s.id]: true })); setGuide(false); },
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
        <Segmented label="Part" value={part} onChange={go} options={[{ value: "tables", label: noun === "table" ? "Tables" : "Collections" }, { value: "terms", label: `Business terms (${termCount(draft)})` }, { value: "text", label: "Edit as text" }]} />
        {!files && part === "tables" && <div className="ml-auto flex items-center gap-2.5">
          {s.lastSyncedAt && <span className="truncate text-xs text-muted">Last read {new Date(s.lastSyncedAt).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</span>}
          <Button small icon={RefreshCw} busy={refreshing} disabled={locked} title={`Read the list of ${noun}s from the database again`} onClick={refresh}>Refresh</Button>
        </div>}
      </div>
      {part === "tables" && <TablesPart {...{ s, schema, saved, draft, change, branches, setBranches, locked, dirty, noun, hasAi, wrong, news, onNews, describe, files, terms, keep: saver && (() => saver.current.data!()) }} onRead={(t) => setSchema((x) => x && { ...x, tables: x.tables.map((o) => (o.id === t.id ? t : o)) })} />}
      {part !== "tables" && describing && <Spinner label={`AI is describing your ${noun}s. You can change this afterwards.`} />}
      {part === "terms" && <BusinessTerms s={s} d={draft} busy={locked} problems={wrong} suggesting={{ picking, setPicking, start: suggestTerms, dirty }} onChange={change} />}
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

/** The way from the tables to the business terms. open: there are none yet, and the person did not skip it. */
interface Guide { open: boolean; example: () => string; add: () => void; look: () => void; suggest: () => void; skip: () => void }

interface PartProps {
  s: DatasourceDetail; schema: Schema; branches: Branches; setBranches: (b: Branches) => void; saved: Loaded; draft: Draft; change: (f: (d: Draft) => Draft) => void; locked: boolean; dirty: boolean; noun: string; hasAi: boolean;
  wrong: ReturnType<typeof findProblems>; news?: News; onNews: (n?: News) => void; /** A collection got its fields. */ onRead: (t: TableInfo) => void; describe: (only?: string) => void; files?: ReactNode; terms: Guide; /** While the source is being added: saves this step. */ keep?: () => Promise<void>;
}

function TablesPart(p: PartProps) {
  const { schema, saved, draft, change, locked, dirty, noun, wrong, branches } = p;
  const [q, setQ] = useState("");
  const [only, setOnly] = useState<"all" | "selected" | "missing">(() => { const v = screen.get(); return v.name === "sources" && v.missing ? "missing" : "all"; });
  const [refused, setRefused] = useState<string[]>([]); // suggested links that the person closed
  const [meanwhile, setMeanwhile] = useState<Record<string, boolean>>({}); // opened and closed while searching: afterwards it is as before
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
  const tree = p.s.connector !== "files";
  const schemas = useMemo(() => { const by = Map.groupBy(all.live, (x) => x.t!.schema); return new Map(inOrder(by.keys(), branches).map((name) => [name, by.get(name)!])); }, [all.live, branches.first]);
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

  // Those without a description when the filter was chosen or something was saved: a table does not go while it is being described.
  const lacking = useMemo(() => new Set(only === "missing" ? all.live.filter((x) => Object.hasOwn(tables, x.key) && progress(x.t, tables[x.key], isFresh(x.key)).needs).map((x) => x.key) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [only, saved]);
  const links = useMemo(() => (p.s.connector === "mongodb" ? [] : likelyLinks(schema, draft.context, isFresh)).filter((l) => !refused.includes(`${l.table}.${l.column}`)), [schema, draft.context, refused]);

  const find = q.trim().toLowerCase();
  const shown = [...all.gone, ...all.live].filter((x) => (x.t?.id ?? x.key).toLowerCase().includes(find) && (only === "all" || (only === "missing" ? lacking.has(x.key) : Object.hasOwn(tables, x.key))));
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
    (row ?? m.near)?.querySelector("input")?.focus({ preventScroll: true }); // unticked among the selected ones, it is no longer there
    if (!row) return;
    if (byKeys || list.current!.querySelectorAll("[data-line]").length <= 12) { row.scrollIntoView({ block: "nearest" }); return; }
    let page = list.current!.parentElement;
    while (page && getComputedStyle(page).overflowY !== "auto") page = page.parentElement;
    if (page && m.near?.isConnected) page.scrollTop += m.near.getBoundingClientRect().top - m.top;
  }, [tables]);

  const rows = (some: typeof shown) => some.map(({ key, t }) => (
    <TableRow key={key} name={key} info={t} spec={Object.hasOwn(tables, key) ? tables[key] : undefined} kept={aside.current.get(key) ?? saved.kept[key] ?? saved.context.tables[key]} fresh={isFresh(key)} open={open === key} busy={locked}
      isNew={!!t && news.has(t.id)} noun={noun} tree={tree} problems={byTable.get(key)} targets={open === key ? targets : NONE} describeLabel={`${dirty ? "Save and describe" : "Describe"} this ${noun} with AI`}
      onSelect={select} onOpen={toggle} onChange={edit} onDescribe={describeOne} />));

  // The tree: a schema (MySQL and MongoDB: a database), and in it its tables, the selected ones first.
  const narrow = !!find || only !== "all";
  const hits = Map.groupBy(tree ? [...on, ...off].filter((x) => x.t) : [], (x) => x.t!.schema);
  let drawn = 0;
  const nodes = [...schemas].filter(([name]) => hits.has(name)).map(([name, whole]) => {
    const some = hits.get(name)!, isOpen = narrow ? meanwhile[name] ?? drawn < AT_FIRST : branches.open.has(name);
    if (isOpen) drawn += some.length;
    return { name, whole, some, isOpen };
  });
  const setNodes = (names: string[], yes: boolean) => {
    if (narrow) return setMeanwhile((m) => ({ ...m, ...Object.fromEntries(names.map((n) => [n, yes])) }));
    const next = new Set(branches.open);
    for (const n of names) if (yes) next.add(n); else next.delete(n);
    p.setBranches({ ...branches, open: next });
  };
  const anyClosed = nodes.some((n) => !n.isOpen);
  const node = ({ name, whole, some, isOpen }: (typeof nodes)[number]) => {
    const ticked = some.filter((x) => Object.hasOwn(tables, x.key)).length, chosen = narrow ? whole.filter((x) => Object.hasOwn(tables, x.key)).length : ticked, fresh = whole.filter((x) => news.has(x.t!.id)).length;
    return (
      <li key={`schema ${name}`} role="treeitem" aria-level={1} aria-expanded={isOpen} aria-label={name} className="border-t">
        <div data-line className="sticky top-11 z-[4] scroll-mt-11 scroll-mb-28 bg-sunken"><div className="flex items-stretch hover:bg-hover">
          <div className="py-1.5 pl-3"><Checkbox label={!narrow ? `All of ${name}` : `The ${find ? "matches" : "selected ones"} in ${name}`} checked={ticked === some.length} some={ticked > 0} disabled={locked} onChange={(yes) => choose(some.map((x) => x.key), yes)} /></div>
          <button type="button" aria-expanded={isOpen} title={name} onClick={() => setNodes([name], !isOpen)} className="flex min-w-0 flex-1 items-center gap-1.5 py-1.5 pr-3 pl-2 text-left">
            <ChevronRight className={cx("size-4 shrink-0 text-muted transition-transform", isOpen && "rotate-90")} />
            <span className="min-w-0 flex-1 truncate font-semibold">{name}</span>
            <span className="shrink-0 text-xs text-muted tabular-nums">{fresh > 0 && <span className="font-medium text-accent">{fresh} new, </span>}{find ? `${some.length.toLocaleString()} of ${whole.length.toLocaleString()} match` : `${chosen.toLocaleString()} of ${whole.length.toLocaleString()} selected`}</span>
          </button>
        </div></div>
        {isOpen && <ul role="group" aria-label={name}>{rows(some)}</ul>}
      </li>
    );
  };
  /** As in every tree: up and down, right opens, left closes, Enter opens and closes, Space ticks. Fields keep their keys. */
  const keys = (e: KeyboardEvent) => {
    const from = e.target as HTMLElement, line = from.closest("[data-line]");
    if (!line || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    const lines = [...list.current!.querySelectorAll("[data-line]")], i = lines.indexOf(line), knob = line.querySelector<HTMLElement>("button[aria-expanded]"), isOpen = knob?.ariaExpanded;
    const to = (l?: Element | null) => { document.documentElement.dataset.tabbing = ""; l?.querySelector<HTMLElement>("input:enabled, button")?.focus({ preventScroll: true }); l?.scrollIntoView({ block: "nearest" }); };
    const act: Record<string, (() => void) | undefined> = {
      ArrowDown: () => to(lines[i + 1]), ArrowUp: () => to(lines[i - 1]), Home: () => to(lines[0]), End: () => to(lines.at(-1)),
      ArrowRight: () => (isOpen === "false" ? knob!.click() : line.parentElement!.ariaLevel === "1" && to(lines[i + 1])),
      ArrowLeft: () => (isOpen === "true" ? knob!.click() : to(line.closest("[role=group]")?.parentElement?.querySelector("[data-line]"))),
      Enter: from instanceof HTMLInputElement ? () => knob?.click() : undefined,
    };
    if (act[e.key]) { e.preventDefault(); act[e.key]!(); }
  };
  const selectAll = (yes: boolean) => choose(shown.filter((x) => x.t || !yes).map((x) => x.key), yes);
  function choose(keys: string[], yes: boolean) {
    const total = new Set([...Object.keys(tables), ...keys]).size;
    setOpen(undefined);
    if (yes && total > MANY) setAsking(keys);
    else put(keys, yes);
  }
  const count = Object.keys(tables).length;
  const kind = ["mysql", "mariadb", "mongodb"].includes(p.s.connector) ? "database" : "schema";
  return (
    <>
      <NextStep {...p} selected={count} needing={needing} onDescribe={() => p.describe()} onRemoveGone={() => change((d) => withoutGone(d, schema))} />
      {p.files}
      {unread && <ErrorNote error={unread} />}
      {!!links.length && <section aria-label="Suggested links" className="rounded-xl border px-4 py-3">
        <h3 className="font-medium">Do these columns belong together?</h3>
        <p className="mb-2 text-xs text-muted">Link two columns if they hold the same thing. Then a question can use both {kind}s. The app looked only at their names and types.</p>
        <ul className="divide-y">{links.slice(0, LINKS).map((l) => {
          const name = `${l.table}.${l.column}`;
          return (
            <li key={name} className="flex items-center gap-2 py-1.5">
              <span className="min-w-0 flex-1 wrap-anywhere"><span className="font-mono text-xs">{name}</span> <span className="text-muted">is the same as</span> <span className="font-mono text-xs">{l.to}.{l.toColumn}</span></span>
              <Button small disabled={locked} aria-label={`Link ${name}`} onClick={() => edit(l.table, (t) => ({ ...t, columns: { ...t.columns, [l.column]: { ...t.columns?.[l.column], joins: `${l.to}.${l.toColumn}` } } }))}>Link</Button>
              <IconButton label={`Not the same: ${name}`} icon={X} onClick={() => setRefused((r) => [...r, name])} />
            </li>
          );
        })}</ul>
        {links.length > LINKS && <p className="pt-1 text-xs text-muted">And {links.length - LINKS} more, after these.</p>}
      </section>}
      <div className="overflow-clip rounded-xl border">
        <div className="sticky top-0 z-[5] flex items-center gap-3 bg-sunken px-3 py-2">
          <Checkbox label={`All ${noun}s`} disabled={locked} checked={!!shown.length && !off.length} some={!!on.length} onChange={selectAll} />
          <Input type="search" aria-label={`Find a ${noun}`} placeholder={tree ? `Find a ${noun} or ${kind}` : `Find a ${noun}`} value={q} onChange={(e) => { setQ(e.target.value); setMeanwhile({}); }} className="h-7! max-w-64 min-w-0" />
          {tree && <Segmented label="Show" value={only} onChange={(v) => { setOnly(v); setMeanwhile({}); }} options={[{ value: "all", label: "All" }, { value: "selected", label: "Selected" }, ...(needing || only === "missing" ? [{ value: "missing" as const, label: "Not described" }] : [])]} />}
          {tree && nodes.length > 1 && <Button small variant="ghost" onClick={() => setNodes(nodes.map((n) => n.name), anyClosed)}>{anyClosed ? "Open all" : "Close all"}</Button>}
          <span className={cx("ml-auto shrink-0 text-xs tabular-nums", count > MOST ? "text-bad" : "text-muted")}><span>{targets.length.toLocaleString()} of {schema.tables.length.toLocaleString()} selected</span>{count > MOST && `, at most ${MOST}`}</span>
        </div>
        {tree && !!find && !!shown.length && <p className="border-t px-3 py-1.5 text-xs text-muted">{shown.length.toLocaleString()} of {schema.tables.length.toLocaleString()} {noun}s match. The checkbox of a {kind} selects only its matches.</p>}
        <ul ref={list} role={tree ? "tree" : undefined} aria-multiselectable={tree || undefined} aria-label={noun === "table" ? "Tables" : "Collections"} onKeyDown={keys}>
          {tree ? <>{rows(shown.filter((x) => !x.t))}{nodes.map(node)}</> : <>
            {!!on.length && <li key=" on" className="border-t bg-sunken px-3 py-1.5 text-xs font-medium text-muted">Selected: the AI uses only these</li>}
            {rows(on)}
            {!!off.length && <li key=" off" className="border-t bg-sunken px-3 py-1.5 text-xs font-medium text-muted">Not selected: only the SQL Editor uses these</li>}
            {rows(off)}
          </>}
          {!shown.length && <li key=" none" role={tree ? "none" : undefined} className="border-t px-3 py-2 text-muted">{!schema.tables.length ? `This login sees no ${noun}s.` : find ? `No ${noun} matches.` : only === "missing" && count ? `All selected ${noun}s are described.` : `No ${noun} is selected.`}</li>}
        </ul>
      </div>
      {asking && <Confirm title={`Select ${asking.length} ${noun}s?`} action={`Select ${asking.length} ${noun}s`} onClose={() => setAsking(undefined)} onConfirm={() => put(asking, true)}
        text={`The AI gets a description of the selected ${noun}s with your questions. With only the ones you need, answers are better, faster and cheaper.`} />}
    </>
  );
}
const NONE: Target[] = [];
const LINKS = 6; // suggested ones shown at a time
/** While searching, schemas with hits open by themselves until this many tables are drawn. */
const AT_FIRST = 300;

/** One box that always says what to do next. What just happened is said here too. */
function NextStep({ s, noun, selected, needing, dirty, locked, hasAi, wrong, news, onNews, onDescribe, onRemoveGone, terms, keep }: PartProps & { selected: number; needing: number; onDescribe: () => void; onRemoveGone: () => void }) {
  const aiSettings = async () => { await keep?.().catch(() => {}); screen.set({ name: "settings", tab: "ai" }); }; // what could not be saved is asked about
  const job = jobs.use()[s.id], requests = Math.ceil(needing / AT_ONCE);
  const guiding = terms.open && !!selected && !needing && !wrong.some((w) => w.table) && job?.state !== "running" && job?.state !== "failed";
  useEffect(() => { if (guiding && !keep) termsSeen.set((all) => ({ ...all, [s.id]: true })); }, [guiding, !keep, s.id]); // in the settings: once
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
      <>{terms.open && <Button onClick={terms.look}>Business terms</Button>}{hasAi ? describe(dirty ? "Save and describe with AI" : "Describe with AI") : <Button onClick={aiSettings}>AI settings</Button>}</>);
  }
  if (guiding) {
    return step(`Tell the AI what your terms mean, for example: ${terms.example()}.${hasAi ? " A suggestion uses 1 AI request." : ""}`, <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
      <Button variant="primary" disabled={locked} onClick={terms.add}>Add a term</Button>
      {hasAi && <Button icon={Sparkles} disabled={locked} onClick={terms.suggest}>{dirty ? "Save and suggest with AI" : "Suggest with AI"}</Button>}
      <Button variant="ghost" onClick={terms.skip}>Skip</Button></div>);
  }
  if (keep) return step(`All selected ${noun}s are described.`);
  return step(`All selected ${noun}s are described. You can ask your ${s.queries7d ? "next" : "first"} question now.`, <Button variant="primary" onClick={() => { currentSource.set(s.id); screen.set({ name: "ask", chat: null }); }}>New question</Button>);
}
