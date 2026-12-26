import { APP_NAME } from "./name";
import type { Desktop } from "../../electron/preload";
import type { Facts } from "../ask/scope";
import type { Context, Loaded } from "../sources/context";
import type { Suggestion } from "../sources/suggesting";
import type { Cell, Message, Result, Rows, Step, Match, SendTo, Vote } from "./nlsql/types";

declare global {
  interface Window { desktop: Desktop }
}

export type Connector = "postgres" | "mysql" | "mariadb" | "sqlserver" | "mongodb" | "files";

export interface Connection {
  mode: "fields" | "uri";
  uri: string; host: string; port: string; database: string; username: string; password: string;
  /** With a connection string: the database chosen from the list, in place of the one in the string. */
  chosenDatabase: string;
  defaultSchema: string; sslMode: string; caCert: string; clientCert: string; authMechanism: string; srv: boolean; authSource: string;
  hasPassword?: boolean; uriDisplay?: string;
}

export interface Settings {
  currency?: string;
  instructions?: string;
  answers?: { llmConfigId?: string | null };
  guardrails?: { maxRows?: number };
  /** Changes from the SQL Editor. The engine checks it; the page only shows it. */
}

export interface Datasource {
  id: string; name: string; connector: Connector; status: "Connected" | "Error" | "Needs attention"; /** Its saved password does not open. */ locked: boolean; statusMessage: string | null;
  location: string; currency: string; llmConfigId: string | null; /** Databases that the SQL Editor may only read; "" is the source's own. */ readOnly: string[];
  tablesSelected: number; tablesTotal: number; columnsCount: number; rowsApprox: number; semanticCoverage: number; verifiedQueries: number;
  /** Those with selected tables (MongoDB: databases). */ schemas: { name: string; tables: number }[];
  queries7d: number; serverVersion: string | null; lastSyncedAt: string | null; createdAt: string; updatedAt: string;
  enrichError?: string | null;
}

/** A saved connection that leads to another database. `stayed`: the tables that both have and that stay selected; `back`: those from the last time it was connected to this one. */
export interface Moved { database: string; stayed: number; back: number }
/** What is different since the tables were last read. */
export interface Changes { new: string[]; gone: string[]; columns: { table: string; new: string[]; gone: string[] }[] }

/** What "Describe with AI" added, already saved. complete: nothing is left without a description. */
export interface Described extends DatasourceDetail { described: { table: string; itself: boolean; columns: string[] }[]; complete: boolean }

export interface FileItem { path: string; file: string; sheet: string | null; delimiter: string | null; encoding: string | null; table: string; /** To load it. new: refused when the table is there. add: its rows go into the table. Empty: it replaces the table. */ mode?: "" | "new" | "add"; /** The same for the same content. */ hash?: string | null; /** The same for the same columns; null when their names say nothing. */ key?: string | null }

export interface DatasourceDetail extends Datasource {
  connection: Partial<Connection> & { sources?: FileItem[] };
  tables: string[];
  semanticYaml: string;
  settings: Settings;
  /** Loaded files: tables that were changed in the SQL Editor, which loading their files again would replace. */ changedTables: string[];
  /** Loaded files: the tables from before the last load are still here. */ canUndoLoad: boolean;
}

export interface FilePreview extends FileItem {
  columns: { source: string; name: string; type: string }[];
  rows: (string | null)[][];
}

export interface TableInfo {
  id: string; schema: string; name: string; kind: "table" | "view" | "collection"; rowCount: number | null; comment: string;
  columns: { name: string; nativeType: string; dataType: string; isPrimaryKey: boolean; foreignKey: { table: string; column: string } | null; comment?: string }[];
  /** false: only its name is known so far. api.fields() reads the rest. */ read?: boolean;
}

export interface Schema { dialect: "postgres" | "mysql" | "tsql" | "duckdb" | "mongodb"; defaultSchema: string; /** Empty where a database has no schemas inside. */ schemas: { name: string; system: boolean }[]; tables: TableInfo[] }
export interface ServerDatabase { name: string; system: boolean }
export interface Database { name: string; system: boolean; /** The one the source connects to. */ own: boolean }
/** Another database on the same server, and in PostgreSQL another schema. Empty: the source's own. */
export interface RunsIn { database?: string; searchSchema?: string }

export interface TestResult {
  ok: boolean; serverVersion: string | null; needsDatabase: boolean; writeAccessDetected: boolean;
  steps: { id: string; label: string; state: "passed" | "warning" | "failed" | "skipped"; detail: string | null }[];
  error: { code: string; message: string; hint: string | null } | null;
}

