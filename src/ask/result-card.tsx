import { useState } from "react";
import { CornerDownRight, FileCode2, RotateCcw, TriangleAlert } from "lucide-react";
import type { Datasource } from "@/lib/api";
import { compact } from "@/lib/nlsql/chart";
import { columnKinds, cutNote, formatCell } from "@/lib/nlsql/format";
import type { Cell, Result, SendTo, Vote } from "@/lib/nlsql/types";
import { openInEditor, view } from "@/lib/state";
import { Button, ErrorNote, IconButton } from "@/ui/primitives";
import { nounOf } from "@/sources/table-picker";
import { TerminalButton } from "@/ui/terminal-button";
import { ChooseModel, ConfirmMatch, HowAnswered } from "./across";
import { ChartView, title } from "./chart-view";
import { ForecastBox } from "./forecast-box";
import { breakSql, CopyButton, SqlDetails } from "./sql";
import { Steps } from "./steps";
import { TermDialog } from "./term-dialog";
import { AfterVote, Thumbs } from "./vote";

/** **bold** only: that is all the answers use. */
const Rich = ({ text }: { text: string }) => text.split(/(\*\*[^*]+\*\*)/g).map((p, i) =>
  p.startsWith("**") && p.endsWith("**") && p.length > 4 ? <strong key={i} className="font-semibold">{p.slice(2, -2)}</strong> : p);

/** An answer is a headline, "- " points and an optional "Note:" line. Anything else reads as plain text. */
function Answer({ text }: { text: string }) {
  const lines = text.split("\n").map((l) => l.trim()).filter(Boolean);
  const bullet = /^[-•*]\s+/, note = /^note:\s*/i;
  return (
    <div className="selectable max-w-[680px] space-y-2 text-base">
      {lines.filter((l) => !bullet.test(l) && !note.test(l)).map((l, i) => <p key={i} className={i === 0 ? "text-lg font-medium text-pretty" : ""}><Rich text={l} /></p>)}
      <ul className="space-y-1.5 empty:hidden">
        {lines.filter((l) => bullet.test(l)).map((l, i) => (
          <li key={i} className="relative pl-4 before:absolute before:top-[0.6rem] before:left-0 before:size-1.5 before:rounded-full before:bg-accent"><Rich text={l.replace(bullet, "")} /></li>
        ))}
      </ul>
      {lines.filter((l) => note.test(l)).map((l, i) => <p key={i} className="text-sm text-muted"><Rich text={l.replace(note, "")} /></p>)}
    </div>
  );
}

/** One row of numbers is a set of figures, not a table. */
function Figures({ columns, row, currency }: { columns: string[]; row: Cell[]; currency?: string }) {
  const kinds = columnKinds(columns, [row]);
  return (
    <dl className="selectable flex flex-wrap gap-x-10 gap-y-4 rounded-xl border bg-panel px-5 py-4">
      {columns.map((c, i) => {
        const v = row[i];
        const exact = formatCell(v, kinds[i], currency, Number.isInteger(v));
        const short = typeof v === "number" && kinds[i] !== "id" && Math.abs(v) >= 1e5 ? compact(v, kinds[i], currency) : exact;
        return (
          <div key={c + i}>
            <dt className="text-xs text-muted">{title(c)}</dt>
            <dd className="mt-1 text-[1.75rem] leading-9 font-semibold tracking-[-0.02em] tabular-nums">{short}</dd>
            {short !== exact && <dd className="text-xs text-muted tabular-nums">{exact}</dd>}
          </div>
        );
      })}
    </dl>
  );
}

