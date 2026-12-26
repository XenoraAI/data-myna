import { ChevronDown, FileCode2, Pencil, RotateCcw, Sparkles } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, toError, uid, type ApiError, type Datasource, type Starters } from "@/lib/api";
import { askIn, openChat, othersOf, sendToOf, stop, STOPPED, useOpenChats, voteOn } from "@/lib/chats";
import type { Message } from "@/lib/nlsql/types";
import { ai, chats, currentSource, goneName, loadSources, modelGone, openInEditor, sources, toastError, view } from "@/lib/state";
import { openings } from "@/sources/openings";
import { Header } from "@/ui/header";
import { Button, ErrorNote, IconButton, Menu, Spinner, useAction } from "@/ui/primitives";
import { modelName } from "./across";
import { ResultCard } from "./result-card";
import { Steps } from "./steps";
import { Composer, ModelPicker, SourcePicker } from "./composer";

/** Made on this computer from the names of the tables. The AI is asked only on a click. */
function Topics({ source, model, onAsk }: { source: string; model: string; onAsk: (q: string) => void }) {
  const [now, setNow] = useState<Starters>();
  const { busy, error, run } = useAction();
  useEffect(() => {
    let live = true;
    api.suggestions(source).then((r) => live && setNow(r), () => {}); // a nicety: without it the page still works
    return () => { live = false; };
  }, [source]);
  if (!now) return null;
  return (
    <div className="mt-9 space-y-6">
      <div className="grid grid-cols-2 gap-x-8 gap-y-6">
        {now.topics.map((t) => (
          <section key={t.name}>
            <h2 className="mb-1 text-xs text-faint">{t.name}</h2>
            <ul>{t.questions.map((q) => (
              <li key={q}><button type="button" onClick={() => onAsk(q)} className="-mx-2.5 w-[calc(100%+1.25rem)] rounded-lg px-2.5 py-1.5 text-left hover:bg-hover">{q}</button></li>
            ))}</ul>
          </section>
        ))}
      </div>
      {error && <ErrorNote error={error} />}
      <p className="flex flex-wrap items-center gap-2 text-xs text-muted">
        <Button small icon={Sparkles} busy={busy} onClick={() => run(async () => setNow(await api.suggest(source, uid())))}>{now.fromAi ? "Suggest other questions with AI" : "Suggest questions with AI"}</Button>
        Sends the names, descriptions and listed values of your tables and columns to {model}.
      </p>
    </div>
  );
}

function Question({ text, onEdit }: { text: string; onEdit?: () => void }) {
  return (
    <div className="group flex items-start justify-end gap-1">
      {onEdit && <IconButton label="Edit question" icon={Pencil} onClick={onEdit} className="mt-1.5 opacity-0 group-hover:opacity-100 focus-visible:opacity-100" />}
      <p className="selectable max-w-[80%] rounded-2xl bg-active px-4 py-2.5 text-base whitespace-pre-wrap wrap-anywhere">{text}</p>
    </div>
  );
}

function NeedsModel() {
  return (
    <div className="mb-3 flex items-center gap-3 rounded-xl bg-accent-soft px-4 py-3">
      <p className="flex-1">Questions need an AI model. Add your own API key to start.</p>
      <Button variant="primary" small onClick={() => view.set({ name: "settings", tab: "ai" })}>Add an API key</Button>
    </div>
  );
}

