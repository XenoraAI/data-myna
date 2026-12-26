// Open chats live here, not in the screen: an answer keeps coming while another chat or screen is shown.
import { api, ask, toError, uid, type Turn } from "./api";
import type { Message, Result, Scopes, SendTo, Vote } from "./nlsql/types";
import { loadChats, loadSources, toastError } from "./state";
import { createSavedStore, createStore } from "./store";

export interface OpenChat { source: string; messages: Message[]; runId?: string }

export const STOPPED = "CANCELLED";

const open = createStore<Record<string, OpenChat>>({});
export const useOpenChats = open.use;

/** The schemas confirmed for the next question of a chat, until it is asked. A new chat is "". */
export const confirmed = createStore<Record<string, Scopes>>({});
/** The last choice for each data source. A new chat starts with it filled in, and the person confirms it. */
export const lastScopes = createSavedStore<Scopes>("schemas", {});
/** What is typed and not sent yet. */
export const typed = createStore<Record<string, string>>({});

const patch = (id: string, change: (c: OpenChat) => Partial<OpenChat>) =>
  open.set((all) => (all[id] ? { ...all, [id]: { ...all[id], ...change(all[id]) } } : all));

export async function openChat(id: string) {
  if (open.get()[id]) return;
  const c = await api.chat(id);
  open.set((all) => ({ ...all, [id]: { source: c.source, messages: c.messages } }));
}

export function forgetChat(id: string) {
  const runId = open.get()[id]?.runId;
  if (runId) void api.cancel(runId).catch(() => {}); // not stop(): saving would bring the chat back
  open.set(({ [id]: _gone, ...rest }) => rest);
}

/** The other sources of a chat about several. They stay the same from its first question on. */
export const othersOf = (messages: Message[]) => { const first = messages[0]; return (first?.role === "user" && first.others) || []; };

/** The latest choice between the local and the cloud model. The engine asks again when it no longer fits. */
export const sendToOf = (messages: Message[]): SendTo | undefined => messages.reduce<SendTo | undefined>((found, m) => (m.role === "user" && m.sendTo) || found, undefined);

const planOf = (r: Result) => ((r.plan ?? r.sql ?? "").length > 20_000 ? undefined : r.plan ?? r.sql);

function historyOf(messages: Message[]): Turn[] {
  const turns: Turn[] = [];
  messages.forEach((m, i) => {
    const a = messages[i + 1];
    if (m.role === "user" && a?.role === "assistant" && "result" in a) turns.push({ question: m.text, sql: planOf(a.result), clarification: a.result.clarification });
  });
  return turns.slice(-6); // follow-ups such as "same for 2025" need the recent ones
}

async function save(id: string) {
  const c = open.get()[id];
  if (!c) return;
  const messages = c.messages.filter((m) => !("pending" in m));
  const first = messages.find((m) => m.role === "user");
  if (first?.role !== "user") return;
  const title = first.text.length > 80 ? `${first.text.slice(0, 79).trimEnd()}…` : first.text;
  await api.saveChat(id, { source: c.source, title, messages }).then(loadChats, toastError);
}

/** Asks in this chat (made if new). `from`: index of an earlier question to replace, with all that follows it. */
export async function askIn(id: string, source: string, question: string, agent: boolean, from?: number, others: string[] = [], sendTo?: SendTo, schemas: Scopes = {}) {
  const before = (open.get()[id]?.messages ?? []).slice(0, from);
  const answer = uid(), runId = uid();
  const put = (m: Message) => patch(id, (c) => ({ messages: c.messages.map((x) => (x.id === answer ? m : x)) }));
  open.set((all) => ({
    ...all, [id]: {
      source, runId, messages: [...before, { id: uid(), role: "user", text: question, ...(others.length ? { others } : {}), ...(sendTo ? { sendTo } : {}), ...(Object.keys(schemas).length ? { schemas } : {}) }, { id: answer, role: "assistant", pending: true, agent, steps: [] }],
    },
  }));
  void save(id);
  let reply: Message;
  try {
    const result = await ask(source, { question, history: historyOf(before), others, sendTo, schemas: Object.fromEntries(Object.entries(schemas).map(([s, { use }]) => [s, use])), mode: agent ? "agent" : "quick", runId }, (step) =>
      patch(id, (c) => ({ messages: c.messages.map((x) => (x.id === answer && "pending" in x ? { ...x, steps: [...x.steps, step] } : x)) })));
    reply = { id: answer, role: "assistant", result };
  } catch (e) {
    const { message, hint, code } = toError(e);
    reply = { id: answer, role: "assistant", error: message, hint, code };
  }
  if (open.get()[id]?.runId !== runId) return; // stopped, or the chat was removed
  put(reply);
  patch(id, () => ({ runId: undefined }));
  await save(id);
  void loadSources().catch(() => {}); // the source may have lost or regained its connection
}

export function voteOn(id: string, answer: string, vote?: Vote) {
  patch(id, (c) => ({ messages: c.messages.map((m) => (m.id === answer && "result" in m ? { ...m, vote } : m)) }));
  void save(id);
}

/** Shown as stopped at once. The engine ends the AI request and the query meanwhile, and what it still sends is not used. */
export function stop(id: string) {
  const runId = open.get()[id]?.runId;
  if (!runId) return;
  void api.cancel(runId).catch(() => {});
  patch(id, (c) => ({ runId: undefined, messages: c.messages.map((m) => ("pending" in m ? { id: m.id, role: "assistant", error: "Stopped.", code: STOPPED } : m)) }));
  void save(id);
}
