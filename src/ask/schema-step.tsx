// Before the first question of a chat (or of Ask AI in a query tab): which schemas it may use, and what makes answers clean.
import { Check, Info, Layers, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, type Datasource } from "@/lib/api";
import type { Scopes } from "@/lib/nlsql/types";
import { view } from "@/lib/state";
import { createSavedStore } from "@/lib/store";
import { Button, Checkbox, IconButton, Input } from "@/ui/primitives";
import { Chip } from "./composer";
import { inWords, kindOf, label, look, noteFor, type Facts } from "./scope";

/** What is ticked and not confirmed yet, so that a look at another screen does not lose it. */
const ticked = new Map<string, Record<string, string[]>>();
export const forgetTicks = (at: string) => { ticked.delete(at); };
/** The notes a person closed: what they were about. Something else, and the note is back. */
const closed = createSavedStore<Record<string, string>>("schema-notes", {});

function Note({ s, use }: { s: Datasource; use: string[] }) {
  const [facts, setFacts] = useState<Facts>();
  const hidden = closed.use()[s.id];
  useEffect(() => {
    let live = true;
    api.schemaFacts(s.id).then((f) => live && setFacts(f), () => {}); // a nicety: the choice works without it
    return () => { live = false; };
  }, [s.id, s.updatedAt]);
  if (!facts || use.length < 2) return null;
  const { text, ready, missing } = noteFor(s, facts, use);
  if (ready) return <p className="flex items-center gap-1.5 text-xs text-muted"><Check className="size-3.5 text-good" />Ready: the tables are described and linked.</p>;
  if (hidden === text) return null;
  return (
    <div role="note" className="flex items-start gap-2.5 rounded-lg bg-accent-soft px-3 py-2.5">
      <Info className="mt-0.5 size-4 shrink-0 text-accent" />
      <div className="flex min-w-0 flex-1 flex-wrap items-start gap-2"><p className="selectable min-w-0 flex-[1_1_16rem] text-sm">{text}</p>
      <Button small onClick={() => view.set({ name: "sources", id: s.id, part: "tables", missing })}>{s.connector === "mongodb" ? "Collections" : "Tables"} and context</Button></div>
      <IconButton label="Close this note" icon={X} onClick={() => closed.set((all) => ({ ...all, [s.id]: text }))} />
    </div>
  );
}

const MANY = 10;

