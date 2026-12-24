import { useState } from "react";
import { showSystem } from "@/editor/tree";
import { api, ApiError, type Connection, type Connector, type ServerDatabase } from "@/lib/api";
import { Button, Checkbox, cx, Dialog, ErrorNote, Field, Input, Spinner, useAction } from "@/ui/primitives";

/** The same sign-in in another database. A connection string is never rewritten: the choice is kept next to it. */
export const inDatabase = (c: Connection, database: string): Connection => (c.mode === "uri" ? { ...c, chosenDatabase: database } : { ...c, database });

/** What the login can open, or null when it may not list databases: the person then enters the name. */
export const listDatabases = (kind: Connector, c: Connection, datasourceId?: string): Promise<ServerDatabase[] | null> =>
  api.listDatabases(kind, c, datasourceId).catch((e) => { if (e instanceof ApiError && e.code === "CANNOT_LIST") return null; throw e; });

export interface Choice { database: string; defaultSchema: string }

export function DatabasePicker({ kind, found, value, onChange }: { kind: Connector; found: ServerDatabase[] | null; value: Choice; onChange: (c: Choice) => void }) {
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
export function ChooseDatabase({ kind, connection: c, source, onChange }: { kind: Connector; connection: Connection; source: string; onChange: (c: Connection) => void }) {
  const [open, setOpen] = useState(false);
  const [found, setFound] = useState<ServerDatabase[] | null>();
  const now = { database: c.mode === "uri" ? c.chosenDatabase : c.database, defaultSchema: c.defaultSchema };
  const [value, setValue] = useState<Choice>(now);
  const { error, run } = useAction();
  const start = () => { setOpen(true); setValue(now); setFound(undefined); void run(async () => setFound(await listDatabases(kind, c, source))); };
  return <>
    <Button small onClick={start}>Choose from the server</Button>
    <Dialog open={open} onClose={() => setOpen(false)} title="Choose a database" footer={<>
      <Button onClick={() => setOpen(false)}>Cancel</Button>
      <Button variant="primary" disabled={found === undefined || !value.database.trim()} onClick={() => { onChange({ ...inDatabase(c, value.database), defaultSchema: value.defaultSchema }); setOpen(false); }}>Choose</Button>
    </>}>
      {error ? <ErrorNote error={error} /> : found === undefined ? <Spinner label="Reading the databases" /> : <DatabasePicker kind={kind} found={found} value={value} onChange={setValue} />}
    </Dialog>
  </>;
}
