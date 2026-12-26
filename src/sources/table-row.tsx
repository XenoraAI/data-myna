// One table in the list, and what it means, in place.
import { ChevronDown, ChevronRight, Plus, Sparkles, X } from "lucide-react";
import { memo, useId, useState, type ReactNode } from "react";
import type { TableInfo } from "@/lib/api";
import { Button, Checkbox, cx, Field, IconButton, Input, Select, Spinner } from "@/ui/primitives";
import { aboutTable, columnsOf, fieldOf, progress, written, type ColumnRow, type ColumnText, type Problem, type TableText } from "./context";

const FIRST = 20;
export type Target = { table: string; columns: string[] };

interface Props {
  name: string; info?: TableInfo; /** undefined: not selected */ spec?: TableText | null; kept?: TableText | null; fresh: boolean; open: boolean; busy: boolean; isNew: boolean; noun: string; /** Below its schema. */ tree: boolean;
  problems?: Problem[]; targets: Target[]; describeLabel: string;
  onSelect: (key: string, on: boolean) => void; onOpen: (key: string) => void; onChange: (key: string, change: (s: TableText) => TableText) => void; onDescribe: (key: string) => void;
}

/** Drawn again only when something about this table changes, so that a list of hundreds stays quick. */
export const TableRow = memo(function TableRow(p: Props) {
  const { name, info: t, spec, kept, fresh, open, busy, isNew, noun } = p;
  const selected = spec !== undefined, id = useId();
  const state = selected ? (t ? progress(t, spec, fresh) : { needs: false, label: "No longer in the database" }) : null;
  const about = selected ? aboutTable(t, spec, fresh) : t?.comment;
  const size = t && [t.read !== false && `${t.columns.length} ${fieldOf(t)}${t.columns.length === 1 ? "" : "s"}`, t.rowCount !== null && t.rowCount >= 0 && `about ${t.rowCount.toLocaleString()} rows`, t.kind === "view" && "view"].filter(Boolean).join(", ");
  const below = p.tree ? about : [size, about].filter(Boolean).join(". ");
  const text = (
    <span className="min-w-0 flex-1">
      <span className="block truncate font-medium" title={[t?.id ?? name, p.tree && size].filter(Boolean).join("\n")}>{t?.name ?? name}</span>
      {!!below && <span className="block truncate text-xs text-muted">{below}</span>}
    </span>
  );
  const right = p.problems?.length ? <span className="text-bad">{t ? "Needs a change" : "No longer in the database"}</span>
    : selected ? <span className={state!.needs ? "text-warn" : "text-muted"}>{isNew && state!.label === "Not described yet" ? "New, not described yet" : state!.label}</span>
      : written(kept) ? <span className="text-muted">Descriptions kept</span> : isNew && <span className="font-medium text-accent">New</span>;
  return (
    <li data-table={name} {...(p.tree && { role: "treeitem", "aria-level": t ? 2 : 1, "aria-selected": selected, "aria-expanded": selected ? open : undefined, "aria-label": t ? `${t.name}, ${t.schema}` : name })}
      className={cx("scroll-mt-22 scroll-mb-28 border-t [content-visibility:auto]", below ? "[contain-intrinsic-size:auto_52px]" : "[contain-intrinsic-size:auto_36px]")}>
      <div data-line className="flex scroll-mt-22 scroll-mb-28 items-stretch hover:bg-hover">
        <div className={cx("py-2", p.tree && t ? "pl-9" : "pl-3")}><Checkbox label={name} checked={selected} disabled={busy} onChange={(on) => p.onSelect(name, on)} /></div>
        {selected ? (
          <button type="button" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => p.onOpen(name)} className="flex min-w-0 flex-1 items-center gap-3 py-2 pr-3 pl-2.5 text-left">
            {text}<span className="shrink-0 text-xs">{right}</span><ChevronDown className={cx("size-4 shrink-0 text-muted transition-transform", !open && "-rotate-90")} />
          </button>
        ) : <div onClick={() => !busy && p.onSelect(name, true)} className="flex min-w-0 flex-1 items-center gap-3 py-2 pr-3 pl-2.5">{text}<span className="shrink-0 text-xs">{right}</span></div>}
      </div>
      {open && selected && <Body {...p} spec={spec} id={id} noun={noun} size={p.tree ? size : undefined} />}
    </li>
  );
});

