import { api, toError, type ApiError, type Database, type RunsIn, type Schema } from "@/lib/api";
import { createStore } from "@/lib/store";

/** Where a query runs, if not in the source's own database and default schema. Empty means the source's own. */
export interface Place { database?: string; schema?: string }
export const runsIn = (p: Place): RunsIn => ({ database: p.database, searchSchema: p.schema });
export interface Loaded<T> { data?: T; error?: ApiError }

/** What the servers contain, read when a part of the tree is opened. Keys: keyOf(). */
export const catalogs = createStore<Record<string, Loaded<Schema>>>({});
export const databases = createStore<Record<string, Loaded<Database[]>>>({});
export const keyOf = (source: string, database = "", system = "") => JSON.stringify([source, database, system]);

const latest = new Map<string, number>(); // a slow, older answer must not replace a newer one
async function into<T>(store: { set: (f: (all: Record<string, Loaded<T>>) => Record<string, Loaded<T>>) => void }, key: string, load: () => Promise<T>) {
  const turn = (latest.get(key) ?? 0) + 1;
  latest.set(key, turn);
  let got: Loaded<T>;
  try { got = { data: await load() }; } catch (e) { got = { error: toError(e) }; }
  if (latest.get(key) === turn) { store.set((all) => ({ ...all, [key]: got })); reading.delete(key); }
}

const reading = new Set<string>();
/** Reads the tables of one database, if they are not here yet. `system`: only those of this system schema. */
export async function readCatalog(source: string, database = "", system = "", refresh = false) {
  const key = keyOf(source, database, system);
  if (!refresh && (catalogs.get()[key]?.data || reading.has(key))) return;
  reading.add(key);
  await into(catalogs, key, () => api.schema(source, { refresh, database, system }));
}
/** The fields of a collection of which only the name was read. */
export async function readFields(source: string, database: string, id: string) {
  const table = await api.fields(source, id, database), key = keyOf(source, database);
  catalogs.set((all) => (all[key]?.data ? { ...all, [key]: { data: { ...all[key].data, tables: all[key].data.tables.map((t) => (t.id === id ? table : t)) } } } : all));
}
export async function readDatabases(source: string, refresh = false) {
  const key = `databases ${source}`;
  if (!refresh && (databases.get()[source]?.data || reading.has(key))) return;
  reading.add(key);
  await into(databases, source, () => api.databases(source, refresh));
  reading.delete(key);
}

/** Reads again what is here of this source. `quiet`: the old lists stay until the new ones arrive. */
export async function refreshSource(source: string, quiet = false) {
  const keys = [...new Set([...Object.keys(catalogs.get()), keyOf(source)])].filter((k) => JSON.parse(k)[0] === source);
  if (!quiet) {
    catalogs.set((all) => Object.fromEntries(Object.entries(all).filter(([k]) => !keys.includes(k))));
    databases.set((all) => ({ ...all, [source]: {} }));
  }
  await Promise.all([readDatabases(source, true), ...keys.map((k) => { const [, database, system] = JSON.parse(k); return readCatalog(source, database, system, true); })]);
}
