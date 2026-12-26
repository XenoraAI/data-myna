// Tables and what they mean, as the form holds them. Everything it does not know stays as it is.
import type { Schema, TableInfo } from "../lib/api.ts";

export interface ColumnText { description?: string | null; values?: Record<string, unknown> | null; joins?: string | null; /** Keep from the AI: "mask" its values, "exclude" the column. */ pii?: string | null }
export interface TableText { description?: string | null; synonyms?: unknown[] | null; columns?: Record<string, ColumnText | null> | null }
/** A term: what a word means, and optionally how it is calculated, in the language of the source. */
export interface Metric { description?: string | null; sql?: string | null; tables?: string[] | null }
export interface Context {
  tables: Record<string, TableText | null>; metrics?: Record<string, Metric | null> | null; rules?: unknown[] | null;
  aliases?: Record<string, unknown> | null; verified_queries?: unknown[] | null;
}
export interface Loaded { text: string; context: Context; /** What was written about tables that are not selected. */ kept: Record<string, TableText | null> }

/** Terms ("metrics" in the text) and aliases are lists here, so that a name can be typed without running into another one. */
export interface Draft { from: string; context: Context; metrics: [string, Metric][]; rules: unknown[]; aliases: [string, unknown][] }

export const toDraft = ({ text, context }: Pick<Loaded, "text" | "context">): Draft => ({
  from: text, context, metrics: Object.entries(context.metrics ?? {}).map(([k, m]) => [k, m ?? {}]), rules: context.rules ?? [], aliases: Object.entries(context.aliases ?? {}),
});

export function toContext(d: Draft): Context {
  const out = { ...d.context };
  if (d.metrics.length || Object.keys(out.metrics ?? {}).length) out.metrics = Object.fromEntries(d.metrics.map(([k, m]) => [k.trim(), m]));
  if (d.rules.length || out.rules?.length) out.rules = d.rules.filter((r) => r !== "");
  const aliases = d.aliases.filter(([typed, stored]) => typed.trim() || stored !== "");
  if (aliases.length || Object.keys(out.aliases ?? {}).length) out.aliases = Object.fromEntries(aliases.map(([k, v]) => [k.trim(), v]));
  return out;
}

/** The order of keys does not count. */
export function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object" || Array.isArray(a) !== Array.isArray(b)) return false;
  const x = a as Record<string, unknown>, y = b as Record<string, unknown>, keys = Object.keys(x);
  return keys.length === Object.keys(y).length && keys.every((k) => Object.hasOwn(y, k) && same(x[k], y[k]));
}

/** A table's name in the business context: with its schema, except in the default one. */
export const keyOf = (t: TableInfo, defaultSchema: string) => (t.schema === defaultSchema ? t.name : t.id);

/** The schemas in the list of tables: which come first and which are open at the start. The first ones stay first while the page is open, so that nothing jumps when a table is ticked. */
export interface Branches { first: Set<string>; open: Set<string> }
export function startBranches(tables: TableInfo[], selected: (t: TableInfo) => boolean): Branches {
  const all = new Set(tables.map((t) => t.schema)), first = new Set(tables.filter(selected).map((t) => t.schema));
  return { first, open: first.size ? new Set(first) : all.size === 1 || (all.size <= 3 && tables.length <= 30) ? all : new Set() };
}
export const inOrder = (names: Iterable<string>, { first }: Branches) => [...names].sort((a, b) => Number(first.has(b)) - Number(first.has(a)) || a.localeCompare(b));

const some = (v: unknown) => !!String(v ?? "").trim();
export interface ColumnRow { name: string; type: string; text: ColumnText; /** The database no longer has it. */ gone: boolean; /** Not in the text, so the AI does not know of it. */ out: boolean; hidden: boolean }

/** fresh: nothing is saved about this table, so it starts with what the database says. */
export function columnsOf(t: TableInfo | undefined, spec: TableText | null, fresh: boolean): ColumnRow[] {
  const texts = spec?.columns ?? {}, there = new Set(t?.columns.map((c) => c.name));
  const row = (name: string, type: string, start: string, gone: boolean): ColumnRow => {
    const listed = Object.hasOwn(texts, name), text = { ...(fresh ? { description: start } : {}), ...texts[name] };
    const out = !listed && !fresh;
    return { name, type, text, gone, out, hidden: out || (!!text.pii && text.pii !== "mask" && text.pii !== "none") };
  };
  return [
    ...(t && t.read !== false ? Object.keys(texts).filter((c) => !there.has(c)).map((c) => row(c, "", "", true)) : []),
    ...(t?.columns.map((c) => row(c.name, c.nativeType, c.comment || (c.isPrimaryKey ? "Primary key" : ""), false)) ?? []),
  ];
}
export const fieldOf = (t?: TableInfo) => (t?.kind === "collection" ? "field" : "column");
export const aboutTable = (t: TableInfo | undefined, spec: TableText | null, fresh: boolean) => String(spec?.description ?? (fresh ? t?.comment : "") ?? "");

