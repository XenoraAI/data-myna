// Questions about several data sources: confirming which columns match, and how an answer was put together.
import { ChevronRight, FileCode2, Plus, X } from "lucide-react";
import { useState } from "react";
import { api } from "@/lib/api";
import type { Match, Result, SendTo } from "@/lib/nlsql/types";
import { openInEditor, view } from "@/lib/state";
import { Button, cx, ErrorNote, IconButton, Select, useAction } from "@/ui/primitives";
import { breakSql, SqlDetails } from "./sql";

const rows = (n: number) => `${n.toLocaleString()} ${n === 1 ? "row" : "rows"}`;

export const modelName = (ref: string) => ref.slice(ref.indexOf("/") + 1);

/** A source set to a local model, or to one that is not there any more: the person decides before anything goes to another provider. */
export function ChooseModel({ r, can, several, onChoose }: { r: Result; can: boolean; several: boolean; onChoose: (s: SendTo) => void }) {
  const cloud = r.cloud, sources = r.localOnly!.map((s) => s.id), names = r.localOnly!.map((s) => s.name).join(" and "), gone = r.localOnly!.some((s) => s.gone);
  return (
    <div className="max-w-[680px] space-y-4 rounded-xl border p-4">
      <div className="space-y-1">
        <p className="font-medium">{cloud ? `Send ${names} to ${cloud.name}?` : `Use the local model for ${names}?`}</p>
        <p className="text-muted">{r.localOnly!.map((s) => `${s.name} is set to ${s.model}${s.gone ? ", which is not available" : ""}. `)}
          {cloud && <>This question would go to {cloud.name} ({modelName(cloud.model)}), with the table descriptions{several && " of all chosen sources"} and the first rows of the result. </>}Nothing was sent yet.</p>
      </div>
      {can && <div className="flex flex-wrap gap-2">
        {r.localModel ? <Button variant="primary" onClick={() => onChoose({ provider: "custom", sources, model: r.localModel! })}>Use the local model {modelName(r.localModel)}</Button>
          : <Button variant="primary" onClick={() => view.set({ name: "settings", tab: "ai" })}>Open AI settings</Button>}
        {cloud && <Button onClick={() => onChoose({ provider: cloud.provider, sources, model: cloud.model })}>Send to {cloud.name} in this chat</Button>}
        {gone && r.localModel && <Button onClick={() => view.set({ name: "settings", tab: "ai" })}>Open AI settings</Button>}
      </div>}
    </div>
  );
}

/** Asks which columns hold the same thing. The answer is remembered for these two sources. */
export function ConfirmMatch({ r, can, onDone }: { r: Result; can: boolean; onDone: () => void }) {
  const [matches, setMatches] = useState(r.matches ?? []);
  const { busy, error, run } = useAction();
  const set = (i: number, side: "left" | "right", column: string) => setMatches((all) => all.map((m, k) => (k === i ? { ...m, [side]: { ...m[side], column } } : m)));
  return (
    <form className="max-w-[680px] space-y-4 rounded-xl border p-4" onSubmit={(e) => { e.preventDefault(); void run(async () => { for (const m of matches) await api.confirmMatch(m); onDone(); }); }}>
      <div>
        <p className="font-medium">Do these columns hold the same thing?</p>
        <p className="text-muted">Rows are put together where these values are equal. You are asked once; the answer is kept in the settings of both sources, under Measures and rules. Nothing was read yet.</p>
      </div>
      {matches.map((m, i) => (
        <div key={i} className="flex items-end gap-2">
          {(["left", "right"] as const).map((side) => (
            <label key={side} className="min-w-0 flex-1 space-y-1.5"><span className="block truncate text-xs text-muted">{m[side].name}</span>
              <Select value={m[side].column} disabled={!can} onChange={(e) => set(i, side, e.target.value)}>{(r.columnsOf?.[m[side].source] ?? [m[side].column]).map((c) => <option key={c}>{c}</option>)}</Select></label>
          ))}
          {matches.length > 1 && <IconButton label="Remove this match" icon={X} onClick={() => setMatches(matches.filter((_, k) => k !== i))} />}
        </div>
      ))}
      {error && <ErrorNote error={error} />}
      {can && <div className="flex gap-2">
        <Button type="submit" variant="primary" busy={busy}>Yes, use {matches.length === 1 ? "this" : "these"}</Button>
        <Button icon={Plus} disabled={busy} onClick={() => setMatches([...matches, matches[0]])}>Match on more</Button>
      </div>}
    </form>
  );
}

const columns = (m: Match) => <><span className="font-medium">{m.left.column}</span> in {m.left.name} = <span className="font-medium">{m.right.column}</span> in {m.right.name}</>;

/** The matches a source has with others, and a way to forget them. */
export function Matches({ list, onRemove }: { list: Match[]; onRemove: (m: Match) => void }) {
  return (
    <ul className="divide-y rounded-xl border">
      {list.map((m) => (
        <li key={JSON.stringify(m)} className="flex items-center gap-3 px-3.5 py-2">
          <span className="selectable min-w-0 flex-1 wrap-anywhere">{columns(m)}</span>
          <IconButton label={`Forget the match with ${m.right.name}`} icon={X} onClick={() => onRemove(m)} />
        </li>
      ))}
    </ul>
  );
}

/** The query on each source, how they matched, and the query that joined them. */
export function HowAnswered({ r, chat }: { r: Result; chat?: string }) {
  const [open, setOpen] = useState(false);
  const from = r.sources!;
  return (
    <div className="rounded-xl border">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full items-center gap-2 rounded-xl px-3.5 py-2.5 text-left text-muted hover:text-ink">
        <ChevronRight className={cx("size-4 shrink-0 transition-transform", open && "rotate-90")} />
        <span className="min-w-0 truncate">How this was answered, from {from.map((s) => s.name).join(" and ")}</span>
      </button>
      {open && (
        <ol className="selectable space-y-3.5 px-4 pb-4 pl-10">
          {from.map((s) => (
            <li key={s.id} className="space-y-1">
              <p><span className="font-medium">{s.name}</span> <span className="text-muted">{rows(s.rowCount)}{s.cut && ", cut at the limit"}, {(s.elapsedMs / 1000).toFixed(1)} s</span></p>
              <SqlDetails sql={s.sql} actions={<Button variant="ghost" small icon={FileCode2} onClick={() => openInEditor(s.id, breakSql(s.sql), chat)}>Open in SQL Editor</Button>} />
            </li>
          ))}
          {r.matched?.map((m, i) => (
            <li key={i}>
              <p className="font-medium">Matched</p>
              <p className="wrap-anywhere text-muted">{m.left.columns.map((c, k) => `${c} = ${m.right.columns[k]}`).join(" and ")}</p>
              {[m.left, m.right].map((side) => <p key={side.source} className="text-muted tabular-nums">{m.found.toLocaleString()} of {side.total.toLocaleString()} values from {side.name} matched</p>)}
            </li>
          ))}
          <li className="space-y-1">
            <p className="font-medium">Put together on this computer</p>
            <SqlDetails sql={r.sql!} />
          </li>
        </ol>
      )}
    </div>
  );
}
