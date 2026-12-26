// Terms that the AI suggests. They stay here until the person accepts them, also while another screen is shown.
import { api, toError, uid, type ApiError } from "@/lib/api";
import { createSavedStore, createStore } from "@/lib/store";

export interface Suggestion { name: string; description: string; sql: string; tables: string[]; /** What to look at, because the AI guessed. */ check: string }
/** taken: one was accepted or removed. */
interface Job { runId: string; state: "running" | "stopped" | "failed" | "done"; terms: Suggestion[]; dropped: number; taken?: boolean; error?: ApiError }

export const suggestions = createStore<Record<string, Job>>({});
/** Sources whose box about terms was skipped, or seen once in the settings. */
export const termsSeen = createSavedStore<Record<string, true>>("terms-seen", {});

export const forgetSuggestions = (id: string) => suggestions.set(({ [id]: _gone, ...rest }) => rest);
const put = (id: string, job: Partial<Job>) => suggestions.set((all) => (all[id] ? { ...all, [id]: { ...all[id], ...job } } : all));
export const takeOut = (id: string, name: string) => put(id, { taken: true, terms: suggestions.get()[id].terms.filter((t) => t.name !== name) });

export async function suggest(id: string, schemas: string[]) {
  if (suggestions.get()[id]?.state === "running") return;
  const runId = uid(), mine = () => suggestions.get()[id]?.runId === runId && suggestions.get()[id].state === "running";
  suggestions.set((all) => ({ ...all, [id]: { runId, state: "running", terms: [], dropped: 0 } }));
  try {
    const found = await api.suggestTerms(id, runId, schemas);
    if (mine()) put(id, { state: "done", ...found });
  } catch (e) {
    const error = toError(e);
    if (mine()) put(id, error.code === "CANCELLED" ? { state: "stopped" } : { state: "failed", error });
  }
}

export function stopSuggesting(id: string) {
  const job = suggestions.get()[id];
  if (job?.state !== "running") return;
  void api.cancel(job.runId).catch(() => {});
  put(id, { state: "stopped" });
}
