import { spawn, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createWriteStream } from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { app } from "electron";
import type { Keys } from "./keys";

/** Where the engine listens, or why it could not open the app's data. */
export type EngineInfo = { url: string; token: string } | { problem: { code: string; message: string; hint: string | null } };
/** What to do with a damaged database: take the last good copy, or start empty. The damaged file is kept. */
export type Repair = "" | "restore" | "empty";

/** Starts the Python engine and restarts it if it ever stops. */
export class Engine {
  info: Promise<EngineInfo>;
  private child?: ChildProcess;
  private quitting = false;
  private failed = false; // the last start; it is not tried again by itself

  constructor(private dataDir: string, private keys: Keys, private onRestart: () => void) {
    this.info = this.start();
  }

  private command(): [string, string[]] {
    const exe = process.platform === "win32" ? ".exe" : "";
    if (app.isPackaged) return [path.join(process.resourcesPath, "engine", `datamyna-engine${exe}`), []];
    const venv = path.join(app.getAppPath(), "engine", ".venv", process.platform === "win32" ? "Scripts" : "bin", `python${exe}`);
    return [venv, [path.join(app.getAppPath(), "engine", "src", "run.py")]];
  }

  /** Try again, after a start that failed. */
  retry(repair: Repair): Promise<EngineInfo> {
    if (this.failed) {
      this.info = this.start(repair);
      this.info.catch(() => {}); // the page shows it
    }
    return this.info;
  }

  /** Starts the engine again with other keys. */
  async useKeys(keys: Keys) {
    this.keys = keys;
    const old = this.child;
    this.child = undefined;
    this.info = (async () => {
      if (old && old.exitCode === null && old.signalCode === null) {
        const gone = new Promise((done) => old.once("exit", done));
        old.stdin?.end();
        const late = setTimeout(() => old.kill("SIGKILL"), 5000);
        await gone;
        clearTimeout(late);
      }
      return this.start();
    })();
    await this.info.catch(() => {}); // the page shows it
    this.onRestart();
  }

  private start(repair: Repair = ""): Promise<EngineInfo> {
    this.failed = false;
    const token = randomBytes(32).toString("hex");
    const [cmd, args] = this.command();
    const env = { ...process.env, PYTHONUTF8: "1", DM_DEV_ORIGIN: process.env.DM_DEV_URL ?? "" };
    const child = this.child = spawn(cmd, args, { stdio: ["pipe", "pipe", "pipe"], env, windowsHide: true });
    const log = createWriteStream(path.join(this.dataDir, "engine.log")); // this run only
    if (this.keys.problem) log.write(`The saved keys did not open (${this.keys.problem}): ${this.keys.details}\n`);
    child.stderr!.pipe(log);
    // Its stdin stays open: the engine exits when it closes, also when the app crashes.
    child.stdin!.on("error", () => {});
    child.stdin!.write(JSON.stringify({ DATA_DIR: this.dataDir, TOKEN: token, SECRET_KEY: this.keys.key, REPAIR: repair }) + "\n");
    const began = Date.now();
    return new Promise((resolve, reject) => {
      createInterface({ input: child.stdout! }).once("line", (line) => {
        const { port, problem } = JSON.parse(line);
        this.failed = !!problem;
        resolve(problem ? { problem } : { url: `http://127.0.0.1:${port}`, token });
      });
      child.once("error", (e) => { this.failed = true; reject(e); });
      child.once("exit", (code) => {
        if (this.child !== child) return; // another one took its place
        reject(new Error(`The engine stopped (code ${code}). Details are in ${path.join(this.dataDir, "engine.log")}`));
        this.failed ||= Date.now() - began < 5000; // stopping right after the start would only repeat
        if (this.quitting || this.failed) return;
        this.info = this.start();
        this.onRestart();
      });
    });
  }

  stop() {
    this.quitting = true;
    this.child?.stdin?.end();
  }
}
