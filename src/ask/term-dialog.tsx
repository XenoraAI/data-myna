import { useEffect, useState } from "react";
import { api, type Datasource } from "@/lib/api";
import type { Result } from "@/lib/nlsql/types";
import { loadSources } from "@/lib/state";
import type { Metric } from "@/sources/context";
import { Button, Dialog, ErrorNote, Field, Input, useAction } from "@/ui/primitives";

const low = (s: string) => s.trim().split(/\s+/).join(" ").toLowerCase();

/** What a word means, set from an answer that calculated it in another way. `term`: one that is there, to change it. */
export function TermDialog({ source, calculation, term, onAgain, onClose }: {
  source: Datasource; calculation?: Result["calculation"]; term?: string; /** Unset while something else is being asked. */ onAgain?: () => void; onClose: () => void;
}) {
  const [name, setName] = useState(term ?? calculation?.name ?? "");
  const [meaning, setMeaning] = useState("");
  const [sql, setSql] = useState(term ? "" : calculation?.sql ?? "");
  const [there, setThere] = useState<[string, Metric | null][]>();
  const [done, setDone] = useState(false);
  const loading = useAction(), saving = useAction();
  useEffect(() => {
    void loading.run(async () => {
      const all = Object.entries((await api.context(source.id)).context.metrics ?? {}), was = all.find(([n]) => term && low(n) === low(term))?.[1];
      setThere(all);
      if (was) { setMeaning(was.description ?? ""); setSql(was.sql ?? ""); }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const same = !term && !!calculation && sql.trim() === calculation.sql, mongo = source.connector === "mongodb";
  const formula = same ? "" : sql.trim(); // they said that this one is not right
  const old = there?.find(([n]) => low(n) === low(name) && low(n) !== low(term ?? "")), was = there?.find(([n]) => term && low(n) === low(term))?.[1];
  const save = () => saving.run(async () => {
    await api.setTerm(source.id, { name: name.trim(), description: meaning.trim(), sql: formula, tables: (term ? was?.tables : calculation?.tables) ?? [], replaces: term });
    void loadSources().catch(() => {});
    setDone(true);
  });
  if (done) {
    return (
      <Dialog open onClose={onClose} title={`“${name.trim()}” is saved`} description={`Questions about ${source.name} use it from now on. You find it in its settings, under Business terms.`} footer={<>
        <Button onClick={onClose}>Close</Button>
        <Button variant="primary" autoFocus disabled={!onAgain} onClick={() => { onClose(); onAgain?.(); }}>Ask again with this term</Button></>} />
    );
  }
  return (
    <Dialog open onClose={onClose} title={term ? "Change the term" : "Set the term"} description={`Say what the word means for you. The AI then gets it with every question about ${source.name}.`} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" busy={saving.busy} disabled={!there || !name.trim() || !(meaning.trim() || formula)} onClick={save}>Save</Button></>}>
      <div className="space-y-4">
        <Field label="Term" hint={old && `You have this term already${old[1]?.description ? `: ${old[1].description}` : ""}. Saving replaces it.`}>{(id) => <Input id={id} maxLength={80} autoFocus={!name} value={name} placeholder="Active employee" onChange={(e) => setName(e.target.value)} />}</Field>
        <Field label="What it means, in plain words">{(id) => <textarea id={id} rows={2} maxLength={1000} autoFocus={!!name} value={meaning} placeholder="Has no leaving date" onChange={(e) => setMeaning(e.target.value)} className="field" />}</Field>
        <Field label={term ? "How it is calculated (optional)" : "How this answer calculated it"} hint={same ? "Correct it if you like. If you leave it as it is, only your words are saved." : mongo ? "As in a MongoDB aggregation." : "In SQL: a calculation, a condition, or both with WHERE between them."}>
          {(id) => <textarea id={id} rows={3} maxLength={20_000} spellCheck={false} value={sql} onChange={(e) => setSql(e.target.value)} className="field font-mono text-xs!" />}</Field>
        {(saving.error ?? loading.error) && <ErrorNote error={(saving.error ?? loading.error)!} />}
      </div>
    </Dialog>
  );
}
