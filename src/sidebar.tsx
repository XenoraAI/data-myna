import { APP_NAME } from "@/lib/name";
import { Database, ListChecks, Loader2, MessageSquare, MoreHorizontal, PanelLeft, Pencil, Pin, PinOff, Search, Settings, FileCode2, SquareTerminal, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type Chat } from "./lib/api";
import { forgetChat, useOpenChats } from "./lib/chats";
import { chats, loadChats, sidebar, toastError, view, type View } from "./lib/state";
import { terminals, toggleTerminal } from "./terminal/state";
import { Button, Confirm, cx, Dialog, IconButton, Input, Menu, type Icon } from "./ui/primitives";

const cmd = window.desktop.platform === "darwin" ? "⌘" : "Ctrl+";

function NavItem({ icon: I, label, keys, to, active }: { icon: Icon; label: string; keys: string; to: View; active: boolean }) {
  return (
    <button type="button" onClick={() => view.set(to)} aria-current={active ? "page" : undefined}
      className={cx("group flex h-8 w-full items-center gap-2.5 rounded-lg px-2.5 text-sm transition-colors", active ? "bg-active font-medium" : "hover:bg-hover")}>
      <I className={cx("size-4", active ? "text-accent" : "text-muted")} />
      <span className="flex-1 text-left">{label}</span>
      <kbd className="font-sans text-xs text-faint opacity-0 transition-opacity group-hover:opacity-100">{cmd}{keys}</kbd>
    </button>
  );
}

function ChatRow({ chat, active, busy }: { chat: Chat; active: boolean; busy: boolean }) {
  const [dialog, setDialog] = useState<"rename" | "delete" | null>(null);
  const [title, setTitle] = useState(chat.title);
  const patch = (b: { title?: string; pinned?: boolean }) => api.patchChat(chat.id, b).then(loadChats).catch(toastError);
  const rename = () => { setDialog(null); if (title.trim() && title !== chat.title) void patch({ title: title.trim() }); };
  return (
    <li className={cx("group relative flex h-8 items-center rounded-lg transition-colors", active ? "bg-active" : "hover:bg-hover")}>
      <button type="button" onClick={() => view.set({ name: "ask", chat: chat.id })} aria-current={active ? "page" : undefined}
        className="h-full min-w-0 flex-1 truncate rounded-lg pr-8 pl-2.5 text-left" title={chat.title}>{chat.title}</button>
      {busy && <Loader2 aria-label="Working on an answer" className="absolute right-2.5 size-3.5 animate-spin text-accent group-hover:hidden" />}
      <Menu align="start" trigger={
        <button type="button" aria-label={`More for ${chat.title}`} className="absolute right-1 grid size-6 place-items-center rounded-md text-muted opacity-0 group-hover:opacity-100 hover:text-ink focus-visible:opacity-100 data-[state=open]:opacity-100">
          <MoreHorizontal className="size-4" />
        </button>
      } groups={[{ items: [
        { label: chat.pinned ? "Unpin" : "Pin", icon: chat.pinned ? PinOff : Pin, onSelect: () => patch({ pinned: !chat.pinned }) },
        { label: "Rename", icon: Pencil, onSelect: () => { setTitle(chat.title); setDialog("rename"); } },
      ] }, { items: [{ label: "Delete", icon: Trash2, danger: true, onSelect: () => setDialog("delete") }] }]} />
      <Dialog open={dialog === "rename"} onClose={() => setDialog(null)} title="Rename chat"
        footer={<><Button onClick={() => setDialog(null)}>Cancel</Button><Button variant="primary" onClick={rename}>Rename</Button></>}>
        <Input autoFocus aria-label="Chat name" maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") rename(); }} />
      </Dialog>
      {dialog === "delete" && (
        <Confirm title="Delete this chat?" text={`"${chat.title}" and its answers, with your votes on them, are removed from this computer. This can't be undone.`} action="Delete chat" onClose={() => setDialog(null)}
          onConfirm={async () => {
            forgetChat(chat.id);
            await api.deleteChat(chat.id);
            if (active) view.set({ name: "ask", chat: null });
            await loadChats();
          }} />
      )}
    </li>
  );
}

