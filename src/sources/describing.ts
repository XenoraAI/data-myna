// "Describe with AI" goes on while another tab or screen is shown, so it lives here and not in the page.
import { api, toError, uid, type ApiError, type Described } from "@/lib/api";
import { loadSources, toast } from "@/lib/state";
import { createStore } from "@/lib/store";

/** result: also of a job that goes on or failed, because each request is saved by itself. */
interface Job { runId: string; state: "running" | "stopped" | "failed" | "done"; tables: string[]; asked: number; error?: ApiError; result?: Described }

export const jobs = createStore<Record<string, Job>>({});
export const forgetJob = (id: string) => jobs.set(({ [id]: _gone, ...rest }) => rest);
/** What the engine puts into one request to the AI. */
export const AT_ONCE = 40;

export async function describe(id: string, name: string, tables: string[]) {
  if (jobs.get()[id]?.state === "running") return; // never twice
  const runId = uid();
  const running = () => jobs.get()[id]?.runId === runId && jobs.get()[id].state === "running";
  const put = (job: Partial<Job>) => { if (jobs.get()[id]?.runId === runId) jobs.set((all) => ({ ...all, [id]: { ...all[id], ...job } })); };
  jobs.set((all) => ({ ...all, [id]: { runId, state: "running", tables, asked: 0 } }));
  try {
    let result: Described | undefined;
    for (let i = 0; i < tables.length && running(); i += AT_ONCE) {
      const now = await api.describe(id, runId, tables.slice(i, i + AT_ONCE));
      result = { ...now, described: [...(result?.described ?? []), ...now.described] };
      put({ result, asked: i + AT_ONCE });
    }
    if (running()) put({ state: "done" });
    if (result?.described.length) toast(`${name}: descriptions added`);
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
