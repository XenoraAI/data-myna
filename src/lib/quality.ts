// What the Quality page shows, and the tests it runs. They go on while another screen is shown, so they live here.
import { api, toError, uid, type ApiError, type QualityPage, type VerifiedTest } from "./api";
import { ai, toastError } from "./state";
import { createStore } from "./store";

export const quality = createStore<QualityPage | null>(null); // null: still loading
/** Only what is about this source. "": all. */
export const onlySource = createStore("");

export async function loadQuality() {
  const source = onlySource.get();
  const page = await api.quality(source);
  if (source === onlySource.get()) quality.set(page);
}

/** The model that answers questions about a source, in words. */
export function modelLabel(ref: string | null | undefined) {
  return ref ? ai.get()?.providers.flatMap((p) => p.models).find((m) => m.id === ref)?.name ?? ref.slice(ref.indexOf("/") + 1) : "";
}

export interface ToTest { source: string; question: string }
interface Testing { list: ToTest[]; at: number; runId: string }
export const testing = createStore<Testing | null>(null);
export const testError = createStore<ApiError | null>(null);

const keep = ({ source, question }: ToTest, test: VerifiedTest) => quality.set((p) => p && ({
  ...p, verified: p.verified.map((s) => (s.source !== source ? s : { ...s, questions: s.questions.map((v) => (v.question === question ? { ...v, test } : v)) })),
}));

/** One after the other. Each asks the AI, so it starts only from the dialog that says how often. */
export async function startTests(list: ToTest[]) {
  if (testing.get() || !list.length) return;
  testError.set(null);
  for (let at = 0; at < list.length; at++) {
    const runId = uid();
    testing.set({ list, at, runId });
    try {
      const test = await api.testVerified(list[at].source, list[at].question, runId);
      if (testing.get()?.runId !== runId) return; // stopped
      keep(list[at], test);
    } catch (e) {
      if (testing.get()?.runId !== runId) return;
      testError.set(toError(e)); // the AI or the database can't be reached: the next one would not go better
      break;
    }
  }
  testing.set(null);
}

export function stopTests() {
  const now = testing.get();
  testing.set(null);
  if (now) void api.cancel(now.runId).catch(toastError);
}
