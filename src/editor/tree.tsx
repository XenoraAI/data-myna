import { Braces, ChevronRight, Copy, Database as DatabaseIcon, Eye, FileCode2, Folder, KeyRound, Link2, ListTree, RefreshCw, Table2, TextCursorInput } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { api, toError, type ApiError, type Datasource, type Schema, type TableInfo } from "@/lib/api";
import { createSavedStore } from "@/lib/store";
import { cx, ErrorNote, Spinner } from "@/ui/primitives";
import { ContextMenu } from "radix-ui";
import { catalogs, databases, keyOf, readCatalog, readDatabases, readFields, type Loaded, type Place } from "./catalog";
import { TEMPLATES } from "./sql-text";
import type { DbObject } from "./structure";

export type Template = keyof typeof TEMPLATES;
const cell = "flex items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-sm outline-none data-highlighted:bg-hover";
const count = (n: number | null) => (n === null || n < 0 ? "" : new Intl.NumberFormat(undefined, { notation: "compact" }).format(n));

function TableRow({ t, open, load, onToggle, onShow, onInsert, onObject, onTemplate }: {
  t: TableInfo; /** Reads the fields, if only the name is known. */ load: () => Promise<void>; open: boolean; onToggle: () => void; onShow: () => void; onInsert: (name: string, t?: TableInfo) => void; /** Not for MongoDB. */ onObject?: () => void; onTemplate?: (kind: Template) => void;
}) {
  return (
    <li>
      <ContextMenu.Root>
        <ContextMenu.Trigger asChild>
          <div className="group flex h-7 items-center rounded-md hover:bg-hover">
            <button type="button" onClick={onToggle} onDoubleClick={onShow} aria-expanded={open} title={t.comment || t.name} className="flex h-full min-w-0 flex-1 items-center gap-1.5 rounded-md pl-1.5 text-left">
              <ChevronRight className={cx("size-3 shrink-0 text-faint transition-transform", open && "rotate-90")} />
              {t.kind === "view" ? <Eye className="size-3.5 shrink-0 text-muted" /> : <Table2 className="size-3.5 shrink-0 text-muted" />}
              <span className="truncate">{t.name}</span>
            </button>
            <span className="shrink-0 px-2 text-xs text-faint tabular-nums group-hover:hidden">{count(t.rowCount)}</span>
            <button type="button" onClick={onShow} className="mr-1 hidden h-5 shrink-0 rounded px-1.5 text-xs text-accent group-hover:block hover:bg-accent-soft">Rows</button>
          </div>
        </ContextMenu.Trigger>
        <ContextMenu.Portal>
          <ContextMenu.Content className="appear z-50 min-w-48 rounded-xl bg-panel p-1 shadow-pop">
            <ContextMenu.Item className={cell} onSelect={onShow}><Table2 className="size-4 text-muted" />Show first 100 rows</ContextMenu.Item>
            {onObject && <ContextMenu.Item className={cell} onSelect={onObject}><ListTree className="size-4 text-muted" />Structure</ContextMenu.Item>}
            <ContextMenu.Item className={cell} onSelect={() => onInsert(t.name, t)}><TextCursorInput className="size-4 text-muted" />Insert name</ContextMenu.Item>
            <ContextMenu.Item className={cell} onSelect={() => navigator.clipboard.writeText(t.name)}><Copy className="size-4 text-muted" />Copy name</ContextMenu.Item>
            {onTemplate && <ContextMenu.Group className="mt-1 border-t pt-1">
              <ContextMenu.Label className="px-2.5 pt-1.5 pb-1 text-xs text-faint">Write a query, without running it</ContextMenu.Label>
              {(Object.keys(TEMPLATES) as Template[]).filter((k) => t.kind !== "view" || k === "select" || k === "count").map((k) => (
                <ContextMenu.Item key={k} className={cell} onSelect={() => onTemplate(k)}><FileCode2 className="size-4 text-muted" />{TEMPLATES[k]}</ContextMenu.Item>
              ))}
            </ContextMenu.Group>}
          </ContextMenu.Content>
        </ContextMenu.Portal>
      </ContextMenu.Root>
      {open && t.read === false && <Fields load={load} />}
      {open && t.read !== false && (
        <ul className="mb-1 ml-3 border-l pl-2">
          {t.columns.map((c) => (
            <li key={c.name}><button type="button" onDoubleClick={() => onInsert(c.name)} title={c.foreignKey ? `Points to ${c.foreignKey.table}.${c.foreignKey.column}` : "Double-click to insert"}
              className="flex h-6 w-full items-center gap-1.5 rounded-md px-1.5 text-left text-xs hover:bg-hover">
              <span className="truncate">{c.name}</span>
              {c.isPrimaryKey && <KeyRound aria-label="Primary key" className="size-3 shrink-0 text-warn" />}
              {c.foreignKey && <Link2 aria-label="Foreign key" className="size-3 shrink-0 text-accent" />}
              <span className="ml-auto max-w-24 shrink-0 truncate pl-2 font-mono text-[11px] text-faint">{c.nativeType.toLowerCase()}</span>
            </button></li>
          ))}
        </ul>
      )}
    </li>
  );
}

