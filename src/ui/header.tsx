import { PanelLeft } from "lucide-react";
import type { ReactNode } from "react";
import { sidebar } from "@/lib/state";
import { cx, IconButton } from "./primitives";

const { platform } = window.desktop;

/** The top strip of every screen. It also moves the window. `part`: this strip is only the left or right piece of it. */
export function Header({ children, line, part }: { children?: ReactNode; line?: boolean; part?: "left" | "right" }) {
  const shown = sidebar.use();
  return (
    <header className={cx("drag flex h-11 shrink-0 items-center gap-2 px-3", line && "border-b",
      !shown && part !== "right" && platform === "darwin" && "pl-20", part !== "left" && platform !== "darwin" && "pr-36" /* the system's window buttons */)}>
      {!shown && part !== "right" && <IconButton label="Show sidebar" icon={PanelLeft} onClick={() => sidebar.set(true)} />}
      {children}
    </header>
  );
}

/** A screen that reads like a page: one column in the middle. */
export function Page({ title, text, actions, back, children }: { title: string; text?: ReactNode; actions?: ReactNode; back?: ReactNode; children: ReactNode }) {
  return (
    <div className="flex h-full flex-col">
      <Header>{back}</Header>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[820px] px-8 pt-4 pb-16">
          <div className="mb-6 flex items-start gap-4">
            <div className="min-w-0 flex-1">
              <h1 className="text-xl font-semibold tracking-[-0.01em] text-balance">{title}</h1>
              {text && <p className="mt-1 text-sm text-muted">{text}</p>}
            </div>
            {actions}
          </div>
          {children}
        </div>
      </div>
    </div>
  );
}