export function Sidebar() {
  const now = view.use();
  const list = chats.use();
  const open = useOpenChats();
  const terminal = terminals.use();
  const [q, setQ] = useState<string | null>(null);
  const [found, setFound] = useState<Chat[] | null>(null);
  useEffect(() => {
    if (!q?.trim()) return setFound(null);
    let live = true;
    api.chats(q).then((r) => live && setFound(r)).catch(toastError);
    return () => { live = false; };
  }, [q, list]);

  if (!sidebar.use()) return null;
  const current = now.name === "ask" ? now.chat : undefined;
  const rows = found ?? list;
  const groups = found ? [{ name: "Found", rows }] : [{ name: "Pinned", rows: rows.filter((c) => c.pinned) }, { name: "Recent", rows: rows.filter((c) => !c.pinned) }];
  return (
    <aside className="flex w-[248px] shrink-0 flex-col bg-side">
      <div className={`drag flex h-11 shrink-0 items-center gap-2 pr-3 ${window.desktop.platform === "darwin" ? "pl-[84px]" /* the window buttons */ : "pl-3"}`}>
        <span className="font-semibold">{APP_NAME}</span>
        <IconButton label="Hide sidebar" icon={PanelLeft} className="ml-auto" onClick={() => sidebar.set(false)} />
      </div>
      <nav aria-label="Main" className="space-y-0.5 px-2 pt-1">
        <NavItem icon={MessageSquare} label="New question" keys="N" to={{ name: "ask", chat: null }} active={current === null} />
        <NavItem icon={FileCode2} label="SQL Editor" keys="2" to={{ name: "editor" }} active={now.name === "editor"} />
        <NavItem icon={Database} label="Data sources" keys="3" to={{ name: "sources" }} active={now.name === "sources"} />
        <NavItem icon={ListChecks} label="Quality" keys="4" to={{ name: "quality" }} active={now.name === "quality"} />
      </nav>
      <div className="mt-4 flex h-7 items-center px-2">
        {q === null ? <>
          <h2 className="flex-1 pl-2.5 text-xs text-faint">Chats</h2>
          {list.length > 0 && <IconButton label="Search chats" icon={Search} onClick={() => setQ("")} />}
        </> : (
          <div className="relative flex-1">
            <Input autoFocus aria-label="Search chats" placeholder="Search chats" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === "Escape") setQ(null); }} className="h-7! pr-7" />
            <button type="button" aria-label="Close search" onClick={() => setQ(null)} className="absolute top-1.5 right-1.5 text-muted hover:text-ink"><X className="size-4" /></button>
          </div>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {!rows.length && <p className="px-2.5 py-1.5 text-xs text-faint">{found ? "No chat has that in its name." : "Your questions are kept here."}</p>}
        {groups.filter((g) => g.rows.length).map((g) => (
          <section key={g.name} aria-label={g.name} className="mb-2">
            {(g.name === "Pinned" || (g.name === "Recent" && list.some((c) => c.pinned))) && <h3 className="px-2.5 py-1 text-xs text-faint">{g.name}</h3>}
            <ul className="space-y-0.5">{g.rows.map((c) => <ChatRow key={c.id} chat={c} active={c.id === current} busy={!!open[c.id]?.runId} />)}</ul>
          </section>
        ))}
      </div>
      <div className="flex items-center gap-1 p-2">
        <NavItem icon={Settings} label="Settings" keys="," to={{ name: "settings" }} active={now.name === "settings"} />
        <IconButton label="Terminal (Ctrl+`)" icon={SquareTerminal} side="top" active={terminal.shown} onClick={toggleTerminal} />
      </div>
    </aside>
  );
}
