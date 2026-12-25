import { APP_NAME } from "@/lib/name";
import { ArrowRight, Check, Database, FileSpreadsheet, KeyRound, Sparkles } from "lucide-react";
import type { ReactNode } from "react";
import { api } from "./lib/api";
import { ai, currentSource, loadSources, view } from "./lib/state";
import { Header } from "./ui/header";
import { Button, cx, ErrorNote, useAction, type Icon } from "./ui/primitives";

function Step({ n, done, icon: I, title, text, children }: { n: number; done?: boolean; icon: Icon; title: string; text: string; children: ReactNode }) {
  return (
    <li className="flex gap-4 p-5">
      <span className={cx("grid size-9 shrink-0 place-items-center rounded-full", done ? "bg-accent text-on-accent" : "bg-accent-soft text-accent")}>
        {done ? <Check className="size-4" aria-label="Done" /> : <I className="size-4" />}
      </span>
      <div className="min-w-0 flex-1">
        <h2 className="text-base font-medium"><span className="sr-only">Step {n}: </span>{title}</h2>
        <p className="mt-0.5 text-sm text-muted">{text}</p>
        <div className="mt-3 flex flex-wrap gap-2">{children}</div>
      </div>
    </li>
  );
}

/** First start: nothing connected yet. */
export function Welcome() {
  const connected = ai.use()?.providers.filter((p) => p.connected) ?? [];
  const sample = useAction();
  return (
    <div className="flex h-full flex-col">
      <Header />
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[600px] px-8 pt-[7vh] pb-12">
          <h1 className="text-xl font-semibold tracking-[-0.01em]">Welcome to {APP_NAME}</h1>
          <p className="mt-1.5 text-base text-muted text-pretty">Ask your databases and spreadsheets questions in plain English, or write the SQL yourself. Two steps to set up.</p>
          <ol className="mt-7 divide-y rounded-xl border">
            <Step n={1} icon={KeyRound} done={connected.length > 0} title="Connect an AI model"
              text={connected.length ? `${connected.map((p) => p.name).join(", ")} is ready.` : "Use your own API key. It is encrypted on this computer and only sent to that provider."}>
              <Button variant={connected.length ? "secondary" : "primary"} onClick={() => view.set({ name: "settings", tab: "ai" })}>{connected.length ? "AI settings" : "Add an API key"}</Button>
            </Step>
            <Step n={2} icon={Database} title="Connect your data" text="A database, or CSV, Excel and JSON files. The AI can only read them. Only you can change data, in the SQL Editor, after you confirm.">
              <Button variant={connected.length ? "primary" : "secondary"} onClick={() => view.set({ name: "sources", add: true })}>Add a data source</Button>
              <Button icon={FileSpreadsheet} busy={sample.busy} onClick={() => sample.run(async () => {
                const { id } = await api.createSample();
                currentSource.set(id);
                await loadSources();
              })}>Try it with sample data</Button>
              {sample.error && <div className="w-full"><ErrorNote error={sample.error} /></div>}
            </Step>
          </ol>
          <p className="mt-5 flex items-start gap-2 text-sm text-muted">
            <Sparkles className="mt-0.5 size-4 shrink-0 text-accent" />
            <span>Your chats, settings and keys are stored on this computer. When you ask a question, your AI provider gets it with the names and descriptions of your tables and columns, some sample values, and the first rows of the result, personal data included. Nothing goes to the AI until you ask it for something, and with a model on this computer nothing leaves it.</span>
          </p>
          <button type="button" onClick={() => view.set({ name: "editor" })} className="mt-4 inline-flex items-center gap-1 text-sm text-accent hover:underline">
            The SQL Editor works without an API key <ArrowRight className="size-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}