export function ResultCard({ r, question, source, several, limited, onAll, chat, id, vote, onVote, busy, onAsk, onRetry }: {
  r: Result; question: string; source?: Datasource; /** The question is about more than one. */ several?: boolean; /** In words, when not every schema was chosen. */ limited?: { said: string; all: string }; onAll: () => void; chat: string; id: string; vote?: Vote; onVote: (v?: Vote) => void; busy: boolean; onAsk: (q: string) => void; onRetry: (sendTo?: SendTo) => void;
}) {
  const [term, setTerm] = useState<{ change?: string }>();
  const columns = r.columns ?? [], rows = r.rows ?? [];
  const steps = !!r.steps?.length && <Steps steps={r.steps} answerSql={r.sql} />;
  const currency = r.sources ? r.currency ?? "" : source?.currency;
  const can = source && !busy, own = can && !r.sources;
  const tools = r.sql && source && !r.sources && (
    <>
      <Button variant="ghost" small icon={FileCode2} onClick={() => openInEditor(source.id, breakSql(r.sql!), chat)}>Open in SQL Editor</Button>
      <TerminalButton query={breakSql(r.sql)} />
    </>
  );

  // No answer, and there are tables the AI does not know of: it cannot say so itself.
  const left = source && !several && !r.sources && source.tablesSelected < source.tablesTotal && (
    <div className="flex max-w-[680px] items-center gap-3 text-sm text-muted">
      <p>The AI uses {source.tablesSelected} of {source.tablesTotal} {nounOf(source.connector)}s in {source.name}. If the one you need is missing, select it in Settings, under {source.connector === "mongodb" ? "Collections" : "Tables"} and context.</p>
      <Button small onClick={() => view.set({ name: "sources", id: source.id, part: "tables" })}>Settings</Button>
    </div>);
  const only = limited && (
    <div className="flex max-w-[680px] items-center gap-3 text-sm text-muted"><p>{limited.said}</p>{can && <Button small onClick={onAll}>{limited.all}</Button>}</div>);
  if (r.status === "clarification_needed") {
    return <div className="space-y-4">{steps}<p className="selectable max-w-[680px] text-base">{r.clarification}</p>{only}{left}</div>;
  }
  if (r.status === "model_needed") return <ChooseModel r={r} several={!!several} can={!!can} onChoose={onRetry} />;
  if (r.status === "match_needed") return <ConfirmMatch r={r} can={!!can} onDone={() => onRetry()} />;
  if (r.status === "failed") {
    return (
      <div className="space-y-4">
        <ErrorNote error={{ message: r.error ?? "No answer was found.", hint: "Name the table or the exact measure you want, or try Investigate." }}>
          {can && <Button small icon={RotateCcw} onClick={() => onRetry()}>Try again</Button>}
        </ErrorNote>
        {only}
        {left}
        {steps}
        {r.sql && <SqlDetails sql={r.sql} actions={tools} />}
      </div>
    );
  }

  const read = r.used?.join(", ") || (r.sources?.some((s) => s.used) && r.sources.map((s) => `${s.name}${s.used ? ` (${s.used.join(", ")})` : ""}`).join(", "));
  const kinds = rows.length === 1 ? columnKinds(columns, rows) : [];
  const figures = rows.length === 1 && columns.length <= 6 && (columns.length === 1 || kinds.every((k) => k === "money" || k === "number" || k === "percent"));
  const fixes = r.attempts.length - 1;
  const n = (r.rowCount ?? rows.length).toLocaleString();
  return (
    <div className="space-y-5">
      {r.escalated && <p className="text-sm text-muted">{r.escalated.reason.endsWith(".") ? r.escalated.reason : `${r.escalated.reason}, so it was investigated instead.`}</p>}
      {!!r.warnings?.length && (
        <ul className="selectable max-w-[680px] space-y-1 rounded-lg bg-warn-soft px-3 py-2.5">{r.warnings.map((w) => <li key={w} className="flex gap-2.5"><TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" />{w}</li>)}</ul>
      )}
      {r.answer ? <Answer text={r.answer} /> : r.explanation && <p className="selectable text-base">{r.explanation}</p>}
      {!!columns.length && (figures ? <Figures columns={columns} row={rows[0]} currency={currency} />
        : !rows.length ? <div className="space-y-2"><p className="text-muted">The query ran and found no rows.</p>{only}</div>
          : <ChartView columns={columns} rows={rows} truncated={r.truncated} question={question} hint={r.chart} currency={currency} forecasts={r.forecasts?.filter((f) => !f.sql || f.sql === r.sql)} onAsk={can ? onAsk : undefined} />)}
      {r.forecasts?.map((f) => <ForecastBox key={f.measure + f.sql} f={f} currency={currency} />)}
      {!!r.assumptions?.length && (
        <div className="selectable max-w-[680px] text-sm text-muted">
          <p className="font-medium text-ink">Assumed</p>
          <ul className="mt-0.5 space-y-0.5">{r.assumptions.map((a, i) => <li key={i}>{a}</li>)}</ul>
        </div>
      )}
      {steps}
      <div className="space-y-2">
        {r.sources ? <HowAnswered r={r} chat={chat} /> : r.sql && <SqlDetails sql={r.sql} actions={tools} />}
        <div className="flex items-center gap-1 text-xs text-faint">
          <span className="mr-2 tabular-nums">{n}{r.truncated ? "+" : ""} {rows.length === 1 ? "row" : "rows"}{r.elapsedMs !== undefined && `, ${(r.elapsedMs / 1000).toFixed(1)} s`}{fixes > 0 && `, corrected its own query ${fixes === 1 ? "once" : `${fixes} times`}`}</span>
          <CopyButton text={[r.answer ?? r.explanation, r.truncated && cutNote(rows.length)].filter(Boolean).join("\n")} label="Copy the answer" />
          {can && <IconButton label="Ask again" icon={RotateCcw} onClick={() => onRetry()} />}
          <Thumbs vote={vote} onVote={onVote} />
        </div>
        {!!read && <p className="selectable text-xs text-muted">Used: {read}</p>}
        {/* One way to put it right at a time: after a vote, the box below has it. */}
        {r.terms?.length ? (
          <p className="text-xs text-muted">Uses your {r.terms.length === 1 ? "term" : "terms"}: {r.terms.map((t, i) => <span key={t}>{i > 0 && ", "}{own ? <button type="button" title="Look at it, or change it" onClick={() => setTerm({ change: t })} className="font-medium text-accent hover:underline">{t}</button> : t}</span>)}</p>
        ) : own && r.calculation && !vote && (
          <p className="text-xs text-muted">Not how you calculate it? <button type="button" onClick={() => setTerm({})} className="font-medium text-accent hover:underline">Set the term</button></p>
        )}
        {term && source && <TermDialog source={source} calculation={r.calculation} term={term.change} onAgain={can ? () => onRetry() : undefined} onClose={() => setTerm(undefined)} />}
        {vote && <AfterVote key={vote.value} vote={vote} onVote={onVote} question={question} sql={r.sql} source={can && r.sql && !r.sources ? source.id : undefined} onTerm={own && r.calculation ? () => setTerm({}) : undefined} chat={chat} id={id} />}
      </div>
      {can && !!r.followUps?.length && (
        <ul aria-label="Follow-up questions" className="border-t pt-3">
          {r.followUps.map((q) => (
            <li key={q}><button type="button" onClick={() => onAsk(q)} className="-ml-2 flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-hover">
              <CornerDownRight className="mt-0.5 size-4 shrink-0 text-accent" />{q}</button></li>
          ))}
        </ul>
      )}
    </div>
  );
}
