// What belongs to no single table: what a word means, rules for every question, and other names for values.
import { ChevronRight, Plus, Sparkles, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Matches, modelName } from "@/ask/across";
import { inWords, kindOf, several } from "@/ask/scope";
import { api, type DatasourceDetail } from "@/lib/api";
import { lastScopes } from "@/lib/chats";
import type { Match } from "@/lib/nlsql/types";
import { ai, toastError, view } from "@/lib/state";
import { Button, Checkbox, cx, ErrorNote, Field, IconButton, Input, Select, Spinner } from "@/ui/primitives";
import { ruleText, type Draft, type Metric, type Problem } from "./context";
import { forgetSuggestions, stopSuggesting, suggestions, takeOut, type Suggestion } from "./suggesting";
import { nounOf } from "./table-picker";

type Change = (f: (d: Draft) => Draft) => void;
const swap = <T,>(all: T[], i: number, by: T) => all.map((x, k) => (k === i ? by : x));

/** A word and what it means. How it is calculated is for those who can write it. */
function TermFields({ name, m, mongo, tables, focus, onChange }: { name: string; m: Metric; mongo: boolean; tables: string[]; focus?: boolean; onChange: (name: string, m: Metric) => void }) {
  const [more, setMore] = useState(!!m.sql || !!m.tables?.length);
  return (
    <>
      <Field label="Term">{(f) => <Input id={f} autoFocus={focus} value={name} placeholder="Active employee" onChange={(e) => onChange(e.target.value, m)} />}</Field>
      <Field label="What it means, in plain words">{(f) => <Input id={f} value={m.description ?? ""} placeholder="Has no leaving date" onChange={(e) => onChange(name, { ...m, description: e.target.value })} />}</Field>
      <button type="button" aria-expanded={more} onClick={() => setMore(!more)} className="-ml-1 flex items-center gap-1 rounded-md px-1 text-xs text-muted hover:text-ink">
        <ChevronRight className={cx("size-3.5 transition-transform", more && "rotate-90")} />More: how it is calculated (optional)</button>
      {more && <>
        <Field label={mongo ? "How it is calculated, as in a MongoDB aggregation" : "How it is calculated, in SQL"} hint={mongo ? "For example the stages of a pipeline, as JSON." : "A calculation, or a condition such as: left_on is null."}>
          {(f) => <textarea id={f} rows={2} spellCheck={false} value={m.sql ?? ""} placeholder={mongo ? '{"$sum": "$amount"}' : "sum(order_amount)"} onChange={(e) => onChange(name, { ...m, sql: e.target.value })} className="field font-mono text-xs!" />}</Field>
        <Field label={mongo ? "Collections it uses" : "Tables it uses"}>{(f) => (
          <div className="flex flex-wrap items-center gap-1.5">
            {(m.tables ?? []).map((t) => <span key={t} className="inline-flex max-w-full items-center gap-1 rounded-md border pl-2 font-mono text-xs"><span className="truncate">{t}</span><IconButton label={`Without ${t}`} icon={X} onClick={() => onChange(name, { ...m, tables: m.tables!.filter((x) => x !== t) })} /></span>)}
            <Select id={f} className="w-48" value="" onChange={(e) => onChange(name, { ...m, tables: [...(m.tables ?? []), e.target.value] })}>
              <option value="">Add one…</option>{tables.filter((t) => !m.tables?.includes(t)).map((t) => <option key={t} value={t}>{t}</option>)}
            </Select>
          </div>
        )}</Field>
      </>}
    </>
  );
}

