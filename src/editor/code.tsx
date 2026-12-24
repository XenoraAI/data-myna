import { autocompletion, closeBrackets, closeBracketsKeymap, closeCompletion, completionKeymap } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { json } from "@codemirror/lang-json";
import { MSSQL, MySQL, PostgreSQL, sql } from "@codemirror/lang-sql";
import { yaml } from "@codemirror/lang-yaml";
import { bracketMatching, HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { highlightSelectionMatches, search, searchKeymap } from "@codemirror/search";
import { Compartment, EditorState, Prec, StateEffect, StateField, type Extension } from "@codemirror/state";
import { crosshairCursor, Decoration, drawSelection, EditorView, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers, placeholder, rectangularSelection, type DecorationSet } from "@codemirror/view";
import { tags as t } from "@lezer/highlight";
import { useEffect, useRef } from "react";
import type { Schema } from "@/lib/api";

const color = (name: string) => `var(--code-${name})`;
const colors = syntaxHighlighting(HighlightStyle.define([
  { tag: [t.keyword, t.operatorKeyword, t.bool, t.null], color: color("keyword") },
  { tag: [t.string, t.special(t.string)], color: color("string") },
  { tag: t.number, color: color("number") },
  { tag: [t.comment, t.lineComment, t.blockComment], color: color("comment") },
  { tag: [t.propertyName, t.definition(t.propertyName), t.typeName, t.standard(t.name)], color: color("name") },
]));

const basics: Extension = [
  lineNumbers(), highlightActiveLineGutter(), history(), drawSelection(), bracketMatching(), closeBrackets(), highlightActiveLine(), colors, EditorView.lineWrapping,
  autocompletion({ icons: false }),
  EditorState.allowMultipleSelections.of(true), rectangularSelection(), crosshairCursor(), search({ top: true }), highlightSelectionMatches(),
  keymap.of([...closeBracketsKeymap, ...searchKeymap, ...completionKeymap, ...defaultKeymap, ...historyKeymap, indentWithTab]),
];

/** Syntax and autocomplete for a source. Tables of the default schema complete without its name. */
export function languageOf(schema: Schema | undefined): Extension {
  if (schema?.dialect === "mongodb") return json();
  const names: Record<string, Record<string, { label: string; detail: string }[]>> = {};
  for (const tb of schema?.tables ?? []) (names[tb.schema] ??= {})[tb.name] = tb.columns.map((c) => ({ label: c.name, detail: c.nativeType }));
  return sql({
    dialect: schema?.dialect === "mysql" ? MySQL : schema?.dialect === "tsql" ? MSSQL : PostgreSQL,
    schema: names, defaultSchema: schema?.defaultSchema,
  });
}

/** The selection, if there is one, and where it starts in the text. */
export function selected(view: EditorView): { sql: string; offset: number } | null {
  const { from, to, empty } = view.state.selection.main;
  return empty || !view.state.sliceDoc(from, to).trim() ? null : { sql: view.state.sliceDoc(from, to), offset: from };
}

/** Puts new text in as one step, so that one undo brings the old text back. */
export function replaceText(view: EditorView, insert: string, from = 0, to = view.state.doc.length) {
  view.dispatch({ changes: { from, to, insert } });
}

// ── the statement that failed ──
const setFailed = StateEffect.define<{ from: number; to: number; at: number | null } | null>();
const failed = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(marks, tr) {
    for (const e of tr.effects) {
      if (!e.is(setFailed)) continue;
      if (!e.value) return Decoration.none;
      const { from, to, at } = e.value;
      const word = at === null ? null : tr.state.wordAt(at) ?? { from: at, to: Math.min(at + 1, tr.state.doc.length) };
      const all = [Decoration.mark({ class: "cm-failed" }).range(from, to)];
      if (word && word.to > word.from) all.push(Decoration.mark({ class: "cm-failed-word" }).range(word.from, word.to));
      return Decoration.set(all, true);
    }
    return tr.docChanged ? Decoration.none : marks;
  },
  provide: (f) => EditorView.decorations.from(f),
});
export function markFailed(view: EditorView, place: { from: number; to: number; at: number | null } | null) {
  if (place && (place.to > view.state.doc.length || place.from >= place.to)) return;
  view.dispatch({ effects: [setFailed.of(place), ...(place ? [EditorView.scrollIntoView(place.at ?? place.from, { y: "nearest" })] : [])] });
}

// The state of each tab, so switching tabs keeps the undo history, the cursor and the scroll place.
const states = new Map<string, EditorState>();
const language = new Compartment();
const now: { change: (text: string) => void; run: () => void; runAll: () => void } = { change: () => {}, run: () => {}, runAll: () => {} };

export function CodeEditor({ id, text, lang, onChange, onRun, onRunAll, onReady }: {
  id: string; text: string; lang: Extension; onChange: (text: string) => void; onRun: () => void; onRunAll: () => void; onReady: (view: EditorView) => void;
}) {
  const el = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView>(null);
  useEffect(() => { Object.assign(now, { change: onChange, run: onRun, runAll: onRunAll }); });
  useEffect(() => {
    const v = new EditorView({
      parent: el.current!,
      state: states.get(id) ?? EditorState.create({
        doc: text,
        extensions: [
          Prec.highest(keymap.of([{ key: "Mod-Shift-Enter", run: (v) => { closeCompletion(v); now.runAll(); return true; } },
            { key: "Mod-Enter", run: (v) => { closeCompletion(v); now.run(); return true; } }])),
          basics, failed, language.of(lang), placeholder("Write a query, or ask AI above"),
          EditorView.contentAttributes.of({ "aria-label": "Query" }),
          EditorView.updateListener.of((u) => { if (u.docChanged) now.change(u.state.doc.toString()); }),
        ],
      }),
    });
    view.current = v;
    onReady(v);
    v.focus();
    return () => { states.set(id, v.state); v.destroy(); };
    // One editor per tab: the text is only read when it opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);
  useEffect(() => { view.current?.dispatch({ effects: language.reconfigure(lang) }); }, [id, lang]);
  return <div ref={el} className="h-full min-h-0 overflow-hidden" />;
}
export const forgetCode = (id: string) => states.delete(id);

/** A plain YAML box for forms. */
export function YamlEditor({ value, onChange }: { value: string; onChange: (text: string) => void }) {
  const el = useRef<HTMLDivElement>(null);
  const change = useRef(onChange);
  useEffect(() => { change.current = onChange; });
  useEffect(() => {
    const v = new EditorView({
      parent: el.current!, doc: value,
      extensions: [basics, yaml(), EditorView.contentAttributes.of({ "aria-label": "Business context" }), EditorView.updateListener.of((u) => { if (u.docChanged) change.current(u.state.doc.toString()); })],
    });
    return () => v.destroy();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return <div ref={el} className="h-[52vh] overflow-hidden rounded-xl border" />;
}

/** SQL to read and copy, colored like the editor. */
export function SqlText({ text, lang }: { text: string; lang: Extension }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const v = new EditorView({ parent: el.current!, doc: text, extensions: [lang, colors, EditorView.lineWrapping, EditorState.readOnly.of(true), EditorView.contentAttributes.of({ "aria-label": "SQL" })] });
    return () => v.destroy();
  }, [text, lang]);
  return <div ref={el} />;
}
