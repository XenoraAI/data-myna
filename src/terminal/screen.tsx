// Loaded when the first terminal opens: xterm is large.
import { FitAddon } from "@xterm/addon-fit";
import { Terminal, type ITheme } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { useEffect, useRef } from "react";
import { attach } from "./state";

const { platform, terminal } = window.desktop;
const mac = platform === "darwin";
const token = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();

function colors(): ITheme {
  const [ink, bg, red, green, yellow, blue, magenta, cyan] = ["ink", "bg", "bad", "good", "warn", "code-number", "code-name", "accent"].map(token);
  const dark = document.documentElement.classList.contains("dark");
  return {
    foreground: ink, background: bg, cursor: ink, cursorAccent: bg, selectionBackground: `${cyan}44`,
    black: dark ? token("line-strong") : ink, red, green, yellow, blue, magenta, cyan, white: dark ? ink : token("muted"),
    brightBlack: token("faint"), brightRed: red, brightGreen: green, brightYellow: yellow, brightBlue: blue, brightMagenta: magenta, brightCyan: cyan, brightWhite: ink,
  };
}

const open = new Map<number, { term: Terminal; fit: FitAddon }>();
new MutationObserver(() => open.forEach(({ term }) => { term.options.theme = colors(); })).observe(document.documentElement, { attributeFilter: ["class"] });

function create(id: number) {
  const term = new Terminal({ theme: colors(), fontFamily: token("font-mono") || "monospace", fontSize: 12.5, lineHeight: 1.25, scrollback: 5000, cursorBlink: true, minimumContrastRatio: 4.5, macOptionIsMeta: false });
  const fit = new FitAddon();
  term.loadAddon(fit);
  // The only way to the shell: what the person types or pastes, and xterm's own replies to the shell.
  term.onData((data) => void terminal.write({ id, data }));
  term.onResize(({ cols, rows }) => void terminal.resize({ id, cols, rows }));
  // False: xterm leaves the key to the app and the browser.
  term.attachCustomKeyEventHandler((e) => {
    if (e.ctrlKey && e.code === "Backquote") return false;
    if (mac && e.metaKey && e.key === "k") { if (e.type === "keydown") term.clear(); return false; }
    if (!mac && e.ctrlKey && e.shiftKey && e.code === "KeyV") return false; // the browser pastes
    if (!mac && e.ctrlKey && e.shiftKey && e.code === "KeyC") {
      e.preventDefault();
      if (e.type === "keydown" && term.hasSelection()) void navigator.clipboard.writeText(term.getSelection());
      return false;
    }
    return true;
  });
  open.set(id, { term, fit });
  attach(id, {
    write: (data) => term.write(data, () => void terminal.drawn({ id, count: data.length })),
    dispose: () => { open.delete(id); term.dispose(); },
  });
  return open.get(id)!;
}

export default function Screen({ id, shown, focus }: { id: number; shown: boolean; focus: number }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const { term, fit } = open.get(id) ?? create(id);
    if (term.element) box.current!.append(term.element);
    else term.open(box.current!);
    const watch = new ResizeObserver(() => { if (box.current?.offsetHeight) fit.fit(); });
    watch.observe(box.current!);
    return () => watch.disconnect();
  }, [id]);
  useEffect(() => { if (shown) open.get(id)?.term.focus(); }, [id, shown, focus]);
  return <div ref={box} className="selectable h-full" />;
}
