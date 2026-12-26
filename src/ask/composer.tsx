import { ArrowUp, ChevronDown, Square } from "lucide-react";
import { useEffect, useRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { type Datasource } from "@/lib/api";
import { ai, goneName, modelGone, view } from "@/lib/state";
import { cx, Menu, Segmented, StatusDot } from "@/ui/primitives";

export const Chip = ({ children, ...p }: ButtonHTMLAttributes<HTMLButtonElement>) => (
  <button type="button" {...p} className="inline-flex h-7 max-w-72 items-center gap-1.5 rounded-lg px-2 text-xs font-medium text-muted transition-colors hover:bg-hover hover:text-ink data-[state=open]:bg-hover">
    {children}<ChevronDown className="size-3 shrink-0" />
  </button>
);

const MOST_OTHERS = 2;

/** `others`: more sources that the question is about. */
export function SourcePicker({ list, value, onChange, others = [], onOthers }: { list: Datasource[]; value?: string; onChange: (id: string) => void; others?: string[]; onOthers?: (ids: string[]) => void }) {
  const now = list.find((s) => s.id === value);
  return (
    <Menu trigger={<Chip><StatusDot status={now?.status ?? ""} /><span className="truncate">{now ? [now, ...list.filter((s) => others.includes(s.id))].map((s) => s.name).join(" + ") : "Choose data"}</span></Chip>}
      groups={[{ heading: "Ask about", items: list.map((s) => ({ label: s.name, onSelect: () => onChange(s.id), checked: s.id === value })) },
        { heading: "Together with", items: now && onOthers ? list.filter((s) => s.id !== value).map((s) => ({ label: s.name, checked: others.includes(s.id), disabled: !others.includes(s.id) && others.length >= MOST_OTHERS,
          onSelect: () => onOthers(others.includes(s.id) ? others.filter((o) => o !== s.id) : [...others, s.id]) })) : [] },
        { items: [{ label: "Add a data source…", onSelect: () => view.set({ name: "sources", add: true }) }] }]} />
  );
}

/** The model that answers questions about this source. */
export function ModelPicker({ value, onChange }: { value: string | null; onChange: (model: string | null) => void }) {
  const settings = ai.use();
  const ready = settings?.providers.filter((p) => p.connected) ?? [];
  const name = (id: string | null) => ready.flatMap((p) => p.models).find((m) => m.id === id)?.name ?? (id && modelGone(settings, id) ? goneName(id) : id?.split("/").slice(1).join("/"));
  return (
    <Menu align="end" trigger={<Chip><span className="truncate">{name(value ?? settings?.defaultModel ?? null) ?? "No AI model"}</span></Chip>}
      groups={[
        { items: ready.length ? [{ label: "Default", note: name(settings?.defaultModel ?? null), checked: !value, onSelect: () => onChange(null) }] : [] },
        ...ready.map((p) => ({ heading: p.name, items: p.models.map((m) => ({ label: m.name, checked: m.id === value, onSelect: () => onChange(m.id) })) })),
        { items: [{ label: "AI settings…", onSelect: () => view.set({ name: "settings", tab: "ai" }) }] },
      ]} />
  );
}

export function Composer({ value, onChange, onSend, onStop, busy, agent, onAgent, placeholder, left, right, note, quickOnly, editing, since, onCancelEdit }: {
  value: string; onChange: (v: string) => void; onSend: () => void; onStop: () => void; busy: boolean;
  agent: boolean; onAgent: (v: boolean) => void; placeholder: string; left?: ReactNode; right?: ReactNode; /** Under the question. */ note?: ReactNode; quickOnly?: boolean; editing?: boolean; /** What is different since that question. */ since?: string; onCancelEdit?: () => void;
}) {
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const el = box.current!;
    el.style.height = "0";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [value]);
  useEffect(() => box.current?.focus(), [editing]);
  return (
    <form onSubmit={(e) => { e.preventDefault(); if (!busy && value.trim()) onSend(); }}
      className="rounded-2xl border border-strong bg-panel shadow-card transition-colors focus-within:border-faint">
      {editing && (
        <p className="flex justify-between px-4 pt-2.5 text-xs text-muted">Editing an earlier question. What came after it is replaced.{since && ` ${since}`}
          <button type="button" className="text-accent hover:underline" onClick={onCancelEdit}>Cancel</button></p>
      )}
      <textarea ref={box} rows={1} autoFocus value={value} placeholder={placeholder} aria-label="Your question" maxLength={4000}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (!busy && value.trim()) onSend(); }
          if (e.key === "Escape") onCancelEdit?.();
        }}
        className="block w-full resize-none bg-transparent px-4 pt-3.5 pb-2 text-base outline-none select-text" />
      <div className="flex items-center gap-1.5 px-2.5 pb-2.5">
        {!quickOnly && <Segmented label="How to answer" value={agent ? "agent" : "quick"} onChange={(v) => onAgent(v === "agent")} options={[
          { value: "quick", label: "Quick", title: "One query, the fastest answer" },
          { value: "agent", label: "Investigate", title: "Several queries, for why, compare and predict questions" }]} />}
        {left}
        <div className="ml-auto flex min-w-0 items-center gap-1.5">
          {right}
          {busy ? (
            <button type="button" aria-label="Stop" onClick={onStop} className="grid size-8 place-items-center rounded-full bg-ink text-bg"><Square className="size-3 fill-current" /></button>
          ) : (
            <button type="submit" aria-label="Ask" disabled={!value.trim()} className={cx("grid size-8 place-items-center rounded-full transition-colors", value.trim() ? "bg-accent text-on-accent hover:bg-accent-hover" : "bg-active text-faint")}>
              <ArrowUp className="size-4" strokeWidth={2.5} />
            </button>
          )}
        </div>
      </div>
      {note && <p className="border-t px-4 py-2 text-xs text-muted">{note}</p>}
    </form>
  );
}