function OneSuggestion({ t, mongo, tables, onAccept, onRemove }: { t: Suggestion; mongo: boolean; tables: string[]; onAccept: (name: string, m: Metric) => void; onRemove: () => void }) {
  const [edit, setEdit] = useState<{ name: string; m: Metric }>();
  const now = edit ?? { name: t.name, m: { description: t.description, ...(t.sql ? { sql: t.sql } : {}), ...(t.tables.length ? { tables: t.tables } : {}) } };
  const empty = !now.name.trim() || !(now.m.description?.trim() || now.m.sql?.trim());
  return (
    <li aria-label={t.name} className="space-y-3 px-4 py-3">
      {edit ? <TermFields name={edit.name} m={edit.m} mongo={mongo} tables={tables} focus onChange={(name, m) => setEdit({ name, m })} /> : (
        <div className="selectable space-y-1 wrap-anywhere">
          <p><span className="font-medium">{t.name}</span>{t.description && <span className="text-muted">: {t.description}</span>}</p>
          {t.sql && <p className="font-mono text-xs">{t.sql}</p>}
          {!!t.tables.length && <p className="text-xs text-muted">Uses {inWords(t.tables)}</p>}
        </div>
      )}
      {t.check && <p className="text-xs"><span className="font-medium text-warn">Please check.</span> {t.check}</p>}
      <div className="flex gap-2">
        <Button small variant="primary" disabled={empty} aria-label={`Accept ${t.name}`} onClick={() => onAccept(now.name.trim(), now.m)}>Accept</Button>
        {!edit && <Button small aria-label={`Edit ${t.name}`} onClick={() => setEdit(now)}>Edit</Button>}
        <Button small variant="ghost" aria-label={`Remove ${t.name}`} onClick={onRemove}>Remove</Button>
      </div>
    </li>
  );
}

export interface Suggesting { /** The schemas are being chosen. */ picking: boolean; setPicking: (on: boolean) => void; /** Saves what is not saved, then asks the AI. */ start: (schemas: string[]) => void; dirty: boolean }

function Suggest({ s, d, busy, suggesting: { picking, setPicking, start, dirty }, onAccept }: { s: DatasourceDetail; d: Draft; busy: boolean; suggesting: Suggesting; onAccept: (name: string, m: Metric) => void }) {
  const job = suggestions.use()[s.id], settings = ai.use(), noun = nounOf(s.connector), kind = kindOf(s);
  const [ticked, setTicked] = useState<string[]>(() => (lastScopes.get()[s.id]?.use ?? []).filter((n) => s.schemas.some((x) => x.name === n)));
  const tables = Object.keys(d.context.tables), there = d.metrics.map(([n]) => n.trim().toLowerCase());
  const list = job?.terms.filter((t) => !there.includes(t.name.toLowerCase())) ?? [];
  if (!settings?.defaultModel) {
    return <p className="flex items-center gap-2 text-xs text-muted">With an AI model, the app can suggest terms.<Button small onClick={() => view.set({ name: "settings", tab: "ai" })}>AI settings</Button></p>;
  }
  if (job?.state === "running") {
    return <div role="status" className="flex items-center justify-between gap-4 rounded-xl bg-accent-soft px-4 py-3"><Spinner label="AI is looking for terms. This can take a minute. You can leave this page." /><Button small onClick={() => stopSuggesting(s.id)}>Stop</Button></div>;
  }
  const setup = job?.error?.code === "LLM_NOT_SET_UP" || job?.error?.code === "MODEL_GONE";
  const ask = () => (several(s) ? setPicking(true) : start([]));
  return (
    <div className="space-y-3">
      {job?.error && <ErrorNote error={job.error}><div className="flex shrink-0 items-center gap-2">{setup && <Button small onClick={() => view.set({ name: "settings", tab: "ai" })}>AI settings</Button>}<IconButton label="Close" icon={X} onClick={() => forgetSuggestions(s.id)} /></div></ErrorNote>}
      {job?.state === "stopped" && <p role="status" className="text-muted">Stopped. Nothing was added.</p>}
      {job?.state === "done" && (
        <section aria-label="Suggested terms" className="rounded-xl border">
          <div className="flex items-center gap-3 rounded-t-xl bg-sunken px-4 py-2">
            <p role="status" className="min-w-0 flex-1 text-xs text-muted">{list.length ? "Suggested by the AI. None is used before you accept it and save." : job.terms.length || job.taken ? "That was all." : `The AI found no new terms that work with your ${noun}s. You can write your own.`}
              {!!job.dropped && ` ${job.dropped} more ${job.dropped === 1 ? "was" : "were"} left out, because the calculation does not work with your ${noun}s.`}</p>
            <IconButton label="Close the suggestions" icon={X} onClick={() => forgetSuggestions(s.id)} />
          </div>
          {!!list.length && <ul className="divide-y">{list.map((t) => <OneSuggestion key={t.name} t={t} mongo={s.connector === "mongodb"} tables={tables} onRemove={() => takeOut(s.id, t.name)} onAccept={(name, m) => { onAccept(name, m); takeOut(s.id, t.name); }} />)}</ul>}
        </section>
      )}
      {picking && several(s) ? (
        <form aria-label={`Choose the ${kind}s`} onSubmit={(e) => { e.preventDefault(); setPicking(false); start(ticked); }} className="space-y-3 rounded-xl border px-4 py-3">
          <div><h3 className="font-medium">Which {kind}s may the AI look at?</h3><p className="text-xs text-muted">It gets to know only these.</p></div>
          <div className="grid max-h-44 grid-cols-2 gap-x-6 gap-y-1.5 overflow-y-auto pl-0.5">
            {s.schemas.map(({ name }) => <Checkbox key={name} label={name} checked={ticked.includes(name)} onChange={(on) => setTicked((all) => (on ? [...all, name] : all.filter((n) => n !== name)))}><span className="wrap-anywhere">{name}</span></Checkbox>)}
          </div>
          <div className="flex gap-2"><Button type="submit" small variant="primary" icon={Sparkles} disabled={busy || !ticked.length}>Suggest with AI</Button><Button small onClick={() => setPicking(false)}>Cancel</Button></div>
        </form>
      ) : <Button small icon={Sparkles} disabled={busy || !tables.length} onClick={ask}>{dirty ? "Save and suggest with AI" : job?.state === "done" ? "Suggest others with AI" : "Suggest with AI"}</Button>}
      <p className="text-xs text-muted">Uses 1 AI request. It sends the names, types and descriptions of your selected {noun}s, up to 8 listed values for each {noun === "table" ? "column" : "field"}, and your terms, rules and other names to {modelName(s.settings.answers?.llmConfigId ?? settings.defaultModel)}.{tables.length > 40 && ` It looks at 40 ${noun}s at most.`}</p>
    </div>
  );
}