export interface Provider {
  id: string; name: string; keysUrl: string; connected: boolean; /** Its saved key does not open. */ locked: boolean; baseUrl: string; models: { id: string; name: string }[];
}
export interface AiSettings { providers: Provider[]; defaultModel: string | null; /** The most rows read from each source, for a question about several. */ sourceRows: number }

export interface Chat { id: string; source: string; title: string; pinned: boolean; createdAt: string; updatedAt: string }
export interface Topic { name: string; questions: string[] }
export interface Starters { topics: Topic[]; /** The AI suggested some of them, earlier. */ fromAi: boolean }
export interface HistoryEntry { id: number; question: string | null; sql: string; /** ok, failed; for changes: changed, undone, unknown */ status: string; rowCount: number | null; elapsedMs: number | null; createdAt: string; database: string; schema: string }
export interface SavedQuery { id: string; name: string; sql: string; updatedAt: string; database: string; schema: string }

/** An answer that was voted down, failed, or needed several corrections. */
export interface Attention {
  chat: string; id: string; source: string; others: string[]; question: string; sql: string | null; status: "ok" | "failed"; repairs: number; error: string | null;
  model: string | null; vote: Vote["value"] | null; reason: Vote["reason"] | null; note: string | null; at: string;
}
export interface Sample { sql: string; columns: string[]; rows: Cell[][]; /** There may be more than `rows` holds. */ rowCount: number }
/** skipped: the results say nothing, for example because there are none. The AI was not asked then. */
export interface VerifiedTest { status: "passed" | "different" | "failed" | "skipped"; message: string; expected: Sample | null; actual: Sample | null; model: string | null; at: string }
export interface VerifiedQuestion { question: string; sql: string; test: VerifiedTest | null }
/** answers, votes and good: of the last 30 days */
export interface QualityPage { answers: number; votes: number; good: number; attention: Attention[]; verified: { source: string; questions: VerifiedQuestion[] }[] }

export interface Problem { code: string; message: string; hint: string | null }

/** What one statement did. "undone": it ran, but the transaction was rolled back. */
export interface Statement extends Partial<Omit<Rows, "sql" | "elapsedMs">> {
  sql: string; start: number; end: number; status: "ok" | "error" | "undone" | "unknown" | "skipped";
  kind: string | null; // of a change, such as "UPDATE"; null for a read
  affected: number | null; elapsedMs: number | null; error: Problem | null; position: number | null;
}

/** The changes the person must agree to. The token goes back with the same request, and works once. */
export interface Confirmation {
  token: string; source: string; database: string; /** Loaded files, at the first change: the files themselves stay as they are. */ copy: string; /** Other people may use this database. */ shared: boolean; typeToConfirm: string; notes: string[]; /** All are saved, or none. */ together: boolean; reads: number;
  statements: { sql: string; kind: string; tables: string[]; strong: boolean; why: string }[];
}
export interface RunAnswer { results: Statement[]; confirm: Confirmation | null; structureChanged: boolean }
export interface Agreed { confirm: string; typed: string }

export interface IndexInfo { schema: string; table: string; name: string; columns: string[]; unique: boolean }
export interface Routine { id: string; schema: string; name: string; kind: "function" | "procedure"; arguments: string }
export interface Structure {
  columns: { name: string; type: string; nullable: boolean; default: string | null; comment: string; auto: string }[];
  primaryKey: string[]; foreignKeys: { name: string; columns: string[]; table: string; references: string[] }[];
  indexes: IndexInfo[]; checks: { name: string; definition: string }[]; create: string; createIsBuilt: boolean;
}

/** Rows as exact text, for editing. */
export interface EditableRows {
  columns: { name: string; type: string; nullable: boolean; editable: boolean; key: boolean; auto: boolean; /** Only names the row. Always the last one. */ hidden?: boolean }[];
  rows: (string | null)[][]; truncated: boolean; reason: string | null;
}
type Values = Record<string, string | null>;
export interface RowEdit { type: "insert" | "update" | "delete"; key?: Values; set?: Values; was?: Values }

/** What went wrong, in words for the person, with what to do about it. */
export class ApiError extends Error {
  constructor(message: string, readonly hint: string | null = null, readonly code = "", /** WOULD_LOSE: the changed tables */ readonly tables: string[] = []) {
    super(message);
  }
}

export const toError = (e: unknown) => (e instanceof ApiError ? e : new ApiError(e instanceof Error ? e.message : String(e)));

