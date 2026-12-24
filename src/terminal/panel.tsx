import { ChevronDown, Plus, SquareTerminal, Trash2 } from "lucide-react";
import { lazy, Suspense } from "react";
import { createSavedStore } from "@/lib/store";
import { cx, IconButton } from "@/ui/primitives";
import { hideTerminal, MAX_TERMINALS, newTerminal, terminals } from "./state";

const Screen = lazy(() => import("./screen"));
const height = createSavedStore("terminal-height", 280);

/** Shells at the bottom of the window, below the screen that is open. */
export function TerminalPanel() {
  const { list, active, shown, focus } = terminals.use();
  const px = height.use();
  if (!list.length) return null;

  const drag = (e: React.PointerEvent<HTMLDivElement>) => {
    const bar = e.currentTarget;
    const { bottom } = bar.parentElement!.getBoundingClientRect();
    bar.setPointerCapture(e.pointerId);
    bar.onpointermove = (m) => height.set(Math.round(Math.max(120, Math.min(bottom - 160, bottom - m.clientY))));
    bar.onpointerup = () => { bar.onpointermove = null; };
  };

  return (
    <section aria-label="Terminal" style={{ height: px }} className={cx("relative flex max-h-[75%] shrink-0 flex-col border-t bg-bg", !shown && "hidden")}>
      <div role="separator" aria-label="Resize the terminal" aria-orientation="horizontal" onPointerDown={drag} className="absolute inset-x-0 -top-1 z-10 h-2 cursor-row-resize border-b border-transparent hover:border-accent" />
      <div className="flex h-9 shrink-0 items-center gap-1 px-2">
        <div role="tablist" aria-label="Terminals" className="flex min-w-0 items-center gap-0.5 overflow-x-auto [scrollbar-width:none]">
          {list.map((t) => (
            <button key={t.id} type="button" role="tab" aria-selected={t.id === active} onClick={() => terminals.set((s) => ({ ...s, active: t.id, focus: s.focus + 1 }))}
              className={cx("flex h-7 shrink-0 items-center gap-1.5 rounded-lg px-2.5 text-xs", t.id === active ? "bg-active font-medium" : "text-muted hover:bg-hover")}>
              <SquareTerminal className="size-3.5" />{t.name}{list.length > 1 && ` ${t.id}`}
            </button>
          ))}
        </div>
        <IconButton label="New terminal" icon={Plus} side="top" disabled={list.length >= MAX_TERMINALS} onClick={newTerminal} />
        <IconButton label="End this terminal" icon={Trash2} side="top" className="ml-auto" onClick={() => window.desktop.terminal.end(active)} />
        <IconButton label="Hide terminal" icon={ChevronDown} side="top" onClick={hideTerminal} />
      </div>
      <div className="min-h-0 flex-1 pr-1 pb-2 pl-4">
        <Suspense>
          {list.map((t) => <div key={t.id} className={cx("h-full", t.id !== active && "hidden")}><Screen id={t.id} shown={shown && t.id === active} focus={focus} /></div>)}
        </Suspense>
      </div>
    </section>
  );
}
