import { api, type AiSettings, type Chat, type Datasource, toError } from "./api";
import { createSavedStore, createStore } from "./store";

export type View =
  | { name: "ask"; chat: string | null; /** The answer to show. */ at?: string }
  | { name: "editor" }
  | { name: "sources"; id?: string; add?: boolean; /** What to open in it. */ part?: "tables" }
  | { name: "quality"; tab?: "attention" | "verified" }
  | { name: "settings"; tab?: "ai" | "general" };

const shown = createStore<View>({ name: "ask", chat: null });
/** Set by a screen with changes that are not saved: what throws them away. */
let discard: (() => void) | null = null;
export const setUnsaved = (d: typeof discard) => { discard = d; };
/** Where the person wants to go, while they are asked about their changes. */
export const leaving = createStore<{ go: () => void } | null>(null);
/** Does it at once, or asks first when something is not saved. */
export function ifSaved(go: () => void) {
  if (discard) leaving.set({ go });
  else go();
}
export function leaveNow() {
  const to = leaving.get();
  discard?.();
  discard = null;
  leaving.set(null);
  to?.go();
}
export const view = { ...shown, set: (next: View) => ifSaved(() => shown.set(next)) };
export const sources = createStore<Datasource[] | null>(null); // null: still loading
export const chats = createStore<Chat[]>([]);
export const ai = createStore<AiSettings | null>(null);
/** A model that was chosen and is not there any more. The engine asks before another one takes its place. */
export const modelGone = (settings: AiSettings | null, ref?: string | null) =>
  !!settings && !!ref && !settings.providers.some((p) => p.connected && ref.startsWith(`${p.id}/`) && (p.id !== "custom" || p.models.some((m) => m.id === ref)));
/** The option that keeps such a model visible in a list. */
export const goneName = (ref: string) => `${ai.get()?.providers.flatMap((p) => p.models).find((m) => m.id === ref)?.name ?? ref.slice(ref.indexOf("/") + 1)} (not available)`;
/** Whether saved keys work: see electron/keys.ts. Null: not known yet. */
export const keys = createStore<Awaited<ReturnType<typeof window.desktop.keys>> | null>(null);
export const loadKeys = async () => keys.set(await window.desktop.keys());
/** The source that new questions and new query tabs start with. */
export const currentSource = createSavedStore<string | null>("source", null);
export const sidebar = createSavedStore("sidebar", true);
export const theme = createSavedStore<"system" | "light" | "dark">("theme", "system");
/** Said once to a screen: start something new. The number changes each time. */
export const newQuery = createStore<{ n: number; sql?: string; source?: string; chat?: string }>({ n: 0 });

export async function loadSources() {
  const list = await api.sources();
  sources.set(list);
  if (!list.some((s) => s.id === currentSource.get())) currentSource.set(list[0]?.id ?? null);
}
export const loadChats = async () => chats.set(await api.chats());
export const loadAi = async () => ai.set(await api.settings());

/** `chat`: the chat the query comes from, so that the editor can lead back to it. */
export function openInEditor(source: string, sql: string, chat?: string) {
  ifSaved(() => {
    newQuery.set({ n: newQuery.get().n + 1, sql, source, chat });
    view.set({ name: "editor" });
  });
}

// ── short messages at the top of the window ──
export interface Toast { id: number; text: string; bad?: boolean }
export const toasts = createStore<Toast[]>([]);
let next = 0;
export function toast(text: string, bad = false) {
  const id = ++next;
  toasts.set([{ id, text, bad }]);
  setTimeout(() => toasts.set((t) => t.filter((x) => x.id !== id)), bad ? 7000 : 3000);
}
export const toastError = (e: unknown) => {
  const { message, hint } = toError(e);
  toast(hint ? `${message} ${hint}` : message, true);
};