async function send(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  const engine = await window.desktop.engine().catch((e: Error) => {
    throw new ApiError(`${APP_NAME}'s engine did not start.`, e.message.replace(/^Error invoking remote method '[^']*': (Error: )?/, ""), "ENGINE");
  });
  if ("problem" in engine) throw new ApiError(engine.problem.message, engine.problem.hint, engine.problem.code);
  const { url, token } = engine;
  let res: Response;
  try {
    res = await fetch(url + path, {
      method, signal, body: body === undefined ? undefined : JSON.stringify(body),
      headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    });
  } catch (e) {
    if (signal?.aborted) throw e;
    throw new ApiError(`${APP_NAME}'s engine did not answer.`, "It restarts by itself. Try again in a few seconds.", "ENGINE");
  }
  if (res.ok) return res;
  const detail = (await res.json().catch(() => null))?.detail;
  if (Array.isArray(detail)) throw new ApiError(`${detail[0]?.loc?.at(-1) ?? "Input"}: ${detail[0]?.msg ?? "not valid"}`);
  throw new ApiError(detail?.message ?? "Something went wrong.", detail?.hint, detail?.code, detail?.tables);
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await send(method, path, body);
  return res.status === 204 ? (undefined as T) : res.json();
}

export const uid = () => crypto.randomUUID();
const ds = (id: string) => `/datasources/${id}`;

export const api = {
  sources: () => call<Datasource[]>("GET", "/datasources"),
  source: (id: string) => call<DatasourceDetail>("GET", ds(id)),
  testConnection: (connector: Connector, connection: Partial<Connection>, datasourceId?: string) =>
    call<TestResult>("POST", "/connections/test", { connector, connection, datasourceId }),
  listDatabases: (connector: Connector, connection: Partial<Connection>, datasourceId?: string) =>
    call<ServerDatabase[]>("POST", "/connections/databases", { connector, connection, datasourceId }),
  readSchema: (connector: Connector, connection: Partial<Connection>, datasourceId?: string) =>
    call<{ defaultSchema: string; tables: TableInfo[] }>("POST", "/connections/schema", { connector, connection, datasourceId }),
  createSource: (b: { name: string; connector: Connector; connection: Partial<Connection>; /** None: they are selected afterwards. */ tables: string[]; enrich: boolean; settings: Settings; /** For the SQL Editor. */ readOnly?: boolean }) =>
    call<Datasource>("POST", "/datasources", b),
  createFromFiles: (b: { name: string; items: FileItem[]; enrich: boolean; settings: Settings }) => call<Datasource>("POST", "/datasources/files", b),
  createSample: () => call<Datasource>("POST", "/datasources/sample"),
  updateSource: (id: string, b: { name?: string; connection?: Partial<Connection>; settings?: Settings; /** The person agreed that another database does not use everything that was written. Without it the engine asks: LEAVES_TEXT. */ leave?: boolean }) =>
    call<DatasourceDetail & { moved: Moved | null }>("PATCH", ds(id), b),
  /** Tables with their descriptions, terms and rules, for the form and as text. */
  context: (id: string) => call<Loaded>("GET", `${ds(id)}/context`),
  /** `saved`: the text that the person started from; another one there now is a CONFLICT. `base`: the text to save, or with
   *  `context` the one that the form was filled from. `lose`: they agreed that comments go. Without it the engine asks: LOSES_COMMENTS. */
  saveContext: (id: string, b: { saved: string; base: string; context?: Context; lose?: boolean }) => call<DatasourceDetail>("PUT", `${ds(id)}/context`, b),
  /** What is described and linked, schema by schema. */
  schemaFacts: (id: string) => call<Facts>("GET", `${ds(id)}/schema-facts`),
  contextFromText: (id: string, text: string) => call<Pick<Loaded, "text" | "context">>("POST", `${ds(id)}/context/form`, { text }),
  contextAsText: (id: string, base: string, context: Context, lose = false) => call<{ text: string }>("POST", `${ds(id)}/context/text`, { base, context, lose }),
  /** At most 40 tables: that is one request to the AI. */
  describe: (id: string, runId: string, tables: string[]) => call<Described>("POST", `${ds(id)}/describe`, { runId, tables }),
  updateFiles: (id: string, b: { items?: FileItem[]; remove?: string[]; enrich?: boolean; lose?: string[] }) => call<DatasourceDetail>("POST", `${ds(id)}/files`, b),
  /** `lose`: the tables whose changes from the SQL Editor the person agreed to lose. Without it the engine asks: WOULD_LOSE. */
  refreshSource: (id: string, lose: string[] = []) => call<DatasourceDetail & { changes?: Changes; /** MongoDB: "/admin" in a string of before now means every database. */ moved?: Moved | null }>("POST", `${ds(id)}/refresh`, { lose }),
  undoLoad: (id: string, lose: string[]) => call<DatasourceDetail>("POST", `${ds(id)}/undo-load`, { lose }),
  deleteSource: (id: string) => call<void>("DELETE", ds(id)),
  previewFile: (path: string, taken: string[], delimiter?: string, encoding?: string) =>
    call<FilePreview[]>("POST", "/files/preview", { path, taken, delimiter, encoding }),

  /** Starter questions, made without the AI. */
  suggestions: (id: string, schemas: string[] = []) => call<Starters>("GET", `${ds(id)}/suggestions?${new URLSearchParams(schemas.map((s) => ["schemas", s]))}`),
  /** Asks the AI for them. The engine keeps them. */
  suggest: (id: string, runId: string, schemas: string[] = []) => call<Starters>("POST", `${ds(id)}/suggestions`, { runId, schemas }),
  quality: (source = "") => call<QualityPage>("GET", `/quality?${new URLSearchParams({ source })}`),
  resolveAnswer: (chat: string, id: string, resolved: boolean) => call<void>("POST", "/quality/resolved", { chat, id, resolved }),
  verify: (id: string, question: string, sql: string, replaces = "") => call<void>("POST", `${ds(id)}/verified`, { question, sql, replaces }),
  removeVerified: (id: string, question: string) => call<void>("DELETE", `${ds(id)}/verified`, { question }),
  /** The first rows of a query, before it is saved. Read-only. */
  previewVerified: (id: string, sql: string, runId: string) => call<Rows>("POST", `${ds(id)}/verified/preview`, { sql, runId }),
  /** Asks the AI. */
  testVerified: (id: string, question: string, runId: string) => call<VerifiedTest>("POST", `${ds(id)}/verified/test`, { question, runId }),
  addHint: (id: string, text: string) => call<void>("POST", `${ds(id)}/hints`, { text }),
  /** Asks the AI. Nothing is saved, and what does not work is left out. */
  suggestTerms: (id: string, runId: string, schemas: string[]) => call<{ terms: Suggestion[]; dropped: number }>("POST", `${ds(id)}/terms/suggest`, { runId, schemas }),
  setTerm: (id: string, b: { name: string; description: string; sql: string; tables: string[]; /** Its name before. */ replaces?: string }) => call<void>("PUT", `${ds(id)}/terms`, b),
  cancel: (runId: string) => call<void>("POST", `/cancel/${runId}`),

  chats: (q = "") => call<Chat[]>("GET", `/conversations?q=${encodeURIComponent(q)}`),
  chat: (id: string) => call<Chat & { messages: Message[] }>("GET", `/conversations/${id}`),
  saveChat: (id: string, b: { source: string; title: string; messages: Message[] }) => call<Chat>("PUT", `/conversations/${id}`, b),
  patchChat: (id: string, b: { title?: string; pinned?: boolean }) => call<Chat>("PATCH", `/conversations/${id}`, b),
  deleteChat: (id: string) => call<void>("DELETE", `/conversations/${id}`),

  databases: (id: string, refresh = false) => call<Database[]>("GET", `${ds(id)}/databases?refresh=${refresh}`),
  schema: (id: string, { refresh = false, database = "", system = "" } = {}) => call<Schema>("GET", `${ds(id)}/schema?${new URLSearchParams({ refresh: String(refresh), database, system })}`),
  fields: (id: string, table: string, database = "") => call<TableInfo>("GET", `${ds(id)}/fields?${new URLSearchParams({ table, database })}`),
  setReadOnly: (id: string, database: string, on: boolean) => call<DatasourceDetail>("POST", `${ds(id)}/read-only`, { database, on }),
  /** `at`: only the statement at this place in the text. */
  run: (id: string, b: { sql: string; at?: number; runId: string; maxRows: number } & RunsIn & Partial<Agreed>) => call<RunAnswer>("POST", `${ds(id)}/run`, b),
  plan: (id: string, b: { sql: string; at?: number; runId: string } & RunsIn) => call<Rows>("POST", `${ds(id)}/plan`, b),
  format: (id: string, sql: string) => call<{ sql: string; skipped: number }>("POST", `${ds(id)}/format`, { sql }),
  routines: (id: string, database = "") => call<Routine[]>("GET", `${ds(id)}/objects/routines?${new URLSearchParams({ database })}`),
  indexes: (id: string, database = "") => call<IndexInfo[]>("GET", `${ds(id)}/objects/indexes?${new URLSearchParams({ database })}`),
  structure: (id: string, schema: string, name: string, database = "") => call<Structure>("GET", `${ds(id)}/structure?${new URLSearchParams({ schema, name, database })}`),
  definition: (id: string, routine: string, database = "") => call<{ create: string }>("GET", `${ds(id)}/definition?${new URLSearchParams({ id: routine, database })}`),
  tableRows: (id: string, b: { database?: string; schema: string; name: string; maxRows: number; runId: string }) => call<EditableRows>("POST", `${ds(id)}/table-rows`, b),
  editRows: (id: string, b: { database?: string; schema: string; name: string; edits: RowEdit[]; runId: string } & Partial<Agreed>) => call<RunAnswer>("POST", `${ds(id)}/edits`, b),
  assist: (id: string, b: { action: "write" | "explain" | "fix"; sql?: string; prompt?: string; error?: string; schemas?: string[]; runId: string }) =>
    call<{ sql: string | null; text: string }>("POST", `${ds(id)}/assist`, b),
  history: (id: string) => call<HistoryEntry[]>("GET", `${ds(id)}/history`),
  saved: (id: string) => call<SavedQuery[]>("GET", `${ds(id)}/saved`),
  saveQuery: (id: string, b: { name: string; sql: string } & RunsIn, queryId?: string) =>
    queryId ? call<SavedQuery>("PUT", `${ds(id)}/saved/${queryId}`, b) : call<SavedQuery>("POST", `${ds(id)}/saved`, b),
  deleteQuery: (id: string, queryId: string) => call<void>("DELETE", `${ds(id)}/saved/${queryId}`),

  settings: () => call<AiSettings>("GET", "/settings"),
  saveProvider: (id: string, b: { apiKey: string; baseUrl?: string; /** The place of the server that the person said yes to. */ agreed?: "network" | "internet" }) => call<AiSettings>("PUT", `/settings/providers/${id}`, b),
  removeProvider: (id: string) => call<AiSettings>("DELETE", `/settings/providers/${id}`),
  setSourceRows: (rows: number) => call<AiSettings>("PUT", "/settings/source-rows", { rows }),
  matches: (id: string) => call<Match[]>("GET", `${ds(id)}/matches`),
  confirmMatch: ({ left, right }: Match) => call<void>("POST", "/matches", { left, right }),
  removeMatch: ({ left, right }: Match) => call<void>("POST", "/matches/remove", { left, right }),
  setDefaultModel: (model: string) => call<AiSettings>("PUT", "/settings/default-model", { model }),
};

export interface Turn { question: string; sql?: string; clarification?: string }

/** The events an endpoint sends while it works, one JSON object per line. */
async function* events(path: string, body: unknown) {
  const res = await send("POST", path, body);
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
  let text = "";
  for (;;) {
    const { done, value } = await reader.read().catch(() => ({ done: true, value: undefined }));
    text += value ?? "";
    const lines = text.split("\n");
    text = lines.pop()!;
    for (const line of lines) {
      const ev = JSON.parse(line);
      if (ev.type === "error") throw new ApiError(ev.message, ev.hint, ev.code);
      yield ev;
    }
    if (done) return;
  }
}

/** Asks a question. `onStep` hears each step of an investigation as it finishes. */
export async function ask(id: string, b: { question: string; history: Turn[]; others: string[]; sendTo?: SendTo; /** By source: those the person confirmed. The engine refuses a source with several without it. */ schemas: Record<string, string[]>; mode: "quick" | "agent"; runId: string }, onStep: (s: Step) => void): Promise<Result> {
  for await (const ev of events(`${ds(id)}/ask`, b)) {
    if (ev.type === "step") onStep(ev.step);
    else return ev.result;
  }
  throw new ApiError("The answer was cut off.", "Try again.", "ENGINE");
}

/** Writes a file: the rows given here, or with `sql` every row of that query. */
export async function exportFile(id: string, b: { path: string; runId: string } & RunsIn & ({ sql: string } | { columns: string[]; rows: Cell[][] }), onRows: (n: number) => void) {
  for await (const ev of events(`${ds(id)}/export`, b)) onRows(ev.rows);
}