export function BusinessTerms({ s, d, busy, problems, suggesting, onChange }: { s: DatasourceDetail; d: Draft; busy: boolean; problems: Problem[]; suggesting: Suggesting; onChange: Change }) {
  const wrong = (at: string) => problems.find((p) => p.at === at)?.text;
  const verified = d.context.verified_queries?.length ?? 0, tables = Object.keys(d.context.tables), mongo = s.connector === "mongodb";
  return (
    <div className="space-y-6">
      <fieldset disabled={busy} className="min-w-0 space-y-6">
        <section className="space-y-3">
          <div><h2 className="font-medium">Terms</h2><p className="text-muted">Words of your company and what they mean, so that “active employee” or “revenue” always means the same. The AI reads them with every question.</p></div>
          {d.metrics.map(([name, m], i) => (
            <div key={i} role="group" aria-label={name || "New term"} className="relative space-y-3 rounded-xl border p-4">
              <IconButton label={`Remove ${name || "this term"}`} icon={X} onClick={() => onChange((x) => ({ ...x, metrics: x.metrics.filter((_, k) => k !== i) }))} className="absolute top-2 right-2" />
              <TermFields name={name} m={m} mongo={mongo} tables={tables} focus={!name && !m.sql && !m.description} onChange={(n, now) => onChange((x) => ({ ...x, metrics: swap(x.metrics, i, [n, now]) }))} />
              {wrong(`metric ${i}`) && <p role="alert" className="text-xs text-bad">{wrong(`metric ${i}`)}</p>}
            </div>
          ))}
          <Button icon={Plus} onClick={() => onChange(withNewTerm)}>Add a term</Button>
          <Suggest s={s} d={d} busy={busy} suggesting={suggesting} onAccept={(name, m) => onChange((x) => ({ ...x, metrics: [...x.metrics, [name, m]] }))} />
        </section>
        <section className="space-y-3 border-t pt-5">
          <div><h2 className="font-medium">Rules</h2><p className="text-muted">One per line. They apply to every question, like the Instructions on the Answers tab, so write a rule in one of the two places. Hints that you add on the Quality page are here too.</p></div>
          {d.rules.map((r, i) => (
            <div key={i} className="flex items-center gap-2">
              <Input aria-label={`Rule ${i + 1}`} autoFocus={r === ""} value={ruleText(r)} placeholder="Revenue leaves out cancelled orders" onChange={(e) => onChange((x) => ({ ...x, rules: swap(x.rules, i, e.target.value) }))} />
              <IconButton label={`Remove rule ${i + 1}`} icon={X} onClick={() => onChange((x) => ({ ...x, rules: x.rules.filter((_, k) => k !== i) }))} />
            </div>
          ))}
          <Button icon={Plus} onClick={() => onChange((x) => ({ ...x, rules: [...x.rules, ""] }))}>Add a rule</Button>
        </section>
        <section className="space-y-3 border-t pt-5">
          <div><h2 className="font-medium">Other names for values</h2><p className="text-muted">When people type one thing and the data says another.</p></div>
          {d.aliases.map(([typed, stored], i) => (
            <div key={i}>
              <div className="flex items-center gap-2">
                <Input aria-label="People type" autoFocus={!typed && stored === ""} value={typed} placeholder="Bombay" onChange={(e) => onChange((x) => ({ ...x, aliases: swap(x.aliases, i, [e.target.value, stored]) }))} />
                <span className="shrink-0 text-muted">is stored as</span>
                <Input aria-label="Stored as" value={String(stored ?? "")} placeholder="Mumbai" onChange={(e) => onChange((x) => ({ ...x, aliases: swap(x.aliases, i, [typed, e.target.value]) }))} />
                <IconButton label={`Remove ${typed || "this name"}`} icon={X} onClick={() => onChange((x) => ({ ...x, aliases: x.aliases.filter((_, k) => k !== i) }))} />
              </div>
              {wrong(`alias ${i}`) && <p role="alert" className="mt-1 text-xs text-bad">{wrong(`alias ${i}`)}</p>}
            </div>
          ))}
          <Button icon={Plus} onClick={() => onChange((x) => ({ ...x, aliases: [...x.aliases, ["", ""]] }))}>Add a name</Button>
        </section>
      </fieldset>
      <section className="space-y-3 border-t pt-5">
        <div><h2 className="font-medium">Verified questions</h2><p className="text-muted">{verified ? `${verified} ${verified === 1 ? "question" : "questions"} with a query that you confirmed. Similar questions follow it.` : "None yet. Save a good answer as a verified question, and similar questions follow it."}</p></div>
        <Button onClick={() => view.set({ name: "quality", tab: "verified" })}>Open the Quality page</Button>
      </section>
      <MatchesWithOthers id={s.id} />
    </div>
  );
}

export const withNewTerm = (d: Draft): Draft => ({ ...d, metrics: [...d.metrics, ["", {}]] });

/** Which columns match those of other sources. The person confirmed each when asking about both. */
function MatchesWithOthers({ id }: { id: string }) {
  const [list, setList] = useState<Match[]>([]);
  useEffect(() => { api.matches(id).then(setList, toastError); }, [id]);
  if (!list.length) return null;
  return (
    <section className="max-w-[640px] space-y-3 border-t pt-5">
      <h2 className="font-medium">Matches with other sources</h2>
      <p className="text-muted">Used when you ask about both together. If you remove one, you are asked again.</p>
      <Matches list={list} onRemove={(m) => { api.removeMatch(m).then(() => setList((all) => all.filter((x) => x !== m)), toastError); }} />
    </section>
  );
}
