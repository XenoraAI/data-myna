import { FileCode2, MessageSquare, Settings } from "lucide-react";
import type { Datasource } from "@/lib/api";
import { currentSource, openInEditor, view } from "@/lib/state";
import type { MenuItem } from "@/ui/primitives";

/** Nothing can be read from it before its password is entered again. */
export const needsPassword = (s: Datasource) => s.locked && s.connector !== "files";

/** Where a click on a data source can lead. The person chooses, on every screen in the same way. */
export function openings(s: Datasource): (MenuItem & { icon: NonNullable<MenuItem["icon"]>; /** For screen readers. */ name: string })[] {
  const closed = needsPassword(s) ? { disabled: true, note: "Needs its password" } : {};
  return [
    { label: "New question", name: `New question about ${s.name}`, icon: MessageSquare, ...(s.tablesSelected ? {} : { disabled: true, note: "Nothing selected for questions" }), ...closed, onSelect: () => { currentSource.set(s.id); view.set({ name: "ask", chat: null }); } },
    { label: "SQL Editor", name: `SQL Editor for ${s.name}`, icon: FileCode2, ...closed, onSelect: () => { currentSource.set(s.id); openInEditor(s.id, ""); } },
    { label: "Settings", name: `Settings for ${s.name}`, icon: Settings, onSelect: () => view.set({ name: "sources", id: s.id }) },
  ];
}
