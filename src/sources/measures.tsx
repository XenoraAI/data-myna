// What belongs to no single table: how something is calculated, rules for every question, and other names for values.
import { Plus, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Matches } from "@/ask/across";
import { api } from "@/lib/api";
import type { Match } from "@/lib/nlsql/types";
import { toastError, view } from "@/lib/state";
import { Button, Field, IconButton, Input, Select } from "@/ui/primitives";
import { ruleText, type Draft, type Metric, type Problem } from "./context";

type Change = (f: (d: Draft) => Draft) => void;
const swap = <T,>(all: T[], i: number, by: T) => all.map((x, k) => (k === i ? by : x));

export function MeasuresAndRules({ id, d, busy, problems, onChange }: { id: string; d: Draft; busy: boolean; problems: Problem[]; onChange: Change }) {
  const wrong = (at: string) => problems.find((p) => p.at === at)?.text;
  const setMetric = (i: number, name: string, m: Metric) => onChange((x) => ({ ...x, metrics: swap(x.metrics, i, [name, m]) }));
  const verified = d.context.verified_queries?.length ?? 0, tables = Object.keys(d.context.tables);
  return (
    <div className="space-y-6">
      <fieldset disabled={busy} className="min-w-0 space-y-6">
        <section className="space-y-3">
          <div><h2 className="font-medium">Measures</h2><p className="text-muted">How a number is calculated, so that “revenue” always means the same.</p></div>
          {d.metrics.map(([name, m], i) => (
            <div key={i} role="group" aria-label={name || "New measure"} className="space-y-3 rounded-xl border p-4">
              <div className="flex items-end gap-2">
                <Field label="Name" className="min-w-0 flex-1">{(f) => <Input id={f} autoFocus={!name && !m.sql} value={name} placeholder="revenue" onChange={(e) => setMetric(i, e.target.value, m)} />}</Field>
                <IconButton label={`Remove ${name || "this measure"}`} icon={X} onClick={() => onChange((x) => ({ ...x, metrics: x.metrics.filter((_, k) => k !== i) }))} />
              </div>
              <Field label="How it is calculated, in SQL">{(f) => <textarea id={f} rows={2} spellCheck={false} value={m.sql ?? ""} placeholder="sum(order_amount)" onChange={(e) => setMetric(i, name, { ...m, sql: e.target.value })} className="field font-mono text-xs!" />}</Field>
              <Field label="What it means">{(f) => <Input id={f} value={m.description ?? ""} placeholder="Order value, without cancelled orders" onChange={(e) => setMetric(i, name, { ...m, description: e.target.value })} />}</Field>
              <Field label="Tables it uses">{(f) => (
                <div className="flex flex-wrap items-center gap-1.5">
                  {(m.tables ?? []).map((t) => <span key={t} className="inline-flex max-w-full items-center gap-1 rounded-md border pl-2 font-mono text-xs"><span className="truncate">{t}</span><IconButton label={`Without ${t}`} icon={X} onClick={() => setMetric(i, name, { ...m, tables: m.tables!.filter((x) => x !== t) })} /></span>)}
                  <Select id={f} className="w-48" value="" onChange={(e) => setMetric(i, name, { ...m, tables: [...(m.tables ?? []), e.target.value] })}>
                    <option value="">Add one…</option>{tables.filter((t) => !m.tables?.includes(t)).map((t) => <option key={t} value={t}>{t}</option>)}
                  </Select>
                </div>
              )}</Field>
              {wrong(`metric ${i}`) && <p role="alert" className="text-xs text-bad">{wrong(`metric ${i}`)}</p>}
            </div>
          ))}
          <Button icon={Plus} onClick={() => onChange((x) => ({ ...x, metrics: [...x.metrics, ["", {}]] }))}>Add a measure</Button>
        </section>
        <section className="space-y-3 border-t pt-5">
          <div><h2 className="font-medium">Rules</h2><p className="text-muted">They apply to every question, like the Instructions on the Answers tab, so write a rule in one of the two places. Hints that you add on the Quality page are here too.</p></div>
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
      <MatchesWithOthers id={id} />
    </div>
  );
}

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