/** How far a table is described. "needs": the AI has something to fill in. */
export function progress(t: TableInfo | undefined, spec: TableText | null, fresh: boolean): { needs: boolean; label: string } {
  const columns = columnsOf(t, spec, fresh).filter((c) => !c.hidden), done = columns.filter((c) => some(c.text.description));
  const itself = some(aboutTable(t, spec, fresh)), all = done.length === columns.length;
  if (t?.read === false) return { needs: true, label: "Fields not read yet" };
  if (itself && all) return { needs: false, label: "Described" };
  if (!itself && done.every((c) => c.text.description === "Primary key")) return { needs: true, label: "Not described yet" };
  return { needs: true, label: all ? `The ${t?.kind === "collection" ? "collection" : "table"} is not described` : `${done.length} of ${columns.length} ${fieldOf(t)}s described` };
}

export interface Link { table: string; column: string; to: string; toColumn: string }
/** Columns of different schemas that look like the same thing, for the person to confirm: the same name and type as the
 *  primary key of another table, or customer_id for the id of customers. Only where one place fits. */
export function likelyLinks(schema: Schema, c: Context, fresh: (key: string) => boolean): Link[] {
  const tables = schema.tables.filter((t) => Object.hasOwn(c.tables, keyOf(t, schema.defaultSchema))), found: Link[] = [];
  const keys = new Map<string, TableInfo[]>(); // "customers.id" and ".customer_id", with the type
  const put = (k: string, t: TableInfo) => keys.set(k, [...(keys.get(k) ?? []), t]);
  for (const t of tables) for (const k of t.columns) if (k.isPrimaryKey) put(k.name.toLowerCase() === "id" ? `${t.name.toLowerCase()}.id ${k.dataType}` : `.${k.name.toLowerCase()} ${k.dataType}`, t);
  for (const t of tables) {
    const table = keyOf(t, schema.defaultSchema), info = new Map(t.columns.map((x) => [x.name, x]));
    for (const { name, text, gone, hidden } of columnsOf(t, c.tables[table], fresh(table))) {
      const own = info.get(name);
      if (gone || hidden || !own || text.joins || own.foreignKey || own.isPrimaryKey) continue;
      const low = name.toLowerCase(), one = low.replace(/_?id$/, "");
      const names = one && one !== low ? [one, `${one}s`, `${one}es`, one.replace(/y$/, "ies")] : [];
      const fit = [...new Set([`.${low} ${own.dataType}`, ...names.map((n) => `${n}.id ${own.dataType}`)].flatMap((k) => keys.get(k) ?? []))].filter((x) => x !== t);
      if (fit.length !== 1 || fit[0].schema === t.schema) continue;
      const toColumn = fit[0].columns.find((x) => x.isPrimaryKey && x.name.toLowerCase() === low)?.name ?? fit[0].columns.find((x) => x.isPrimaryKey && x.name.toLowerCase() === "id")!.name;
      found.push({ table, column: name, to: keyOf(fit[0], schema.defaultSchema), toColumn });
    }
  }
  return found;
}

/** Was something written that is worth keeping? */
export const written = (spec: TableText | null | undefined) =>
  !!spec && (some(spec.description) || !!spec.synonyms?.length || Object.values(spec.columns ?? {}).some((c) => (some(c?.description) && c?.description !== "Primary key") || !!c?.pii || Object.values(c?.values ?? {}).some(some)));

export interface Problem { /** Where it is shown: a table, or "metric 0". */ at: string; table?: string; column?: string; text: string }

