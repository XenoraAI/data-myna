export type Cell = string | number | boolean | null;

/** One tool call of an investigation. */
export interface Step {
  tool: "find_values" | "run_sql" | "forecast";
  input: Record<string, unknown>;
  summary?: string;
  sql?: string;
  row_count?: number;
  error?: string;
}

export interface Forecast {
  measure: string;
  column: string; // result column it extends
  /** The query whose rows it was made from, and those rows with the empty months. Forecasts of older chats lack these. */
  sql?: string;
  history?: { period: string; value: number }[];
  history_months?: number;
  kind?: "total" | "average" | "percent";
  grade?: "good" | "rough" | "poor"; // how far it was off on past months
  method: string;
  forecast: { period: string; value: number; lo: number; hi: number }[];
  range: string; // "80% prediction interval"
  backtest_mape_pct: number | null; // the average miss on past months, in %
  notes: string[];
}

/** For sources set to a local model: where the person lets this chat send them. */
export interface SendTo { provider: string; sources: string[]; model: string }

/** Two columns that hold the same thing, in two data sources. */
export interface Match { left: MatchEnd; right: MatchEnd }
export interface MatchEnd { source: string; name: string; column: string }
interface MatchedEnd { source: string; name: string; columns: string[]; /** Different values in it. */ total: number }

/** The schemas (MongoDB: databases) that a question may use. `of`: all there were when the person confirmed it. */
export interface Scope { use: string[]; of: string[] }
export type Scopes = Record<string, Scope>; // by data source

export interface Rows {
  sql: string;
  columns: string[];
  rows: Cell[][];
  rowCount: number;
  truncated: boolean;
  elapsedMs: number;
}

/** An answer: what the engine's /ask sends as {"type": "result"}. */
export interface Result extends Partial<Rows> {
  question: string;
  status: "ok" | "clarification_needed" | "match_needed" | "model_needed" | "failed";
  explanation?: string;
  assumptions?: string[];
  chart?: string | null; // the model's hint; the app checks it against the shape of the rows
  answer?: string;
  clarification?: string;
  error?: string;
  attempts: { attempt: number; error?: string }[];
  model?: string | null; // that answered it, "provider/model"
  used?: string[]; // the schemas its queries read, when the source has several
  terms?: string[]; // of the business context, that its queries use
  calculation?: { name: string; sql: string; tables: string[] } | null; // what it added up, counted or left out
  steps?: Step[];
  followUps?: string[];
  escalated?: { reason: string };
  forecasts?: Forecast[];
  // Of a question about several data sources:
  localOnly?: { id: string; name: string; /** in words */ model: string; gone: boolean }[]; // model_needed: sources set to a local model, or to one that is not connected. Nothing was sent yet
  localModel?: string | null; // model_needed: null when it is not connected
  cloud?: { provider: string; name: string; model: string } | null; // model_needed: where the question would go
  matches?: Match[]; // match_needed: the person confirms these first
  columnsOf?: Record<string, string[]>; // match_needed: what they can choose from, by source
  sources?: { id: string; name: string; table: string; sql: string; rowCount: number; elapsedMs: number; cut: boolean; used?: string[] }[];
  matched?: { left: MatchedEnd; right: MatchedEnd; found: number }[];
  warnings?: string[];
  currency?: string | null; // null: they differ
  plan?: string; // for follow-ups
}

export const REASONS = { number: "Wrong number", table: "Wrong table", misunderstood: "Did not understand", other: "Other" };
/** What the person thinks of an answer. It is saved with the chat, and never sent to the AI. */
export interface Vote { value: 1 | -1; reason?: keyof typeof REASONS; note?: string; /** Its query, or a corrected one, was saved as a verified question. */ saved?: boolean }

export type Message =
  | { id: string; role: "user"; text: string; /** More data sources that the chat is about. */ others?: string[]; sendTo?: SendTo; schemas?: Scopes }
  | { id: string; role: "assistant"; result: Result; vote?: Vote }
  | { id: string; role: "assistant"; error: string; hint?: string | null; code?: string }
  | { id: string; role: "assistant"; pending: true; agent: boolean; steps: Step[] };
