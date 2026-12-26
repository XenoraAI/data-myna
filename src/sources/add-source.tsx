import { ArrowLeft } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type Connection, type Connector } from "@/lib/api";
import { defaultCurrency } from "@/lib/nlsql/format";
import { loadSources, setUnsaved, sources, toastError, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, ErrorNote, Spinner, useAction } from "@/ui/primitives";
import { ConnectionStep, type Submit } from "./connection-form";
import { inDatabase, listDatabases } from "./database-picker";
import { FilePicker } from "./file-picker";
import { filesReady, toItems, type Picked } from "./file-tables";
import { emptyConnection, KindMark, kindName, KINDS } from "./kinds";
import { Leaving, ReadOnlyBox, Steps } from "./steps";

const settings = () => ({ currency: defaultCurrency(), answers: { llmConfigId: null } });
/** A name to start with. It can be changed in the next steps. */
function freeName(name: string) {
  const start = name.trim().slice(0, 70) || "Data", taken = new Set(sources.get()?.map((s) => s.name.toLowerCase()));
  let free = start;
  for (let n = 2; taken.has(free.toLowerCase()); n++) free = `${start} ${n}`;
  return free;
}

/** The kind, then the first step. Once that works the source is saved, and its own screen has the other steps. */
export function AddSource() {
  const [kind, setKind] = useState<Connector>();
  const [typed, setTyped] = useState<Partial<Record<Connector, Connection>>>({}); // stays when another kind is looked at
  const [items, setItems] = useState<Picked[]>([]);
  const [reading, setReading] = useState(false);
  const [readOnly, setReadOnly] = useState(false);
  const { busy, error, run } = useAction();
  const something = items.length > 0 || Object.keys(typed).length > 0;
  useEffect(() => {
    setUnsaved(something ? () => {} : null);
    return () => setUnsaved(null);
  }, [something]);

  const goOn = async ({ id }: { id: string }) => {
    await loadSources().catch(toastError);
    setUnsaved(null);
    view.set({ name: "sources", id, adding: true });
  };
  const back = <button type="button" onClick={() => (kind ? setKind(undefined) : view.set({ name: "sources" }))} disabled={busy} className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-muted hover:bg-hover hover:text-ink"><ArrowLeft className="size-4" />{kind ? "Back" : "Data sources"}</button>;
  const asking = <Leaving text="This data source is not added yet. What you entered is lost." />;

  if (!kind) {
    return (
      <Page back={back} title="Add a data source" text="AI only reads your data. You can change it yourself in the SQL Editor, and you confirm every change first.">
        <div className="grid grid-cols-2 gap-3">
          <button type="button" onClick={() => setKind("files")} className="col-span-2 flex items-center gap-3.5 rounded-xl border p-4 text-left transition-colors hover:border-strong hover:bg-hover">
            <KindMark kind="files" /><span><span className="block font-medium">Files</span><span className="text-muted">CSV, Excel or JSON. Each file becomes a table, or several fill one.</span></span>
          </button>
          {KINDS.map((k) => (
            <button key={k.id} type="button" onClick={() => setKind(k.id)} className="flex items-center gap-3.5 rounded-xl border p-4 text-left font-medium transition-colors hover:border-strong hover:bg-hover">
              <KindMark kind={k.id} />{k.name}
            </button>
          ))}
        </div>
        {asking}
      </Page>
    );
  }
  if (kind === "files") {
    return (
      <Page back={back} title="Add files" text="Files are copied into a private database on this computer. The originals stay as they are.">
        <Steps kind={kind} now="connection" />
        <div className="space-y-5">
          <FilePicker items={items} reading={reading} setReading={setReading} onChange={setItems} />
          <section className="space-y-3 border-t pt-5"><h2 className="font-medium">SQL Editor</h2><ReadOnlyBox kind={kind} checked={readOnly} onChange={setReadOnly} /></section>
          {error && <ErrorNote error={error} />}
          <div className="flex items-center gap-3">
            <Button variant="primary" busy={busy} disabled={reading || !filesReady(items)} onClick={() => run(async () => {
              const s = await api.createFromFiles({ name: freeName(items[0].file.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ")), items: toItems(items), enrich: false, settings: settings() });
              if (readOnly) await api.setReadOnly(s.id, "", true).catch(toastError); // the next steps show whether it is on
              await goOn(s);
            })}>Continue</Button>
            {busy && <Spinner label="Reading your data" />}
          </div>
        </div>
        {asking}
      </Page>
    );
  }
  const connect: Submit = async (c, show) => {
    const result = await api.testConnection(kind, c);
    if (!result.ok) return show(result);
    if (result.needsDatabase) {
      const own = (await listDatabases(kind, c))?.filter((d) => !d.system);
      if (own?.length !== 1) return "choose";
      c = inDatabase(c, own[0].name);
    }
    const name = freeName((c.mode === "uri" ? c.chosenDatabase : c.database) || kindName(kind));
    await goOn(await api.createSource({ name, connector: kind, connection: c, tables: [], enrich: false, settings: settings(), readOnly }));
  };
  return (
    <Page back={back} title={`Connect to ${kindName(kind)}`} text="Your password is encrypted and stays on this computer.">
      <Steps kind={kind} now="connection" />
      <ConnectionStep kind={kind} value={typed[kind] ?? emptyConnection(kind)} onChange={(c) => setTyped((all) => ({ ...all, [kind]: c }))} label="Connect" onSubmit={connect}>
        <ReadOnlyBox kind={kind} checked={readOnly} onChange={setReadOnly} />
      </ConnectionStep>
      {asking}
    </Page>
  );
}
