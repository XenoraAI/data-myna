// "Describe with AI" goes on while another tab or screen is shown, so it lives here and not in the page.
import { api, toError, uid, type ApiError, type Described } from "@/lib/api";
import { loadSources, toast } from "@/lib/state";
import { createStore } from "@/lib/store";

interface Job { runId: string; state: "running" | "stopped" | "failed" | "done"; error?: ApiError; result?: Described }

export const jobs = createStore<Record<string, Job>>({});
export const forgetJob = (id: string) => jobs.set(({ [id]: _gone, ...rest }) => rest);

export async function describe(id: string, name: string) {
  if (jobs.get()[id]?.state === "running") return; // never twice
  const runId = uid();
  const put = (job: Omit<Job, "runId">) => { if (jobs.get()[id]?.runId === runId) jobs.set((all) => ({ ...all, [id]: { runId, ...job } })); };
  jobs.set((all) => ({ ...all, [id]: { runId, state: "running" } }));
  try {
    const result = await api.describe(id, runId);
    put({ state: "done", result });
    if (result.described.length) toast(`${name}: descriptions added`);
    void loadSources().catch(() => {});
  } catch (e) {
    const error = toError(e);
    if (error.code === "CANCELLED") return put({ state: "stopped" });
    put({ state: "failed", error });
    toast(`${name} was not described`, true);
  }
}

/** The engine saves nothing after this. The AI's reply may still be on its way, so the page does not wait for it. */
export function stopDescribing(id: string) {
  const job = jobs.get()[id];
  if (job?.state !== "running") return;
  void api.cancel(job.runId).catch(() => {});
  jobs.set((all) => ({ ...all, [id]: { ...job, state: "stopped" } }));
}
