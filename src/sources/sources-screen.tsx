import { ChevronRight, Plus } from "lucide-react";
import { api } from "@/lib/api";
import { currentSource, keys, loadSources, sources, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, ErrorNote, StatusDot, useAction } from "@/ui/primitives";
import { AddSource } from "./add-source";
import { KindMark, kindName } from "./kinds";
import { SourceDetail } from "./source-detail";

export function SourcesScreen({ id, add }: { id?: string; add?: boolean }) {
  const list = sources.use() ?? [];
  const sample = useAction();
  const off = !!keys.use()?.problem;
  if (add) return <AddSource />;
  if (id) return <SourceDetail id={id} />;
  const addButton = <Button variant="primary" icon={Plus} onClick={() => view.set({ name: "sources", add: true })}>Add data source</Button>;
  return (
    <Page title="Data sources" text="Databases and files you can ask about." actions={list.length > 0 && addButton}>
      {!list.length ? (
        <div className="rounded-xl border px-6 py-12 text-center">
          <p className="text-base font-medium">Nothing connected yet</p>
          <p className="mx-auto mt-1 mb-5 max-w-96 text-muted">Connect PostgreSQL, MySQL, MariaDB, SQL Server or MongoDB, or add CSV, Excel and JSON files.</p>
          <div className="flex justify-center gap-2">{addButton}
            <Button busy={sample.busy} onClick={() => sample.run(async () => { const s = await api.createSample(); currentSource.set(s.id); await loadSources(); })}>Use sample data</Button></div>
          {sample.error && <div className="mt-4 text-left"><ErrorNote error={sample.error} /></div>}
        </div>
      ) : (
        <ul className="divide-y overflow-hidden rounded-xl border">
          {list.map((s) => (
            <li key={s.id}>
              <button type="button" onClick={() => view.set({ name: "sources", id: s.id })} className="flex w-full items-center gap-3.5 px-4 py-3 text-left hover:bg-hover">
                <KindMark kind={s.connector} />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2"><span className="truncate font-medium">{s.name}</span><StatusDot status={s.status} />{s.locked && !off && <span className="text-xs text-warn">Enter password again</span>}{s.status !== "Connected" && <span className="text-xs text-warn">{s.status}</span>}</span>
                  <span className="block truncate text-xs text-muted">{kindName(s.connector)}, {s.location}</span>
                </span>
                <span className="text-right text-xs text-muted tabular-nums">{s.tablesSelected} {s.tablesSelected === 1 ? "table" : "tables"}<span className="block text-faint">{new Intl.NumberFormat(undefined, { notation: "compact" }).format(s.rowsApprox)} rows</span></span>
                <ChevronRight className="size-4 text-faint" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </Page>
  );
}
