import { existsSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { spawn, type IPty } from "node-pty";

const MAX = 10;
const BATCH_MS = 10;
const BEHIND = 400_000; // characters the page has not drawn yet: above this the shell waits

interface Shell { pty: IPty; out: string; timer?: NodeJS.Timeout; behind: number; paused: boolean }

function shellOf(): [string, string[]] {
  if (process.platform === "win32") {
    const pwsh = (process.env.PATH ?? "").split(path.delimiter).some((dir) => dir && existsSync(path.join(dir, "pwsh.exe")));
    return [pwsh ? "pwsh.exe" : "powershell.exe", []];
  }
  // A login shell on a Mac: an app started from the Dock has almost no PATH of its own.
  return process.platform === "darwin" ? [process.env.SHELL || "/bin/zsh", ["-l"]] : [process.env.SHELL || "/bin/bash", []];
}

function environment() {
  const env: Record<string, string> = {};
  for (const [name, value] of Object.entries(process.env)) if (value !== undefined && !/^(DM_|ELECTRON_|NODE_OPTIONS$|npm_)/i.test(name)) env[name] = value;
  if (!env.LANG && !env.LC_ALL) env.LANG = "en_US.UTF-8";
  return { ...env, TERM_PROGRAM: "DataMyna", COLORTERM: "truecolor" };
}

const size = (n: unknown, fallback: number) => (Number.isInteger(n) && (n as number) > 0 && (n as number) <= 1000 ? (n as number) : fallback);

/** The shells of the terminal panel. The page never chooses the program, its arguments, environment or folder. */
export class Terminals {
  private shells = new Map<number, Shell>();
  private last = 0;

  /** `send`: output for the page; null when the shell has ended. */
  constructor(private send: (id: number, data: string | null) => void) {}

  start = ({ cols, rows }: { cols: unknown; rows: unknown }) => {
    if (this.shells.size >= MAX) throw new Error(`${MAX} terminals are open. End one first.`);
    const [file, args] = shellOf();
    const pty = spawn(file, args, { name: "xterm-256color", cols: size(cols, 80), rows: size(rows, 24), cwd: homedir(), env: environment() });
    const id = ++this.last;
    const shell: Shell = { pty, out: "", behind: 0, paused: false };
    this.shells.set(id, shell);
    pty.onData((data) => {
      shell.out += data;
      shell.timer ??= setTimeout(() => this.flush(id, shell), BATCH_MS);
    });
    pty.onExit(() => {
      if (!this.shells.delete(id)) return;
      this.flush(id, shell);
      this.send(id, null);
    });
    return { id, name: path.basename(file, ".exe") };
  };

  write = ({ id, data }: { id: number; data: unknown }) => { if (typeof data === "string") this.shells.get(id)?.pty.write(data); };

  resize = ({ id, cols, rows }: { id: number; cols: unknown; rows: unknown }) => { this.shells.get(id)?.pty.resize(size(cols, 80), size(rows, 24)); };

  /** The page has drawn this many characters. */
  drawn = ({ id, count }: { id: number; count: unknown }) => {
    const shell = this.shells.get(id);
    if (!shell || !Number.isInteger(count)) return;
    shell.behind = Math.max(0, shell.behind - (count as number));
    if (shell.paused && shell.behind < BEHIND / 4) { shell.paused = false; shell.pty.resume(); }
  };

  end = (id: number) => { this.shells.get(id)?.pty.kill(); };

  endAll() {
    for (const shell of this.shells.values()) { clearTimeout(shell.timer); shell.pty.kill(); }
    this.shells.clear();
  }

  private flush(id: number, shell: Shell) {
    clearTimeout(shell.timer);
    shell.timer = undefined;
    if (!shell.out) return;
    shell.behind += shell.out.length;
    this.send(id, shell.out);
    shell.out = "";
    if (!shell.paused && shell.behind > BEHIND) { shell.paused = true; shell.pty.pause(); }
  }
}
