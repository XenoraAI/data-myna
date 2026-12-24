// Open terminals live here, not in the panel: shells keep running while it is hidden.
import { toastError } from "@/lib/state";
import { createStore } from "@/lib/store";

const { terminal } = window.desktop;
export const MAX_TERMINALS = 10;

export const terminals = createStore<{ list: { id: number; name: string }[]; active: number; shown: boolean; focus: number }>({ list: [], active: 0, shown: false, focus: 0 });

/** Where the output of a shell goes. Until its screen has loaded, it waits in `early`. */
interface Screen { write: (data: string) => void; dispose: () => void }
const screens = new Map<number, Screen>();
const early = new Map<number, string>();

export function attach(id: number, screen: Screen) {
  screens.set(id, screen);
  const waiting = early.get(id);
  early.delete(id);
  if (waiting) screen.write(waiting);
}

const ended = new Set<number>();
terminal.on((id, data) => {
  if (data !== null) {
    const screen = screens.get(id);
    if (screen) screen.write(data);
    else early.set(id, (early.get(id) ?? "") + data);
    return;
  }
  ended.add(id);
  screens.get(id)?.dispose();
  screens.delete(id);
  early.delete(id);
  terminals.set((t) => {
    const i = t.list.findIndex((x) => x.id === id);
    if (i < 0) return t;
    const list = t.list.filter((x) => x.id !== id);
    return { ...t, list, active: t.active === id ? (list[Math.min(i, list.length - 1)]?.id ?? 0) : t.active, shown: t.shown && list.length > 0, focus: t.focus + 1 };
  });
});

let starting = false;
export async function newTerminal() {
  if (starting) return;
  starting = true;
  try {
    const shell = await terminal.start({ cols: 80, rows: 24 }); // the screen sends its real size
    if (!ended.has(shell.id)) terminals.set((t) => ({ list: [...t.list, shell], active: shell.id, shown: true, focus: t.focus + 1 }));
  } catch (e) {
    toastError(new Error((e as Error).message.replace(/^Error invoking remote method '[^']*': (Error: )?/, "The terminal did not start. ")));
  } finally { starting = false; }
}

export function showTerminal() {
  if (terminals.get().list.length) terminals.set((t) => ({ ...t, shown: true, focus: t.focus + 1 }));
  else void newTerminal();
}
export const hideTerminal = () => terminals.set((t) => ({ ...t, shown: false }));
export const toggleTerminal = () => (terminals.get().shown ? hideTerminal() : showTerminal());
