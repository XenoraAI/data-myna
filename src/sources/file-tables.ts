// Which table each chosen file goes into. Nothing here is joined, or replaces a table, unless the person chose it.
import { inWords } from "../ask/scope.ts";
import type { FileItem, FilePreview } from "../lib/api.ts";

/** A table that is already in the data source. */
export interface There { name: string; /** null: a view, or not read yet. */ columns: string[] | null; /** The columns were changed by hand. */ changed: boolean; from: FileItem[] }
/** pick: the answer for all files with these columns, "" (tables of their own), "one" (one new table) or "+name" (that table). */
export interface Picked extends FilePreview { pick?: string; /** Its rows go along. */ joins?: boolean; /** The name of the one table. */ one?: string; replace?: boolean }

export const idOf = (i: Picked) => `${i.path} ${i.sheet ?? ""}`;
export const labelOf = (i: FileItem) => i.file + (i.sheet ? `, ${i.sheet}` : "");
const lower = (all: string[]) => all.map((x) => x.toLowerCase());
const sameColumns = (i: Picked, t: There) => {
  const key = t.changed ? null : t.from[0]?.key, names = new Set(lower(t.columns ?? []));
  return !!i.key && names.size === i.columns.length && i.columns.every((c) => names.has(c.name)) && (!key || key === i.key);
};
const sameFile = (i: Picked, f: FileItem) => (f.sheet ?? null) === (i.sheet ?? null) && (f.path === i.path || (!!f.hash && f.hash === i.hash));

export interface Group { key: string; files: Picked[]; tables: string[]; pick: string }
/** Files that match each other or a table: one question for each. */
export function groupsOf(items: Picked[], there: There[]): Group[] {
  return [...new Set(items.map((i) => i.key).filter((k) => k != null))].flatMap((key) => {
    const files = items.filter((i) => i.key === key), tables = there.filter((t) => sameColumns(files[0], t)).map((t) => t.name);
    if (files.length < 2 && !tables.length) return [];
    const pick = files.find((i) => i.pick !== undefined)?.pick ?? "";
    return [{ key, files, tables, pick: (pick === "one" ? files.length > 1 : tables.includes(pick.slice(1))) ? pick : "" }];
  });
}
export function question({ files, tables }: Group) {
  const one = files.length === 1, who = files.length > 3 ? `${files.length} files` : inWords(files.map(labelOf));
  if (!tables.length) return `${who} have the same columns. Put them in one table?`;
  return `${who} ${one ? "has" : "have"} the same columns as the ${tables.length > 1 ? "tables" : "table"} ${inWords(tables)}. Add ${one ? "its" : "their"} rows to ${tables.length > 1 ? "one of them" : "that table"}?`;
}
/** Where the rows of this file already are, if they went into the table that was picked. */
export function twice(i: Picked, g: Group, there: There[], pick = g.pick): string | undefined {
  if (pick !== "one") return there.find((t) => t.name === pick.slice(1))?.from.some((f) => sameFile(i, f)) ? pick.slice(1) : earlier(i, g);
  return earlier(i, g);
}
const earlier = (i: Picked, g: Group) => { const f = g.files.slice(0, g.files.indexOf(i)).find((f) => sameFile(i, f)); return f && labelOf(f); };

/** The answer to a question. A file whose rows would be there twice is not ticked, unless it is the only one. */
export const answer = (all: Picked[], g: Group, there: There[], pick: string) => all.map((i) => (i.key !== g.key ? i
  : { ...i, pick, joins: !!pick && (g.files.length === 1 || !twice(i, g, there, pick)), one: i.one ?? g.files[0].table }));

/** The table that this file can replace: the one with its name, or the one it was loaded into before. */
export const replaceable = (i: Picked, there: There[]) =>
  there.find((t) => t.columns && t.name === i.table)?.name ?? there.find((t) => t.columns && t.from.some((f) => f.file === i.file && (f.sheet ?? null) === (i.sheet ?? null)))?.name;

export interface Target { table: string; mode: "" | "new" | "add"; /** Together with other files, or in a table that is there. */ joined: boolean; problem?: string }
export function targetsOf(items: Picked[], there: There[]): Map<string, Target> {
  const groups = groupsOf(items, there), begun = new Set<string>(), out = new Map<string, Target>();
  for (const i of items) {
    const g = groups.find((x) => x.key === i.key), old = i.replace && replaceable(i, there);
    if (g?.pick && i.joins) {
      out.set(idOf(i), g.pick === "one" ? { table: i.one ?? "", mode: begun.has(g.key) ? "add" : "new", joined: true } : { table: g.pick.slice(1), mode: "add", joined: true });
      begun.add(g.key);
    } else out.set(idOf(i), { table: old || i.table, mode: old ? "" : "new", joined: false });
  }
  const made = [...out.values()].filter((t) => t.mode !== "add");
  for (const t of made) {
    t.problem = !/^[a-z_][a-z0-9_]*$/.test(t.table) ? (t.table ? "Start with a letter." : "Enter a name.")
      : t.mode && there.some((x) => x.name === t.table) ? `There is already a table called ${t.table}.`
      : made.some((x) => x !== t && x.table === t.table) ? "Two tables would have this name." : undefined;
  }
  return out;
}
export const filesReady = (items: Picked[], there: There[] = []) => items.length > 0 && [...targetsOf(items, there).values()].every((t) => !t.problem);
/** For the engine: what makes a table comes before what adds to it. */
export function toItems(items: Picked[], there: There[] = []): FileItem[] {
  const to = targetsOf(items, there);
  return items.map((i) => ({ path: i.path, file: i.file, sheet: i.sheet, delimiter: i.delimiter, encoding: i.encoding, table: to.get(idOf(i))!.table, mode: to.get(idOf(i))!.mode }))
    .sort((a, b) => Number(a.mode === "add") - Number(b.mode === "add"));
}

/** Why it gets a table of its own: what is different from the table, or other file, that is nearest. */
export function differs(i: Picked, items: Picked[], there: There[]): string | undefined {
  const mine = i.columns.map((c) => c.name);
  const others = [...there.filter((t) => t.columns).map((t) => ({ name: t.name, has: lower(t.columns!) })), ...items.filter((x) => x !== i).map((x) => ({ name: labelOf(x), has: x.columns.map((c) => c.name) }))];
  const shared = (o: { has: string[] }) => o.has.filter((c) => mine.includes(c)).length;
  const near = others.sort((a, b) => shared(b) - shared(a))[0];
  if (!near || !shared(near)) return;
  const less = near.has.filter((c) => !mine.includes(c)), more = mine.filter((c) => !near.has.includes(c));
  return less.length + more.length ? `Compared with ${near.name}: ${[less.length && `without ${inWords(less)}`, more.length && `with ${inWords(more)}`].filter(Boolean).join(", and ")}.` : undefined;
}