function Body({ name, info, spec, fresh, busy, noun, problems, targets, describeLabel, onChange, onDescribe, id, tree, size }: Props & { id: string; size?: string }) {
  const [all, setAll] = useState(false);
  const [more, setMore] = useState(false);
  const columns = columnsOf(info, spec!, fresh), shown = all ? columns : columns.slice(0, FIRST);
  const wrong = (c: string) => problems?.find((p) => p.column === c)?.text;
  const field = fieldOf(info);
  const set = (column: string, change: (c: ColumnText) => ColumnText | undefined) => onChange(name, (s) => {
    const next = change(s.columns?.[column] ?? {});
    const { [column]: _was, ...rest } = s.columns ?? {};
    return { ...s, columns: next ? { ...s.columns, [column]: next } : rest };
  });
  return (
    <fieldset id={id} disabled={busy} className={cx("min-w-0 space-y-4 pt-1 pr-4 pb-4", tree ? "pl-15.5" : "pl-9.5")}>
      {size && <p className="text-xs text-muted">{size}</p>}
      {!info && <p className="text-bad">This {noun} is no longer in the database. Unselect it: what was written about it is kept.</p>}
      <Field label={`What is in this ${noun}?`}>
        {(f) => <textarea id={f} rows={2} value={aboutTable(info, spec!, fresh)} placeholder="For example: one row per order, with cancelled orders too." onChange={(e) => onChange(name, (s) => ({ ...s, description: e.target.value }))} className="field" />}
      </Field>
      {info?.read === false && <Spinner label={`Reading the ${field}s`} />}
      {!!columns.length && <div role="group" aria-label={`What do the ${field}s mean?`}>
        <p className="mb-1.5 font-medium">What do the {field}s mean?</p>
        <ul className="space-y-1.5">{shown.map((c) => <ColumnLine key={c.name} c={c} table={name} targets={targets} wrong={wrong(c.name)} onChange={(change) => set(c.name, change)} />)}</ul>
        {columns.length > shown.length && <Button small className="mt-2" onClick={() => setAll(true)}>Show all {columns.length} {field}s</Button>}
      </div>}
      <div className="flex flex-wrap items-center gap-2">
        {progress(info, spec!, fresh).needs && info && <Button small icon={Sparkles} onClick={() => onDescribe(name)}>{describeLabel}</Button>}
        <Button small variant="ghost" aria-expanded={more} onClick={() => setMore(!more)}><ChevronRight className={cx("size-3.5 transition-transform", more && "rotate-90")} />More about this {noun}</Button>
      </div>
      {more && <Words value={spec!.synonyms ?? []} onChange={(synonyms) => onChange(name, (s) => ({ ...s, synonyms }))} />}
    </fieldset>
  );
}

/** Other names, typed with commas. The text stays as typed. */
function Words({ value, onChange }: { value: unknown[]; onChange: (w: string[]) => void }) {
  const [text, setText] = useState(value.join(", "));
  return (
    <Field label="Other names people use" hint="With commas between them, for example: sales, purchases.">
      {(f) => <Input id={f} value={text} onChange={(e) => { setText(e.target.value); onChange(e.target.value.split(",").map((w) => w.trim()).filter(Boolean)); }} />}
    </Field>
  );
}

function ColumnLine({ c, table, targets, wrong, onChange }: { c: ColumnRow; table: string; targets: Target[]; wrong?: string; onChange: (change: (c: ColumnText) => ColumnText | undefined) => void }) {
  const [more, setMore] = useState(false);
  const { text } = c, id = useId();
  return (
    <li>
      <div className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] items-center gap-2">
        <span className="min-w-0" title={`${c.name}${c.type && `, ${c.type}`}`}><span className="block truncate font-mono text-xs">{c.name}</span><span className="block truncate text-xs text-faint">{c.type}</span></span>
        {c.gone ? <span className="flex items-center gap-2 text-xs text-bad">No longer in the database<Button small onClick={() => onChange(() => undefined)}>Remove</Button></span>
          : <Input aria-label={`What ${c.name} means`} aria-describedby={wrong ? id : undefined} disabled={c.out} placeholder={c.hidden ? "Kept from the AI" : ""} value={c.out ? "" : text.description ?? ""} onChange={(e) => onChange((was) => ({ ...was, description: e.target.value }))} />}
        {c.gone ? <span /> : <Button small variant="ghost" aria-expanded={more} aria-label={`More about ${c.name}`} onClick={() => setMore(!more)}>More</Button>}
      </div>
      {wrong && !c.gone && <p id={id} role="alert" className="mt-1 text-xs text-bad">{wrong}</p>}
      {(more || (wrong && !c.gone)) && !c.gone && <div className="mt-2 mb-3 space-y-3 rounded-lg border bg-sunken p-3">
        {!c.out && <Values c={c} onChange={onChange} />}
        {!c.out && <Joins text={text} table={table} targets={targets} onChange={onChange} />}
        <Field label="Keep from the AI">{(f) => (
          <Select id={f} value={c.hidden ? "exclude" : text.pii === "mask" ? "mask" : ""} onChange={(e) => {
            const pii = e.target.value;
            onChange(({ pii: _was, ...rest }) => (pii ? { ...rest, pii } : rest));
          }}>
            <option value="">No. The AI may use it and see its values</option>
            <option value="mask">Its values. The AI can still count and filter by it</option>
            <option value="exclude">All of it. The AI can't use it</option>
          </Select>
        )}</Field>
      </div>}
    </li>
  );
}

