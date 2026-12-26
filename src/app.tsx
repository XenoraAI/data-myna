import { APP_NAME } from "@/lib/name";
import { useEffect, useState } from "react";
import { AskScreen } from "./ask/ask-screen";
import { EditorScreen } from "./editor/editor-screen";
import { toError, type ApiError } from "./lib/api";
import { chats, ifSaved, loadAi, loadChats, loadKeys, loadSources, newQuery, sidebar, sources, theme, toastError, view } from "./lib/state";
import { QualityScreen } from "./quality/quality-screen";
import { KeysBar } from "./settings/keys";
import { SettingsScreen } from "./settings/settings-screen";
import { Sidebar } from "./sidebar";
import { SourcesScreen } from "./sources/sources-screen";
import { TerminalPanel } from "./terminal/panel";
import { toggleTerminal } from "./terminal/state";
import { Button, cx, ErrorNote, Spinner, Toasts } from "./ui/primitives";
import { Welcome } from "./welcome";

function useTheme() {
  const chosen = theme.use();
  useEffect(() => {
    void window.desktop.setTheme(chosen);
    const dark = matchMedia("(prefers-color-scheme: dark)");
    const apply = () => document.documentElement.classList.toggle("dark", chosen === "dark" || (chosen === "system" && dark.matches));
    apply();
    dark.addEventListener("change", apply);
    return () => dark.removeEventListener("change", apply);
  }, [chosen]);
}

function command(name: string) {
  if (name === "ask") view.set({ name: "ask", chat: null });
  if (name === "editor") view.set({ name: "editor" });
  if (name === "sources") view.set({ name: "sources" });
  if (name === "quality") view.set({ name: "quality" });
  if (name === "add-source") view.set({ name: "sources", add: true });
  if (name === "settings") view.set({ name: "settings" });
  if (name === "sidebar") sidebar.set((s) => !s);
  if (name === "terminal") toggleTerminal();
  if (name === "new-query") {
    ifSaved(() => {
      newQuery.set({ n: newQuery.get().n + 1 });
      view.set({ name: "editor" });
    });
  }
}

export function App() {
  useTheme();
  const [state, setState] = useState<"starting" | "ready" | ApiError>("starting");
  const now = view.use();
  const list = sources.use();
  const hasChats = chats.use().length > 0;

  const start = (repair?: "" | "restore" | "empty") => {
    setState("starting");
    // Without an answer from the person it only asks for the engine; after a failure it starts another one.
    (repair === undefined ? Promise.resolve() : window.desktop.retryEngine(repair).then(() => {}, () => {}))
      .then(() => Promise.all([loadSources(), loadChats(), loadAi(), loadKeys()])).then(() => setState("ready"), (e) => setState(toError(e)));
  };
  useEffect(() => start(), []);
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const late = setTimeout(() => setSlow(state === "starting"), 4000);
    return () => clearTimeout(late);
  }, [state]);
  useEffect(() => window.desktop.on("command", command), []);
  useEffect(() => window.desktop.on("engine-restarted", () => { Promise.all([loadSources(), loadAi(), loadKeys()]).catch(toastError); }), []);

  if (state !== "ready") {
    return (
      <div className="drag grid h-full place-items-center">
        {state === "starting" ? <div className="space-y-2"><Spinner label={`Starting ${APP_NAME}`} />{slow && window.desktop.platform === "darwin" && <p className="text-muted">If macOS asks about “{APP_NAME} Safe Storage”, answer that first.</p>}</div> : (
          <div className="w-[440px] space-y-3"><ErrorNote error={state} />
            <div className="flex flex-wrap gap-2">
              {state.code === "DAMAGED" && <Button variant="primary" onClick={() => start("restore")}>Use the good copy</Button>}
              {state.code === "DAMAGED_NO_COPY" && <Button onClick={() => start("empty")}>Start with empty settings</Button>}
              <Button onClick={() => start("")}>Try again</Button>
              <Button variant="ghost" onClick={() => window.desktop.openDataFolder()}>Open the data folder</Button>
            </div></div>
        )}
      </div>
    );
  }
  const welcome = now.name === "ask" && !now.chat && !list?.length && !hasChats;
  return (
    <div className="flex h-full">
      <Sidebar />
      <main className="flex min-w-0 flex-1 flex-col border-l bg-bg">
        <KeysBar />
        <div className="relative min-h-0 flex-1">
          {now.name === "ask" && (welcome ? <Welcome /> : <AskScreen key={now.chat ?? "new"} chat={now.chat} at={now.at} />)}
          {/* Stays loaded: unsaved text, results and running queries survive a look at another screen. */}
          <div className={cx("h-full", now.name !== "editor" && "hidden")}><EditorScreen shown={now.name === "editor"} /></div>
          {now.name === "sources" && <SourcesScreen key={`${now.id}${now.add}${now.missing}`} id={now.id} add={now.add} part={now.part} adding={now.adding} />}
          {now.name === "quality" && <QualityScreen tab={now.tab ?? "attention"} />}
          {now.name === "settings" && <SettingsScreen tab={now.tab ?? "ai"} />}
        </div>
        <TerminalPanel />
      </main>
      <Toasts />
    </div>
  );
}
