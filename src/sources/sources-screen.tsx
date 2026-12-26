import { Plus } from "lucide-react";
import { api } from "@/lib/api";
import { currentSource, keys, loadSources, sources, view } from "@/lib/state";
import { Page } from "@/ui/header";
import { Button, ErrorNote, Menu, StatusDot, useAction } from "@/ui/primitives";
import { AddSource } from "./add-source";
import { KindMark, kindName } from "./kinds";
import { needsPassword, openings } from "./openings";
import { SourceDetail } from "./source-detail";

export function SourcesScreen({ id, add, part, adding }: { id?: string; add?: boolean; part?: "tables"; adding?: boolean }) {
  const list = sources.use() ?? [];
  const sample = useAction();
  const off = !!keys.use()?.problem;
  if (add) return <AddSource />;
  if (id) return <SourceDetail key={`${id} ${adding}`} id={id} part={part} adding={adding} />;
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
            <li key={s.id} className="flex flex-wrap items-center justify-end gap-x-1.5 pr-3">
              <Menu groups={[{ items: openings(s) }]} trigger={
                <button type="button" className="flex min-w-56 flex-1 items-center gap-3.5 rounded-lg px-4 py-3 text-left hover:bg-hover data-[state=open]:bg-hover">
                  <KindMark kind={s.connector} />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2"><span className="truncate font-medium" title={s.name}>{s.name}</span><StatusDot status={s.status} />{s.status !== "Connected" && <span className="shrink-0 text-xs text-warn">{s.status}</span>}</span>
                    <span className="block truncate text-xs text-muted">{kindName(s.connector)}, {s.location}</span>
                    <span className="block text-xs text-faint tabular-nums">{s.tablesSelected} {s.tablesSelected === 1 ? "table" : "tables"}, {new Intl.NumberFormat(undefined, { notation: "compact" }).format(s.rowsApprox)} rows</span>
                  </span>
                </button>} />
              <div className="flex gap-1.5 py-2">
                {openings(s).map((o) => <Button key={o.label} small icon={o.icon} aria-label={o.name} disabled={o.disabled} onClick={o.onSelect}>{o.label}</Button>)}
              </div>
              {(needsPassword(s) || s.statusMessage) && (
                <p className="line-clamp-3 w-full pb-3 pl-[66px] text-xs wrap-anywhere text-warn">
                  {needsPassword(s) ? off ? "Its saved password is off until the saved keys open. See the top of the window." : "Its saved password can't be opened. Enter it again in Settings, under Connection." : `${s.statusMessage!.replace(/[.\s]+$/, "")}. Open Settings to fix it.`}
                </p>)}
            </li>
          ))}
        </ul>
      )}
    </Page>
  );
}
