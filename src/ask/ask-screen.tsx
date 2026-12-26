import { ChevronDown, FileCode2, Pencil, RotateCcw, Sparkles } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, toError, uid, type ApiError, type Datasource, type Starters } from "@/lib/api";
import { askIn, confirmed, lastScopes, openChat, othersOf, sendToOf, stop, STOPPED, typed, useOpenChats, voteOn } from "@/lib/chats";
import type { Message, Scopes, SendTo } from "@/lib/nlsql/types";
import { ai, chats, currentSource, goneName, loadSources, modelGone, openInEditor, sources, toastError, view } from "@/lib/state";
import { openings } from "@/sources/openings";
import { Header } from "@/ui/header";
import { Button, ErrorNote, IconButton, Menu, Spinner, useAction } from "@/ui/primitives";
import { modelName } from "./across";
import { ResultCard } from "./result-card";
import { forgetTicks, SchemaChip, SchemaStep } from "./schema-step";
import { inWords, kindOf, look, sameUse, scopesOf, several } from "./scope";
import { Steps } from "./steps";
import { Composer, ModelPicker, SourcePicker } from "./composer";

/** Made on this computer from the names of the tables. The AI is asked only on a click. */
function Topics({ source, model, schemas, onChoose, onAsk }: { source: string; model: string; schemas: string[]; /** Set while the schemas are not chosen yet. */ onChoose?: () => void; onAsk: (q: string) => void }) {
  const [now, setNow] = useState<Starters>();
  const { busy, error, run } = useAction();
  useEffect(() => {
    let live = true;
    api.suggestions(source, schemas).then((r) => live && setNow(r), () => {}); // a nicety: without it the page still works
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [source, schemas.join("\n")]);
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
        <Button small icon={Sparkles} busy={busy} onClick={() => (onChoose ? onChoose() : run(async () => setNow(await api.suggest(source, uid(), schemas))))}>{now.fromAi ? "Suggest other questions with AI" : "Suggest questions with AI"}</Button>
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
  const key = chat ?? "";
  const text = typed.use()[key] ?? "", setText = (t: string) => typed.set((all) => ({ ...all, [key]: t }));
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

  // ── the schemas that questions may use: confirmed once per chat, before anything goes to the AI ──
  const scopes: Scopes = { ...scopesOf(messages), ...confirmed.use()[key] }, before = lastScopes.use();
  const asks = all.filter((s) => !!s && several(s)) as Datasource[], open_ = asks.filter((s) => look(s, scopes[s.id]).need);
  const [step, setStep] = useState<{ go?: Question; start?: Record<string, string[]>; before?: string }>();
  const [focus, setFocus] = useState(0);
  const stepShown = !!asks.length && !gone && (!!step || (!chat && !!open_.length));
  const choose = (why: NonNullable<typeof step> = {}) => { if (why.start) forgetTicks(`chat ${key}`); setStep(why); setFocus((n) => n + 1); };
  const words = (all: Scopes) => asks.filter((s) => all[s.id]).map((s) => `${asks.length > 1 ? `${s.name}: ` : ""}${all[s.id].use.join(", ")}`).join("; ");
  /** In words, if the question at this place was asked with other schemas than the chat has now. */
  const since = (at?: number) => {
    const m = at === undefined ? undefined : messages[at], was = m?.role === "user" ? m.schemas : undefined;
    return was && !open_.length && asks.some((s) => was[s.id] && !sameUse(was[s.id], scopes[s.id])) ? `It was asked with ${words(was)}. Now it uses ${words(scopes)}.` : undefined;
  };

  interface Question { text?: string; from?: number; choice?: SendTo; inSteps: boolean }
  function send(question: string, from?: number, choice = sendTo, inSteps = agent, now?: Scopes) {
    if (!source || gone || busy || !question.trim()) return;
    if (!now) {
      const go = { text: question === text ? undefined : question, from, choice, inSteps }, changed = editing === undefined && since(from);
      if (open_.length || changed) { choose({ go, before: changed || undefined }); return; }
    }
    const id = chat ?? uid(), use = now ?? scopes;
    void askIn(id, source.id, question.trim(), inSteps && !others.length, from, others, choice, Object.fromEntries(asks.map((s) => [s.id, use[s.id]])));
    confirmed.set(({ [key]: _asked, ...rest }) => rest);
    setText("");
    setEditing(undefined);
    setTarget(undefined);
    setStep(undefined);
    if (!chat) view.set({ name: "ask", chat: id });
  }
  function use(chosen: Scopes) {
    const now = { ...scopes, ...chosen }, go = step?.go;
    confirmed.set((all) => ({ ...all, [key]: now }));
    lastScopes.set((all) => ({ ...all, ...chosen }));
    setStep(undefined);
    if (go && (go.text ?? text).trim()) send(go.text ?? text, go.from, go.choice, go.inSteps, now);
    else document.querySelector<HTMLElement>("textarea[aria-label='Your question']")?.focus();
  }
  const news = !gone && !stepShown && all.flatMap((s) => {
    const was = s && scopes[s.id];
    if (!s || !was) return [];
    const { names, gone: lost, added } = look(s, was), noun = s.connector === "mongodb" ? "collections" : "tables";
    if (names.length === 1) return lost.length ? [`This chat used ${inWords(was.use)}. Now only ${names[0]} has selected ${noun}, so questions use that.`] : [];
    return [...(lost.length ? [`${inWords(lost)} ${lost.length === 1 ? "has" : "have"} no selected ${noun} any more. Choose the ${kindOf(s)}s again before the next question.`] : []),
      ...(added.length ? [`${inWords(added)} ${added.length === 1 ? "is" : "are"} new in ${s.name}, and not used in this chat.`] : [])];
  });

  const composer = <>
    {stepShown && <SchemaStep key={`${key} ${asks.map((s) => s.id)} ${step?.before ?? ""} ${Object.keys(step?.start ?? {})}`} at={`chat ${key}`} sources={asks} was={chat ? scopes : { ...before, ...scopes }} start={step?.start} before={step?.before} waiting={step?.go && (step.go.text ?? text)} focus={focus}
      onUse={use} onCancel={step && (chat || !open_.length) ? () => setStep(undefined) : undefined} />}
    {news && news.map((n) => <p key={n} role="status" className="mb-2 flex items-center gap-2 px-1 text-xs text-muted"><span>{n}</span>{!!asks.length && <Button small onClick={() => choose()}>Change</Button>}</p>)}
    <Composer value={text} onChange={setText} onSend={() => send(text, editing)} onStop={() => chat && stop(chat)} busy={busy} agent={agent} onAgent={setAgent}
      placeholder={messages.length ? "Ask a follow-up" : agent ? "Ask why, compare, or predict" : `Ask about ${all.map((s) => s?.name).filter(Boolean).join(" and ") || "your data"}`}
      left={<>{!chat && <SourcePicker list={list} value={sourceId} onChange={(id) => { currentSource.set(id); setStep(undefined); }} others={others} onOthers={(ids) => { setPicks(ids); setStep(undefined); }} />}
        {!!asks.length && !stepShown && !gone && <SchemaChip sources={asks} scopes={scopes} onClick={() => choose()} />}</>}
      quickOnly={!!others.length} note={!!others.length && "Quick answers only: Investigate needs one data source. The table descriptions of all chosen sources go to the AI model shown here."}
      right={chosen ? <span className="px-2 text-xs text-muted">{chosen}, for this chat</span> : source && <ModelPicker value={source.llmConfigId} onChange={async (model) => {
        try {
          const full = await api.source(source.id);
          await api.updateSource(source.id, { settings: { ...full.settings, answers: { ...full.settings.answers, llmConfigId: model } } });
          await loadSources();
        } catch (e) { toastError(e); }
      }} />}
      editing={editing !== undefined} since={since(editing)} onCancelEdit={editing === undefined ? undefined : () => { setEditing(undefined); setText(""); }} />
  </>;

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
            {source && !others.length && settings?.defaultModel && <Topics key={source.id} source={source.id} model={uses} schemas={open_.length ? [] : scopes[source.id]?.use ?? []} onChoose={open_.length ? () => choose() : undefined} onAsk={(q) => send(q)} />}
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
      const again = m.code === "CHOOSE_SCHEMAS" && !!asks.length; // the engine knows of a change that this page did not
      const quick = m.code === "UNSUPPORTED" && source?.connector === "mongodb"; // Investigate: trying again cannot help
      return (
        <ErrorNote error={{ message: m.error, hint: m.hint }}>
          {!gone && !busy && (again ? <Button small variant="primary" onClick={() => choose({ go: { text: q, from: i - 1, inSteps: agent } })}>Choose {kindOf(asks[0])}s</Button> : quick ? <Button small variant="primary" onClick={() => { setAgent(false); send(q, i - 1, sendTo, false); }}>Ask in Quick</Button>
            : <Button small icon={RotateCcw} onClick={() => send(q, i - 1)}>Try again</Button>)}
        </ErrorNote>
      );
    }
    const asked = question?.role === "user" ? question.schemas : undefined, part = asks.filter((s) => asked?.[s.id] && s.schemas.some((x) => !asked[s.id].use.includes(x.name)));
    const limited = part.length ? { said: `Only ${part.map((s) => `${inWords(asked![s.id].use)}${asks.length > 1 ? ` of ${s.name}` : ""}`).join(" and ")} ${part.length === 1 && asked![part[0].id].use.length === 1 ? "was" : "were"} searched.`, all: `Ask all ${kindOf(part[0])}s` } : undefined;
    return <ResultCard r={m.result} limited={limited} onAll={() => choose({ start: Object.fromEntries(asks.map((s) => [s.id, s.schemas.map((x) => x.name)])), go: { text: q, from: i - 1, inSteps: agent } })} question={q} several={!!others.length} source={gone ? undefined : source} chat={chat} id={m.id} vote={m.vote} onVote={(v) => voteOn(chat, m.id, v)} busy={busy} onAsk={(next) => send(next)} onRetry={(choice) => send(q, i - 1, choice)} />;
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