export function problems(d: Draft, schema: Schema): Problem[] {
  const live = new Map(schema.tables.map((t) => [keyOf(t, schema.defaultSchema), new Set(t.columns.map((c) => c.name))]));
  const unread = new Set(schema.tables.filter((t) => t.read === false).map((t) => keyOf(t, schema.defaultSchema)));
  const found: Problem[] = [];
  for (const [table, spec] of Object.entries(d.context.tables)) {
    const has = live.get(table);
    if (!has) { found.push({ at: table, table, text: `${table} is no longer in the database.` }); continue; }
    if (unread.has(table)) continue;
    for (const [column, c] of Object.entries(spec?.columns ?? {})) {
      if (!has.has(column)) found.push({ at: table, table, column, text: `${table}: ${column} is no longer in the database.` });
      else if (c?.joins) {
        const dot = c.joins.lastIndexOf(".");
        if (!unread.has(c.joins.slice(0, dot)) && !live.get(c.joins.slice(0, dot))?.has(c.joins.slice(dot + 1))) found.push({ at: table, table, column, text: `${table}: ${column} joins to ${c.joins}, which is not in the database.` });
      }
    }
  }
  const names = d.metrics.map(([n]) => n.trim());
  d.metrics.forEach(([, m], i) => {
    const say = (text: string) => found.push({ at: `metric ${i}`, text });
    const missing = (m.tables ?? []).filter((t) => !Object.hasOwn(d.context.tables, t));
    if (!names[i]) say("Give this term a name.");
    else if (names.indexOf(names[i]) !== i) say(`There are two terms called ${names[i]}.`);
    else if (!some(m.description) && !some(m.sql)) say(`Say what ${names[i]} means.`);
    else if (missing.length) say(`${names[i]} uses ${missing.join(", ")}, which is not selected.`);
  });
  const typed = d.aliases.map(([t]) => t.trim());
  d.aliases.forEach(([, stored], i) => {
    if (!typed[i] && some(stored)) found.push({ at: `alias ${i}`, text: "Enter what people type." });
    else if (typed[i] && typed.indexOf(typed[i]) !== i) found.push({ at: `alias ${i}`, text: `${typed[i]} is listed twice.` });
  });
  return found;
}

/** Without what the database no longer has. */
export function withoutGone(d: Draft, schema: Schema): Draft {
  const tables = { ...d.context.tables };
  for (const p of problems(d, schema)) {
    if (!p.table) continue;
    if (!p.column) { delete tables[p.table]; continue; }
    const spec = tables[p.table]!, { [p.column]: was, ...rest } = spec.columns!;
    const { joins: _gone, ...text } = was ?? {};
    const there = schema.tables.some((t) => keyOf(t, schema.defaultSchema) === p.table && t.columns.some((c) => c.name === p.column));
    tables[p.table] = { ...spec, columns: there ? { ...spec.columns, [p.column]: text } : rest };
  }
  return { ...d, context: { ...d.context, tables } };
}

/** Terms, rules and other names, for the number on their tab. */
export const termCount = (d: Draft) => d.metrics.length + d.rules.filter((r) => r !== "").length + d.aliases.filter(([typed]) => typed.trim()).length;

const singular = (s: string) => s.replace(/ies$/, "y").replace(/(x|ch|sh|ss)es$/, "$1").replace(/([^su])s$/, "$1");
const words = (s: string) => s.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_.]+/g, " ").toLowerCase().trim();
/** One term as an example, from the names of the selected tables where one fits. Made here, without the AI. */
export function exampleTerm(schema: Schema, c: Context): string {
  const tables = schema.tables.filter((t) => Object.hasOwn(c.tables, keyOf(t, schema.defaultSchema)));
  const find = (test: RegExp) => { for (const t of tables) { const col = t.columns.find((x) => test.test(words(x.name))); if (col) return { one: singular(words(t.name)), col: words(col.name) }; } };
  const empty = (col: string) => (/ date$/.test(col) ? `no ${col}` : `“${col}” is empty`);
  const left = find(/^(left|leaving|exit|termination|terminated|resignation|resigned)( (on|at|date))?$|^date left$/), paid = find(/^(paid|payment) (on|at|date)$/);
  if (left) return `Active ${left.one} = ${empty(left.col)}`;
  if (paid) return `Unpaid ${paid.one} = ${empty(paid.col)}`;
  for (const t of tables) for (const [name, x] of Object.entries(c.tables[keyOf(t, schema.defaultSchema)]?.columns ?? {})) {
    const off = !x?.pii && Object.keys(x?.values ?? {}).find((v) => /^cancell?ed$/i.test(v));
    if (off) return `Valid ${singular(words(t.name))} = ${words(name)} is not ${off}`;
  }
  return "Active employee = no leaving date";
}

/** A rule with a colon in it is read as a pair. */
export const ruleText = (r: unknown) => (typeof r === "string" ? r : r && typeof r === "object" ? Object.entries(r).map(([k, v]) => `${k}: ${v}`).join(", ") : String(r ?? ""));