export function AskScreen({ chat, at }: { chat: string | null; at?: string }) {
  const open = useOpenChats();
  const list = sources.use() ?? [];
  const picked = currentSource.use();
  const settings = ai.use();
  const title = chats.use().find((c) => c.id === chat)?.title;
  const [text, setText] = useState("");
  const [agent, setAgent] = useState(false);
  const [picks, setPicks] = useState<string[]>([]); // more sources for a new chat
  const [editing, setEditing] = useState<number>();
  const [missing, setMissing] = useState<ApiError>();
  const scroller = useRef<HTMLDivElement>(null);
  const lastAnswer = useRef<HTMLElement>(null);
  const [target, setTarget] = useState(at); // shown first, until something new is asked

  useEffect(() => { if (chat) openChat(chat).catch((e) => setMissing(toError(e))); }, [chat]);

  const c = chat ? open[chat] : undefined;
  const messages = c?.messages ?? [];
  const sourceId = c?.source ?? picked ?? undefined;
  const source: Datasource | undefined = list.find((s) => s.id === sourceId);
  const others = chat ? othersOf(messages) : picks.filter((id) => id !== sourceId && list.some((s) => s.id === id));
  const all = [source, ...others.map((id) => list.find((s) => s.id === id))];
  const gone = all.includes(undefined);
  const sendTo = sendToOf(messages);
  // Chosen for this chat, whatever model the first source has.
  const chosen = sendTo && (sendTo.provider === "custom" || modelGone(settings, source?.llmConfigId ?? settings?.defaultModel)) && modelName(sendTo.model);
  const ref = source?.llmConfigId ?? settings?.defaultModel ?? "";
  const uses = settings?.providers.flatMap((p) => p.models).find((m) => m.id === ref)?.name ?? (modelGone(settings, ref) ? goneName(ref) : modelName(ref));
  const busy = !!c?.runId;
  const last = messages.at(-1);
  const waiting = !!last && "pending" in last;

  // A new question scrolls to the end. Its answer is shown from the first line.
  useEffect(() => {
    if (waiting) scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
    else lastAnswer.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [messages.length, waiting]);

  function send(question: string, from?: number, choice = sendTo, inSteps = agent) {
    if (!source || gone || busy || !question.trim()) return;
    const id = chat ?? uid();
    void askIn(id, source.id, question.trim(), inSteps && !others.length, from, others, choice);
    setText("");
    setEditing(undefined);
    setTarget(undefined);
    if (!chat) view.set({ name: "ask", chat: id });
  }

  const composer = (
    <Composer value={text} onChange={setText} onSend={() => send(text, editing)} onStop={() => chat && stop(chat)} busy={busy} agent={agent} onAgent={setAgent}
      placeholder={messages.length ? "Ask a follow-up" : agent ? "Ask why, compare, or predict" : `Ask about ${all.map((s) => s?.name).filter(Boolean).join(" and ") || "your data"}`}
      left={!chat && <SourcePicker list={list} value={sourceId} onChange={(id) => currentSource.set(id)} others={others} onOthers={setPicks} />}
      quickOnly={!!others.length} note={!!others.length && "Quick answers only: Investigate needs one data source. The table descriptions of all chosen sources go to the AI model shown here."}
      right={chosen ? <span className="px-2 text-xs text-muted">{chosen}, for this chat</span> : source && <ModelPicker value={source.llmConfigId} onChange={async (model) => {
        try {
          const full = await api.source(source.id);
          await api.updateSource(source.id, { settings: { ...full.settings, answers: { ...full.settings.answers, llmConfigId: model } } });
          await loadSources();
        } catch (e) { toastError(e); }
      }} />}
      editing={editing !== undefined} onCancelEdit={editing === undefined ? undefined : () => { setEditing(undefined); setText(""); }} />
  );

  if (!chat) {
    return (
      <div className="flex h-full flex-col">
        <Header />
        <div className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto max-w-[720px] px-8 pt-[13vh] pb-10">
            <h1 className="mb-5 text-xl font-semibold tracking-[-0.01em]">What would you like to know?</h1>
            {!settings?.defaultModel && <NeedsModel />}
            {source ? composer : (
              <div className="rounded-xl border p-5"><p className="mb-3 text-muted">Connect a database or add files, then ask about them here.</p>
                <Button variant="primary" onClick={() => view.set({ name: "sources", add: true })}>Add a data source</Button></div>
            )}
            {source && !others.length && <p className="mt-3 flex items-center gap-2 text-xs text-muted">Or look at the data yourself:<Button small icon={FileCode2} onClick={() => openInEditor(source.id, "")}>Open in SQL Editor</Button></p>}
            {source && !others.length && settings?.defaultModel && <Topics key={source.id} source={source.id} model={uses} onAsk={send} />}
          </div>
        </div>
      </div>
    );
  }

  const answer = (m: Extract<Message, { role: "assistant" }>, i: number) => {
    const question = messages[i - 1];
    const q = question?.role === "user" ? question.text : "";
    if ("pending" in m) return m.steps.length ? <Steps steps={m.steps} live /> : <Spinner label={others.length ? "Reading each source and matching the rows" : m.agent ? "Looking into it" : "Writing the query and reading your data"} />;
    if ("error" in m && m.code === STOPPED) {
      return (
        <div role="status" className="flex items-center gap-3 text-muted">
          <p>Stopped. There is no answer to this question.</p>
          {!gone && !busy && <Button small icon={RotateCcw} onClick={() => send(q, i - 1)}>Ask again</Button>}
        </div>
      );
    }
    if ("error" in m) {
      const quick = m.code === "UNSUPPORTED" && source?.connector === "mongodb"; // Investigate: trying again cannot help
      return (
        <ErrorNote error={{ message: m.error, hint: m.hint }}>
          {!gone && !busy && (quick ? <Button small variant="primary" onClick={() => { setAgent(false); send(q, i - 1, sendTo, false); }}>Ask in Quick</Button>
            : <Button small icon={RotateCcw} onClick={() => send(q, i - 1)}>Try again</Button>)}
        </ErrorNote>
      );
    }
    return <ResultCard r={m.result} question={q} several={!!others.length} source={gone ? undefined : source} chat={chat} id={m.id} vote={m.vote} onVote={(v) => voteOn(chat, m.id, v)} busy={busy} onAsk={(next) => send(next)} onRetry={(choice) => send(q, i - 1, choice)} />;
  };

  return (
    <div className="flex h-full flex-col">
      <Header line>
        <h1 className="min-w-0 truncate font-medium">{title}</h1>
        {all.map((s) => s && <span key={s.id} className="flex shrink-0 items-center gap-1.5 text-xs text-muted"><StatusLine source={s} /></span>)}
      </Header>
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto [scrollbar-gutter:stable_both-edges]">
        <div className="mx-auto max-w-[860px] space-y-7 px-8 py-7">
          {missing && <ErrorNote error={missing} />}
          {chat && !c && !missing && <Spinner label="Opening the chat" />}
          {messages.map((m, i) => m.role === "user"
            ? <Question key={m.id} text={m.text} onEdit={busy || gone ? undefined : () => { setText(m.text); setEditing(i); }} />
            : <article key={m.id} ref={(target ? m.id === target : i === messages.length - 1) ? lastAnswer : undefined} aria-live="polite" className="scroll-mt-5">{answer(m, i)}</article>)}
          {last?.role === "user" && !busy && !gone && <Button icon={RotateCcw} onClick={() => send(last.text, messages.length - 1)}>Get the answer</Button>}
        </div>
      </div>
      <div className="relative mx-auto w-full max-w-[860px] px-8 pb-5 before:pointer-events-none before:absolute before:inset-x-0 before:bottom-full before:h-6 before:bg-linear-to-t before:from-bg">
        {c && gone ? <p className="rounded-xl bg-active px-4 py-3 text-muted">{others.length ? "A" : "The"} data source of this chat was removed. You can still read it.</p> : composer}
      </div>
    </div>
  );
}

const StatusLine = ({ source }: { source: Datasource }) => (
  <Menu align="end" groups={[{ items: openings(source) }]} trigger={
    <button type="button" className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-hover hover:text-ink data-[state=open]:bg-hover"><span className="max-w-60 truncate">{source.name}</span><ChevronDown className="size-3 shrink-0" /></button>} />
);