function Values({ c, onChange }: { c: ColumnRow; onChange: (change: (c: ColumnText) => ColumnText) => void }) {
  const [code, setCode] = useState(""), [meaning, setMeaning] = useState("");
  const values = Object.entries(c.text.values ?? {});
  const put = (k: string, v: string) => onChange((was) => ({ ...was, values: { ...was.values, [k]: v } }));
  const add = () => { if (code.trim()) { put(code.trim(), meaning.trim()); setCode(""); setMeaning(""); } };
  const line = (a: ReactNode, b: ReactNode, x: ReactNode) => <div className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] items-center gap-2">{a}{b}{x}</div>;
  return (
    <div role="group" aria-label={`What the values of ${c.name} mean`} className="space-y-1.5">
      <p className="font-medium">What do its values mean?</p>
      {values.map(([k, v]) => <div key={k}>{line(<span className="truncate font-mono text-xs" title={k}>{k}</span>,
        <Input aria-label={`What ${k} means`} value={String(v ?? "")} onChange={(e) => put(k, e.target.value)} />,
        <IconButton label={`Remove ${k}`} icon={X} onClick={() => onChange((was) => { const { [k]: _gone, ...rest } = was.values!; return { ...was, values: rest }; })} />)}</div>)}
      {/* What was typed counts also without the button. */}
      <div onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) add(); }} onKeyDown={(e) => { if (e.key === "Enter") add(); }}>
        {line(<Input aria-label="Another value" placeholder="Value, such as 1" value={code} onChange={(e) => setCode(e.target.value)} />,
          <Input aria-label="What it means" placeholder="Meaning, such as paid" value={meaning} onChange={(e) => setMeaning(e.target.value)} />,
          <IconButton label="Add this value" icon={Plus} onClick={add} />)}
      </div>
    </div>
  );
}

function Joins({ text, table, targets, onChange }: { text: ColumnText; table: string; targets: Target[]; onChange: (change: (c: ColumnText) => ColumnText) => void }) {
  const dot = text.joins?.lastIndexOf(".") ?? -1, to = text.joins?.slice(0, dot) ?? "", column = text.joins?.slice(dot + 1) ?? "";
  const known = targets.find((t) => t.table === to);
  const set = (t: string, c: string) => onChange(({ joins: _was, ...rest }) => (t ? { ...rest, joins: `${t}.${c}` } : rest));
  return (
    <div className="grid grid-cols-2 gap-2">
      <Field label="Same as a column in">{(f) => (
        <Select id={f} value={to} onChange={(e) => { const t = targets.find((x) => x.table === e.target.value); set(e.target.value, t?.columns.includes(column) ? column : t?.columns[0] ?? ""); }}>
          <option value="">No other table</option>
          {to && !known && <option value={to}>{to} (not selected)</option>}
          {targets.filter((t) => t.table !== table || t.table === to).map((t) => <option key={t.table} value={t.table}>{t.table}</option>)}
        </Select>
      )}</Field>
      {to && <Field label="Its column">{(f) => (
        <Select id={f} value={column} onChange={(e) => set(to, e.target.value)}>
          {!known?.columns.includes(column) && <option value={column}>{column}</option>}
          {known?.columns.map((x) => <option key={x} value={x}>{x}</option>)}
        </Select>
      )}</Field>}
    </div>
  );
}
