import { useEffect, useState } from "react";
import { showSystem } from "@/editor/tree";
import { api, ApiError, type Connection, type Connector, type ServerDatabase } from "@/lib/api";
import { Button, Checkbox, cx, Dialog, ErrorNote, Field, Input, Spinner, useAction } from "@/ui/primitives";

/** The same sign-in in another database. A connection string is never rewritten: the choice is kept next to it. */
export const inDatabase = (c: Connection, database: string): Connection => (c.mode === "uri" ? { ...c, chosenDatabase: database } : { ...c, database });

/** What the login can open, or null when it may not list databases: the person then enters the name. */
export const listDatabases = (kind: Connector, c: Connection, datasourceId?: string): Promise<ServerDatabase[] | null> =>
  api.listDatabases(kind, c, datasourceId).catch((e) => { if (e instanceof ApiError && e.code === "CANNOT_LIST") return null; throw e; });

export interface Choice { database: string; defaultSchema: string }

export function DatabasePicker({ kind, found, value, whole, onChange }: { kind: Connector; found: ServerDatabase[] | null; value: Choice; /** Offers to name no database, in these words. */ whole?: { label: string; note: string }; onChange: (c: Choice) => void }) {
  const [q, setQ] = useState("");
  const system = showSystem.use();
  const shown = found?.filter((d) => (system || !d.system) && d.name.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <div className="space-y-4">
      {shown ? (
        <div className="overflow-hidden rounded-xl border">
          <div className="flex items-center gap-3 border-b bg-sunken px-3 py-2">
            <Input type="search" aria-label="Find a database" placeholder="Find a database" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") e.preventDefault(); }} className="h-7! max-w-56" />
            <Checkbox checked={system} onChange={(on) => showSystem.set(on)}>Show system databases</Checkbox>
          </div>
          <div role="radiogroup" aria-label="Databases" className="max-h-[36vh] overflow-y-auto py-1">
            {whole && !q && <label className={cx("flex items-center gap-2.5 px-3 py-1.5 hover:bg-hover", !value.database && "bg-hover")}>
              <input type="radio" name="database" checked={!value.database} onChange={() => onChange({ ...value, database: "" })} className="accent-(--accent)" />
              <span className="min-w-0"><span className="font-medium">{whole.label}</span><span className="block text-xs text-muted">{whole.note}</span></span>
            </label>}
            {shown.map((d) => (
              <label key={d.name} className={cx("flex items-center gap-2.5 px-3 py-1.5 hover:bg-hover", d.name === value.database && "bg-hover")}>
                <input type="radio" name="database" checked={d.name === value.database} onChange={() => onChange({ ...value, database: d.name })} className="accent-(--accent)" />
                <span className="min-w-0 font-medium wrap-anywhere">{d.name}</span>{d.system && <span className="text-xs text-faint">system</span>}
              </label>
            ))}
            {!shown.length && <p className="px-3 py-2 text-muted">{q ? "No database matches." : "This login can open no database of its own."}</p>}
          </div>
        </div>
      ) : <>
        <p className="text-muted">This login may not list the databases.</p>
        <Field label="Database name">{(id) => <Input id={id} value={value.database} onChange={(e) => onChange({ ...value, database: e.target.value })} className="max-w-80" />}</Field>
      </>}
      {(kind === "postgres" || kind === "sqlserver") && (
        <Field label="Schema" hint="Where a table is looked for when a query does not name its schema.">
          {(id) => <Input id={id} value={value.defaultSchema} onChange={(e) => onChange({ ...value, defaultSchema: e.target.value })} className="max-w-80" />}
        </Field>
      )}
    </div>
  );
}

/** Changes the database of a saved source in the form. Nothing is saved yet. */
export function ChooseDatabase({ kind, connection: c, source, onChange }: { kind: Connector; connection: Connection; source?: string; onChange: (c: Connection) => void }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button small onClick={() => setOpen(true)}>Choose from the server</Button>
    {open && <DatabaseDialog kind={kind} connection={c} source={source} onChange={onChange} onClose={() => setOpen(false)} />}
  </>;
}

export function DatabaseDialog({ kind, connection: c, source, onChange, onClose }: { kind: Connector; connection: Connection; source?: string; onChange: (c: Connection) => void; onClose: () => void }) {
  const [found, setFound] = useState<ServerDatabase[] | null>();
  const now = { database: c.mode === "uri" ? c.chosenDatabase : c.database, defaultSchema: c.defaultSchema };
  const [value, setValue] = useState<Choice>(now);
  const { error, run } = useAction();
  // MongoDB works without a name. The app does not see what a saved connection string names, so it does not promise more.
  const whole = kind !== "mongodb" ? undefined : c.mode === "uri" ? { label: "As the connection string says", note: "Every database that this user may read, unless the string names one." }
    : { label: "All databases", note: "Every database that this user may read." };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void run(async () => setFound(await listDatabases(kind, c, source))); }, []);
  return (
    <Dialog open onClose={onClose} title="Choose a database" footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={found === undefined || (!value.database.trim() && !(whole && found))} onClick={() => { onChange({ ...inDatabase(c, value.database), defaultSchema: value.defaultSchema }); onClose(); }}>Choose</Button>
    </>}>
      {error ? <ErrorNote error={error} /> : found === undefined ? <Spinner label="Reading the databases" /> : <DatabasePicker kind={kind} found={found} value={value} whole={whole} onChange={setValue} />}
    </Dialog>
  );
}