function Fields({ load }: { load: () => Promise<void> }) {
  const [error, setError] = useState<ApiError>();
  useEffect(() => {
    load().catch((e) => setError(toError(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return error ? <ErrorNote error={error} /> : <div className="p-2"><Spinner label="Reading the fields" /></div>;
}

/** Which parts are open, per source. What is not here opens as it does at first. */
const opened = createSavedStore<Record<string, Record<string, boolean>>>("editor-tree", {});
export const showSystem = createSavedStore("editor-system", false);
const MOST = 500;
const More = ({ n }: { n: number }) => (n > MOST ? <p className="px-2 py-1 text-xs text-faint">{n - MOST} more. Use the filter to find one.</p> : null);

/** A part of the tree that reads its list when it is opened. */
function Section<T>({ title, open, onToggle, load, version, children }: { title: string; open: boolean; onToggle: () => void; load: () => Promise<T[]>; version: number; children: (items: T[]) => ReactNode }) {
  const [items, setItems] = useState<T[]>();
  const [error, setError] = useState<ApiError>();
  useEffect(() => {
    if (!open) return;
    let live = true;
    load().then((r) => { if (live) { setItems(r); setError(undefined); } }, (e) => live && setError(toError(e)));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, version]);
  return (
    <section>
      <button type="button" aria-expanded={open} onClick={onToggle} className="flex h-7 w-full items-center gap-1.5 rounded-md pl-1.5 text-left text-muted hover:bg-hover hover:text-ink">
        <ChevronRight className={cx("size-3 shrink-0 text-faint transition-transform", open && "rotate-90")} />{title}
      </button>
      {open && (error ? <ErrorNote error={error} /> : !items ? <div className="p-2"><Spinner label="Reading" /></div> : !items.length ? <p className="px-2 py-1 text-xs text-faint">None.</p> : <ul>{children(items)}</ul>)}
    </section>
  );
}
const Row = ({ icon: I, name, note, title, onOpen }: { icon: typeof Eye; name: string; note?: string; title: string; onOpen: () => void }) => (
  <li><button type="button" title={title} onClick={onOpen} className="flex h-7 w-full items-center gap-1.5 rounded-md pr-2 pl-3 text-left hover:bg-hover">
    <I className="size-3.5 shrink-0 text-muted" /><span className="truncate">{name}</span>{note && <span className="ml-auto max-w-24 shrink-0 truncate pl-2 text-xs text-faint">{note}</span>}
  </button></li>
);

/** A database or a schema. */
function Level({ icon: I, name, kind, own, here, open, onToggle, onUse, onNew, onRefresh, children }: {
  icon: typeof Eye; name: string; kind: "Database" | "Schema"; own: boolean; /** The tab runs here. */ here: boolean; open: boolean; onToggle: () => void;
  /** Missing: this tab shows no query. */ onUse?: () => void; onNew: () => void; onRefresh: () => void; children: ReactNode;
}) {
  return (
    <section>
      <ContextMenu.Root>
        <ContextMenu.Trigger asChild>
          <button type="button" aria-expanded={open} aria-label={`${kind} ${name}`} title={here ? `${name}. This tab runs here.` : name} onClick={onToggle} className="flex h-7 w-full items-center gap-1.5 rounded-md pr-2 pl-1.5 text-left hover:bg-hover">
            <ChevronRight className={cx("size-3 shrink-0 text-faint transition-transform", open && "rotate-90")} />
            <I className={cx("size-3.5 shrink-0", here ? "text-accent" : "text-muted")} /><span className={cx("truncate", here && "font-medium")}>{name}</span>
            {own && <span className="ml-auto shrink-0 pl-2 text-xs text-faint">default</span>}
          </button>
        </ContextMenu.Trigger>
        <ContextMenu.Portal>
          <ContextMenu.Content className="appear z-50 min-w-48 rounded-xl bg-panel p-1 shadow-pop">
            <ContextMenu.Item className={cx(cell, "data-disabled:opacity-45")} disabled={!onUse || here} onSelect={onUse}><TextCursorInput className="size-4 text-muted" />Use in this tab</ContextMenu.Item>
            <ContextMenu.Item className={cell} onSelect={onNew}><FileCode2 className="size-4 text-muted" />New query here</ContextMenu.Item>
            <ContextMenu.Item className={cell} onSelect={() => navigator.clipboard.writeText(name)}><Copy className="size-4 text-muted" />Copy name</ContextMenu.Item>
            <ContextMenu.Item className={cell} onSelect={onRefresh}><RefreshCw className="size-4 text-muted" />Refresh</ContextMenu.Item>
          </ContextMenu.Content>
        </ContextMenu.Portal>
      </ContextMenu.Root>
      {open && <div className="mb-1 ml-3 border-l pl-1.5">{children}</div>}
    </section>
  );
}

export interface TreeActions {
  /** `t`: the name is that of a table, and may need its schema. */ onInsert: (name: string, database: string, t?: TableInfo) => void;
  onShow: (t: TableInfo, database: string) => void; onObject: (o: DbObject) => void; onTemplate: (kind: Template, t: TableInfo, database: string) => void;
  onUse?: (p: Place) => void; onNew: (p: Place) => void;
}

/** Databases, the schemas in them, and what those hold. Everything but the source's own place is read when it is opened. */
export function Tree({ source, place, needle, version, ...act }: TreeActions & { source: Datasource; /** Where the tab runs. */ place: Place; needle: string; /** Goes up when the tables may have changed. */ version: number }) {
  const all = catalogs.use(), list = databases.use()[source.id], system = showSystem.use();
  const state = opened.use()[source.id] ?? {};
  const isOpen = (key: string, first = false) => state[key] ?? first;
  const toggle = (key: string, now: boolean) => opened.set((o) => ({ ...o, [source.id]: { ...o[source.id], [key]: !now } }));
  const hit = (s: string) => s.toLowerCase().includes(needle);
  const hits = (t: TableInfo, n = needle) => !n || t.name.toLowerCase().includes(n) || t.columns.some((c) => c.name.toLowerCase().includes(n));
  const sql = source.connector !== "mongodb";

  /** Tables, views and the rest of one schema, or of a database without schemas. */
  function contents(database: string, tables: TableInfo[], n: string, only?: string, plain = false) {
    const at = JSON.stringify([database, only ?? ""]);
    const found = tables.filter((t) => t.kind !== "view" && hits(t, n)), views = tables.filter((t) => t.kind === "view" && hits(t, n));
    const mine = <T extends { schema: string }>(items: T[], text: (x: T) => string) => items.filter((x) => (only === undefined || x.schema === only) && (!n || text(x).toLowerCase().includes(n)));
    const row = (t: TableInfo) => {
      const key = `${database} ${t.id}`;
      return <TableRow key={t.id} t={t} load={() => readFields(source.id, database, t.id)} open={isOpen(key)} onToggle={() => toggle(key, isOpen(key))} onShow={() => act.onShow(t, database)} onInsert={(name, table) => act.onInsert(name, database, table)}
        onObject={sql ? () => act.onObject({ kind: t.kind === "view" ? "view" : "table", schema: t.schema, name: t.name, database }) : undefined} onTemplate={sql ? (k) => act.onTemplate(k, t, database) : undefined} />;
    };
    const part = (name: string) => ({ title: name, version, open: isOpen(`${at} ${name}`), onToggle: () => toggle(`${at} ${name}`, isOpen(`${at} ${name}`)) });
    return <>
      {found.length ? <ul>{found.slice(0, MOST).map(row)}</ul> : <p className="px-2 py-1 text-xs text-faint">{n ? "No table matches." : "No tables."}</p>}
      <More n={found.length} />
      {views.length > 0 && <Section {...part("Views")} load={async () => views}>{() => views.slice(0, MOST).map(row)}</Section>}
      {sql && !plain && <>
        {source.connector !== "files" && <Section {...part("Functions and procedures")} load={() => api.routines(source.id, database)}>{(items) => mine(items, (r) => r.name).slice(0, MOST).map((r) => (
          <Row key={r.id} icon={Braces} name={r.name} note={r.kind} title={`${r.name}(${r.arguments})`} onOpen={() => act.onObject({ kind: r.kind, schema: r.schema, name: r.name, id: r.id, database })} />))}</Section>}
        <Section {...part("Indexes")} load={() => api.indexes(source.id, database)}>{(items) => mine(items, (i) => i.name + i.table).slice(0, MOST).map((i) => (
          <Row key={`${i.schema}.${i.table}.${i.name}`} icon={ListTree} name={i.name} note={i.table} title={`${i.unique ? "Unique, on" : "On"} ${i.table} (${i.columns.join(", ")})`} onOpen={() => act.onObject({ kind: "table", schema: i.schema, name: i.table, database })} />))}</Section>
      </>}
    </>;
  }
  const waiting = (c: Loaded<Schema> | undefined) => (c?.error ? <ErrorNote error={c.error} /> : <div className="p-2"><Spinner label="Reading the tables" /></div>);

  /** What is inside a database: its schemas, or at once its tables. */
  function inside(database: string, n: string) {
    const c = all[keyOf(source.id, database)];
    if (!c?.data) return waiting(c);
    const { tables, defaultSchema, schemas } = c.data;
    if (!schemas.length) return contents(database, tables, n);
    const names = new Map([...tables.map((t) => [t.schema, false] as const), ...schemas.map((s) => [s.name, s.system] as const)]);
    const shown = [...names].filter(([, sys]) => !sys || system).sort(([a, x], [b, y]) => Number(b === defaultSchema) - Number(a === defaultSchema) || Number(x) - Number(y) || a.localeCompare(b));
    const byName = Object.groupBy(tables, (t) => t.schema);
    const match = shown.filter(([s]) => !n || hit(s) || byName[s]?.some((t) => hits(t)));
    return <>{match.slice(0, MOST).map(([s, sys]) => {
      const key = JSON.stringify([database, s]), within = !!n && !!byName[s]?.some((t) => hits(t));
      const open = within || isOpen(key, s === defaultSchema || shown.length === 1);
      const to: Place = { database, schema: source.connector === "postgres" && s !== defaultSchema ? s : "" };
      const here = (place.database ?? "") === database && (source.connector === "postgres" ? (place.schema || defaultSchema) === s : false);
      return <Level key={s} icon={Folder} kind="Schema" name={s} own={!database && s === defaultSchema} here={here} open={open} onToggle={() => toggle(key, open)}
        onUse={act.onUse && (() => act.onUse!(to))} onNew={() => act.onNew(to)} onRefresh={() => void readCatalog(source.id, database, sys ? s : "", true)}>
        {sys ? <Lazy source={source.id} database={database} system={s}>{(c) => (c?.data ? contents(database, c.data.tables, within ? n : "", s, true) : waiting(c))}</Lazy> : contents(database, byName[s] ?? [], within ? n : "", s)}
      </Level>;
    })}<More n={match.length} /></>;
  }

  useEffect(() => { void readDatabases(source.id); void readCatalog(source.id); }, [source.id]);
  const own = all[keyOf(source.id)];
  if (!list?.data && !list?.error) return <div className="p-2"><Spinner label="Reading the databases" /></div>;
  // Files have no databases. If the server does not list them, its own one still shows.
  if (!list.data?.length) return <>{list.error && !own?.error && <ErrorNote error={list.error} />}{inside("", needle)}</>;

  const shown = list.data.filter((d) => d.own || !d.system || system).sort((a, b) => Number(b.own) - Number(a.own) || Number(a.system) - Number(b.system) || a.name.localeCompare(b.name));
  const rows = shown.map((d) => {
    const database = d.own ? "" : d.name, c = all[keyOf(source.id, database)]?.data;
    return { d, database, within: !!needle && !!c && (c.tables.some((t) => hits(t)) || c.schemas.some((s) => (system || !s.system) && hit(s.name))) };
  }).filter((r) => !needle || r.within || hit(r.d.name));
  if (!rows.length) return <p className="px-2 py-1 text-xs text-faint">Nothing matches.</p>;
  return <>{rows.slice(0, MOST).map(({ d, database, within }) => {
    const open = within || isOpen(d.name, d.own);
    return <Level key={d.name} icon={DatabaseIcon} kind="Database" name={d.name} own={d.own} here={(place.database ?? "") === database} open={open} onToggle={() => toggle(d.name, open)}
      onUse={act.onUse && (() => act.onUse!({ database, schema: "" }))} onNew={() => act.onNew({ database, schema: "" })} onRefresh={() => void readCatalog(source.id, database, "", true)}>
      <Lazy source={source.id} database={database}>{() => inside(database, within ? needle : "")}</Lazy>
    </Level>;
  })}<More n={rows.length} /></>;
}

/** Reads its tables when it appears, which is when its part of the tree is opened. */
function Lazy({ source, database, system = "", children }: { source: string; database: string; system?: string; children: (c: Loaded<Schema> | undefined) => ReactNode }) {
  useEffect(() => { void readCatalog(source, database, system); }, [source, database, system]);
  return children(catalogs.use()[keyOf(source, database, system)]);
}
