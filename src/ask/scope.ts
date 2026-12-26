// Which schemas (MongoDB: databases) of a data source a question may use, as the person confirmed it.
import type { Datasource } from "../lib/api.ts";
import type { Message, Scope, Scopes } from "../lib/nlsql/types.ts";

export interface Facts { tables: { schema: string; name: string; described: boolean }[]; /** Pairs of schemas with a link between them. */ links: [string, string][] }
type Source = Pick<Datasource, "connector" | "schemas">;

export const kindOf = (s: Pick<Datasource, "connector">) => (s.connector === "mongodb" ? "database" : "schema");
/** Missing only while a running engine is older than this page, in development. */
const schemasOf = (s: Source): Source["schemas"] => s.schemas ?? [];
export const several = (s: Source) => schemasOf(s).length > 1;
export const inWords = (names: string[]) => (names.length < 2 ? names.join() : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
export const sameUse = (a?: Scope, b?: Scope) => !!a && !!b && [...a.use].sort().join("\n") === [...b.use].sort().join("\n");

/** The last one confirmed in this chat, by data source. */
export const scopesOf = (messages: Message[]): Scopes => messages.reduce<Scopes>((all, m) => (m.role === "user" && m.schemas ? { ...all, ...m.schemas } : all), {});

/** What became of a choice. need: the person has to choose (again) before a question. gone: chosen, and nothing is selected
 *  in them any more. added: there since, and not used until the person says so, also when all were chosen before. */
export function look(s: Source, scope?: Scope) {
  const names = schemasOf(s).map((x) => x.name);
  const gone = scope?.use.filter((n) => !names.includes(n)) ?? [], added = scope ? names.filter((n) => !scope.of.includes(n)) : [];
  return { names, gone, added, need: several(s) && (!scope || !!gone.length) };
}

export function label(s: Source, use: string[]) {
  const n = s.schemas.length;
  return use.length === n ? `All ${kindOf(s)}s` : use.length <= 2 ? use.join(", ") : `${use.length} of ${n} ${kindOf(s)}s`;
}

/** What to do for clean answers with these schemas together, from what is described and linked now. */
export function noteFor(s: Source, facts: Facts, use: string[]): { text: string; ready: boolean; missing: boolean } {
  const mongo = s.connector === "mongodb", noun = mongo ? "collection" : "table";
  const tables = facts.tables.filter((t) => use.includes(t.schema)), missing = tables.filter((t) => !t.described).length;
  const places = Map.groupBy(tables, (t) => t.name), twice = [...places].filter(([, all]) => all.length > 1).sort((a, b) => b[1].length - a[1].length);
  // Schemas that a link, or the same tables, hold together.
  const group = new Map(use.map((n) => [n, n]));
  const join = (a: string, b: string) => { const x = group.get(a), y = group.get(b); if (x !== undefined && y !== undefined) for (const [n, g] of group) if (g === y) group.set(n, x); };
  facts.links.forEach(([a, b]) => join(a, b));
  twice.forEach(([, all]) => all.forEach((t) => join(all[0].schema, t.schema)));
  const groups = [...Map.groupBy(use, (n) => group.get(n)!).values()], alone = groups.filter((g) => g.length === 1).flat();
  const apart = mongo || groups.length < 2 ? "" : use.length === 2 ? `nothing links ${inWords(use)}`
    : alone.length === use.length ? "nothing links them" : alone.length && alone.length <= 3 ? `nothing links ${inWords(alone)} to the others` : "not all of them are linked";
  const said = [missing && `${missing} of ${tables.length} ${noun}s ${missing === 1 ? "is" : "are"} not fully described`, apart].filter(Boolean).join(", and ");
  const [first] = twice;
  const doubles = first && `${first[0]}${twice.length > 1 ? ` and ${twice.length - 1} more ${noun}${twice.length > 2 ? "s" : ""}` : ""} ${twice.length > 1 ? "exist" : "exists"} in ${twice.length > 1 ? "several" : first[1].length} ${kindOf(s)}s: choose one, or say in your question which you mean.`;
  return {
    ready: !mongo && !said && !doubles, missing: !!missing,
    text: [
      mongo ? "One question reads one database, so choosing one gives clearer answers." : `This question can use ${use.length} schemas.`,
      (said || !mongo) && `For clean answers, describe the ${noun}s${mongo ? "" : " and link the columns that belong together"}.`,
      said && `${said[0].toUpperCase()}${said.slice(1)}.`, doubles,
    ].filter(Boolean).join(" "),
  };
}