/** `at`: the chat or tab. `was`: what is confirmed there, or was the last time. `start`: ticked at first, in place of that. */
export function SchemaStep({ at, sources, was, start, before, waiting, focus, onUse, onCancel }: {
  at: string; sources: Datasource[]; was: Scopes; start?: Record<string, string[]>; /** Why it is asked again. */ before?: string; /** The question that is sent afterwards. */ waiting?: string;
  /** Goes up each time the keyboard should come here. */ focus: number; onUse: (chosen: Scopes) => void; onCancel?: () => void;
}) {
  const names = (s: Datasource) => s.schemas.map((x) => x.name);
  const [ticks, setTicks] = useState<Record<string, string[]>>(() => ticked.get(at) ?? {});
  const [find, setFind] = useState("");
  const [none, setNone] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const of = (s: Datasource) => (ticks[s.id] ?? start?.[s.id] ?? was[s.id]?.use ?? []).filter((n) => names(s).includes(n));
  const put = (s: Datasource, use: string[]) => { setNone(false); setTicks((t) => { const next = { ...t, [s.id]: use }; ticked.set(at, next); return next; }); };
  const words = new Set(sources.map(kindOf)), kind = words.size === 1 ? [...words][0] : "schema";
  useEffect(() => {
    if (!focus) return;
    const boxes = [...form.current!.querySelectorAll<HTMLElement>("input[type=checkbox]")];
    (sources.every((s) => of(s).length) ? form.current!.querySelector<HTMLElement>("[type=submit]") : boxes[0])?.focus();
    form.current!.scrollIntoView({ block: "nearest" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus]);
  const use = () => {
    if (sources.some((s) => !of(s).length)) { setNone(true); return; }
    ticked.delete(at);
    onUse(Object.fromEntries(sources.map((s) => [s.id, { use: of(s), of: names(s) }])));
  };
  return (
    <form ref={form} aria-label={`Choose the ${kind}s`} onSubmit={(e) => { e.preventDefault(); use(); }} onKeyDown={(e) => { if (e.key === "Escape" && onCancel) { e.stopPropagation(); onCancel(); } }}
      className="mb-3 space-y-3 rounded-2xl border border-strong bg-panel px-4 py-3.5 shadow-card">
      <div>
        <h2 className="font-medium">Which {kind}s may {at.startsWith("tab ") ? "Ask AI" : "your questions"} use?</h2>
        {before && <p className="text-sm">{before}</p>}
        <p className="text-xs text-muted">The AI gets to know only these. You confirm this once for {at.startsWith("tab ") ? "this query tab" : "this chat"}, and can change it later.</p>
      </div>
      {sources.map((s) => {
        const all = s.schemas, now = of(s), noun = s.connector === "mongodb" ? "collection" : "table", { gone, added } = look(s, was[s.id]);
        const shown = all.filter((x) => x.name.toLowerCase().includes(find.trim().toLowerCase()));
        return (
          <fieldset key={s.id} className="min-w-0 space-y-2">
            <legend className={sources.length > 1 ? "text-sm font-medium" : "sr-only"}>{s.name}</legend>
            {!!gone.length && <p className="text-sm text-warn">{inWords(gone)} {gone.length === 1 ? "has" : "have"} no selected {noun}s any more.</p>}
            {!!added.length && <p className="text-sm">New since the last choice, and not used until you tick {added.length === 1 ? "it" : "them"}: {inWords(added)}.</p>}
            <div className="flex items-center gap-4">
              <Checkbox label={`All ${kindOf(s)}s${sources.length > 1 ? ` of ${s.name}` : ""}`} checked={now.length === all.length} some={!!now.length} onChange={(on) => put(s, on ? names(s) : [])}><span className="font-medium">All {kindOf(s)}s</span></Checkbox>
              {all.length > MANY && sources.length === 1 && <Input type="search" aria-label={`Find a ${kindOf(s)}`} placeholder={`Find a ${kindOf(s)}`} value={find} onChange={(e) => setFind(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") e.preventDefault(); }} className="ml-auto h-7! max-w-56 min-w-0" />}
            </div>
            <div className="grid max-h-44 grid-cols-2 gap-x-6 gap-y-1.5 overflow-y-auto border-t py-2 pl-0.5">
              {shown.map((x) => (
                <Checkbox key={x.name} label={`${x.name}${sources.length > 1 ? `, ${s.name}` : ""}`} checked={now.includes(x.name)} onChange={(on) => put(s, names(s).filter((n) => (n === x.name ? on : now.includes(n))))}>
                  <span className="flex gap-2"><span className="truncate" title={x.name}>{x.name}</span><span className="shrink-0 text-xs leading-5 text-muted tabular-nums">{x.tables.toLocaleString()} {noun}{x.tables === 1 ? "" : "s"}</span></span>
                </Checkbox>
              ))}
              {!shown.length && <p className="text-muted">No {kindOf(s)} matches.</p>}
            </div>
            <Note s={s} use={now} />
          </fieldset>
        );
      })}
      <div className="flex items-center gap-2">
        <Button type="submit" variant="primary">Use these {kind}s</Button>
        {onCancel && <Button onClick={() => { ticked.delete(at); onCancel(); }}>Cancel</Button>}
        {none ? <p role="alert" className="text-sm text-bad">Tick at least one {kind}{sources.length > 1 ? " of each data source" : ""}.</p>
          : waiting && <p className="min-w-0 truncate text-xs text-muted" title={waiting}>Then your question is sent: {waiting}</p>}
      </div>
    </form>
  );
}

/** After confirming: what is chosen, and the way to change it. */
export function SchemaChip({ sources, scopes, onClick }: { sources: Datasource[]; scopes: Scopes; onClick: () => void }) {
  const need = sources.some((s) => look(s, scopes[s.id]).need), [s] = sources, kind = kindOf(s);
  const said = need ? `Choose ${kind}s` : sources.length > 1 ? `Schemas of ${sources.length} sources` : label(s, scopes[s.id].use);
  return <Chip aria-label={need ? said : `Change the ${kind}s: ${said}`} title={need ? undefined : sources.map((x) => `${x.name}: ${scopes[x.id].use.join(", ")}`).join("\n")} onClick={onClick}><Layers className="size-3.5 shrink-0" /><span className="truncate">{said}</span></Chip>;
}
