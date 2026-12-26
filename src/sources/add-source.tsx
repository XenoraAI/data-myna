import { ArrowLeft } from "lucide-react";
import { useState } from "react";
import { api, type Connection, type Connector, type FilePreview, type ServerDatabase, type TableInfo, type TestResult } from "@/lib/api";
import { defaultCurrency } from "@/lib/nlsql/format";
import { ai, currentSource, loadSources, newQuery, toast, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, Checkbox, ErrorNote, Field, Input, Spinner, useAction } from "@/ui/primitives";
import { ConnectionForm, TestSteps, userMissing } from "./connection-form";
import { DatabasePicker, inDatabase, listDatabases, type Choice } from "./database-picker";
import { FilePicker, filesReady, toItems } from "./file-picker";
import { emptyConnection, KindMark, kindName, KINDS } from "./kinds";
import { MANY, MOST, nounOf, purpose, TablePicker } from "./table-picker";

const settings = () => ({ currency: defaultCurrency(), answers: { llmConfigId: null } });

export function AddSource() {
  const [kind, setKind] = useState<Connector>();
  const [connection, setConnection] = useState<Connection>();
  const [test, setTest] = useState<TestResult>();
  const [tried, setTried] = useState(false);
  const [found, setFound] = useState<ServerDatabase[] | null>();  // set: the step "Choose a database"; null: the login may not list them
  const [choice, setChoice] = useState<Choice>({ database: "", defaultSchema: "" });
  const [tables, setTables] = useState<TableInfo[]>();
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [items, setItems] = useState<FilePreview[]>([]);
  const [name, setName] = useState("");
  const hasAi = !!ai.use()?.defaultModel;
  const [enrich, setEnrich] = useState(hasAi);
  const { busy, error, run, setError } = useAction();

  const back = () => {
    setError(null);
    if (tables) setTables(undefined);
    else if (found !== undefined) setFound(undefined);
    else if (kind) { setKind(undefined); setTest(undefined); setTried(false); setItems([]); setName(""); }
    else view.set({ name: "sources" });
  };
  const at = (c: Choice) => ({ ...(c.database ? inDatabase(connection!, c.database) : connection!), defaultSchema: c.defaultSchema });
  const connect = () => run(async () => {
    setTest(undefined);
    const result = await api.testConnection(kind!, connection!);
    setTest(result);
    if (!result.ok) return;
    if (!result.needsDatabase) return open({ database: connection!.mode === "fields" ? connection!.database : "", defaultSchema: connection!.defaultSchema });
    const all = await listDatabases(kind!, connection!);
    const own = all?.filter((d) => !d.system);
    if (own?.length === 1) return open({ database: own[0].name, defaultSchema: connection!.defaultSchema });
    setChoice({ database: "", defaultSchema: connection!.defaultSchema });
    setFound(all);
  });
  /** Reads the tables of this database. A blank name: the one in the connection string. */
  const open = async (c: Choice) => {
    const s = await api.readSchema(kind!, at(c));
    setChoice(c);
    setTables(s.tables);
    // Small databases: everything. Large ones: the person picks, because the AI reads a description of every chosen table.
    setChosen(new Set(s.tables.length <= MANY ? s.tables.map((t) => t.id) : []));
    setName((n) => (n && n !== choice.database ? n : c.database || kindName(kind!)));
  };
  const finish = (create: () => Promise<{ id: string; enrichError?: string | null }>) => run(async () => {
    const made = await create();
    await loadSources();
    currentSource.set(made.id);
    newQuery.set({ n: newQuery.get().n + 1, sql: "", source: made.id }); // the SQL Editor opens on it next time, not on the last tab
    toast(made.enrichError ? "Connected, but the AI descriptions failed" : "Data source added", !!made.enrichError);
    if (made.enrichError) view.set({ name: "sources", id: made.id, part: "tables" }); // it offers to describe them again
    else view.set(hasAi ? { name: "ask", chat: null } : { name: "sources" }); // the list offers the SQL Editor and the settings
  });

  const nav = <button type="button" onClick={back} disabled={busy} className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-muted hover:bg-hover hover:text-ink"><ArrowLeft className="size-4" />{kind ? "Back" : "Data sources"}</button>;
  const last = (ready: boolean, create: Parameters<typeof finish>[0]) => (
    <div className="mt-6 space-y-4">
      <Field label="Name">{(id) => <Input id={id} value={name} maxLength={80} onChange={(e) => setName(e.target.value)} className="max-w-80" />}</Field>
      <Checkbox checked={enrich} onChange={setEnrich}>
        <span className="font-medium">Let AI describe the tables</span>
        <span className="block text-muted">{hasAi ? "Better answers from the start. It sends the names of tables and columns and a few sample values to your AI provider, personal data included." : "Needs an API key. You can do this later."}</span>
      </Checkbox>
      {error && <ErrorNote error={error} />}
      <div className="flex items-center gap-3">
        <Button variant="primary" disabled={!ready || !name.trim()} busy={busy} onClick={() => finish(create)}>Add data source</Button>
        {busy && <Spinner label={enrich && hasAi ? "AI is describing your tables. This can take a minute." : "Reading your data"} />}
      </div>
    </div>
  );

  if (!kind) {
    return (
      <Page back={nav} title="Add a data source" text="AI only reads your data. You can change it yourself in the SQL Editor, and you confirm every change first.">
        <div className="grid grid-cols-2 gap-3">
          <button type="button" onClick={() => setKind("files")} className="col-span-2 flex items-center gap-3.5 rounded-xl border p-4 text-left transition-colors hover:border-strong hover:bg-hover">
            <KindMark kind="files" /><span><span className="block font-medium">Files</span><span className="text-muted">CSV, Excel or JSON. Each file becomes a table you can query.</span></span>
          </button>
          {KINDS.map((k) => (
            <button key={k.id} type="button" onClick={() => { setKind(k.id); setConnection(emptyConnection(k.id)); }} className="flex items-center gap-3.5 rounded-xl border p-4 text-left font-medium transition-colors hover:border-strong hover:bg-hover">
              <KindMark kind={k.id} />{k.name}
            </button>
          ))}
        </div>
      </Page>
    );
  }
  if (kind === "files") {
    return (
      <Page back={nav} title="Add files" text="Files are copied into a private database on this computer. The originals stay as they are.">
        <FilePicker items={items} taken={[]} onChange={(f) => setItems((now) => {
          const next = f(now);
          if (next[0]) setName((n) => n || next[0].file.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ")); // a name typed while the files are read stays
          return next;
        })} />
        {!!items.length && last(filesReady(items), () => api.createFromFiles({ name: name.trim(), items: toItems(items), enrich: enrich && hasAi, settings: settings() }))}
      </Page>
    );
  }
  if (tables) {
    return (
      <Page back={nav} {...purpose(nounOf(kind))}>
        <TablePicker noun={nounOf(kind)} tables={tables} chosen={chosen} onChange={setChosen} />
        <p aria-live="polite" className="mt-3 text-warn">{!chosen.size ? `Questions need at least one ${nounOf(kind)}. Select one to continue.` : chosen.size > MOST && `Select at most ${MOST} ${nounOf(kind)}s.`}</p>
        {last(chosen.size > 0 && chosen.size <= MOST, () => api.createSource({ name: name.trim(), connector: kind, connection: at(choice), tables: [...chosen], enrich: enrich && hasAi, settings: settings() }))}
      </Page>
    );
  }
  if (found !== undefined) {
    return (
      <Page back={nav} title="Choose a database" text="You are connected. Questions are answered from one database; the SQL Editor can open the others too.">
        <form className="max-w-[560px] space-y-5" onSubmit={(e) => { e.preventDefault(); void run(() => open(choice)); }}>
          <DatabasePicker kind={kind} found={found} value={choice} onChange={setChoice} />
          {error && <ErrorNote error={error} />}
          <Button type="submit" variant="primary" busy={busy} disabled={!choice.database.trim()}>Continue</Button>
        </form>
      </Page>
    );
  }
  return (
    <Page back={nav} title={`Connect to ${kindName(kind)}`} text="Your password is encrypted and stays on this computer.">
      <form className="max-w-[560px] space-y-5" onSubmit={(e) => { e.preventDefault(); setTried(true); if (!userMissing(kind, connection!)) void connect(); }}>
        <ConnectionForm kind={kind} value={connection!} tried={tried} onChange={(c) => { setConnection(c); setTest(undefined); }} />
        {test && !test.ok && <TestSteps result={test} />}
        {error && <ErrorNote error={error} />}
        <Button type="submit" variant="primary" busy={busy}>Connect</Button>
      </form>
    </Page>
  );
}
