// Saved keys when the system's keychain refuses. Uses made-up profiles, and entries of its own that the app under test makes
// itself: macOS never asks a program about those. They are removed afterwards. So the question of macOS and a real "Deny"
// are not tested here. Never touches the app's own entry.
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { createCipheriv, createHmac, randomBytes } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { expect, test } from "@playwright/test";
// @ts-expect-error: a plain script without types
import { devApp } from "../../scripts/dev-app.mjs";

test.skip(process.platform !== "darwin", "the entries are those of macOS");

const root = path.resolve(import.meta.dirname, "../..");
const suffix = `-test-${randomBytes(4).toString("hex")}`;
const security = (command: string, name: string) => execFileSync("/usr/bin/security", [command, "-s", `${name}${suffix} Safe Storage`], { stdio: "ignore" });
const has = (name: string) => { try { security("find-generic-password", name); return true; } catch { return false; } };
const removeEntries = () => { if (has("DataMyna")) security("delete-generic-password", "DataMyna"); };
const key = () => randomBytes(32).toString("base64").replaceAll("+", "-").replaceAll("/", "_");
function fernet(k: string) {
  const raw = Buffer.from(k, "base64url"), iv = randomBytes(16), c = createCipheriv("aes-128-cbc", raw.subarray(16), iv);
  const body = Buffer.concat([Buffer.from([0x80]), Buffer.alloc(8), iv, c.update('{"api_key": "made-up"}'), c.final()]);
  return Buffer.concat([body, createHmac("sha256", raw.subarray(0, 16)).update(body).digest()]).toString("base64").replaceAll("+", "-").replaceAll("/", "_");
}

const own = key();
const dirs: string[] = [];
const folder = () => { const dir = mkdtempSync(path.join(tmpdir(), "datamyna-keys-")); dirs.push(dir); return dir; };

const running = new Set<ChildProcess>();
/** A wait that ends, and says for what it was. */
const within = <T,>(wait: Promise<T>, what: string) => { let t: NodeJS.Timeout; return Promise.race([wait, new Promise<never>((_, no) => { t = setTimeout(() => no(new Error(`Nothing for 40 seconds: ${what}`)), 40_000); })]).finally(() => clearTimeout(t)); };
type Reply = { result?: { value?: unknown }; exceptionDetails?: unknown };
/** The app, held by a debugger before its own code runs: `first` runs there. This also works in a packaged app. */
async function launch(dir: string, first: string) {
  const built = process.env.DM_APP;
  const env = { ...process.env, DM_USER_DATA: dir, DM_KEYCHAIN_SUFFIX: suffix, SHELL: "/bin/sh" };
  const child: ChildProcess = spawn(built ? path.resolve(built) : devApp(), ["--inspect-brk=0", ...(built ? [] : ["."])], { cwd: root, env, stdio: ["ignore", "ignore", "pipe"] });
  running.add(child);
  const gone = new Promise<number | null>((done) => child.once("exit", (c) => { running.delete(child); done(c); }));
  let log = "";
  const url = await within(new Promise<string>((done, fail) => {
    child.stderr!.on("data", (d) => { log += d; const m = log.match(/ws:\/\/\S+/); if (m) done(m[0]); });
    void gone.then(() => fail(new Error(log)));
  }), "the start of the app");
  const ws = new WebSocket(url);
  await within(new Promise((done) => { ws.onopen = done; }), "the debugger");
  let id = 0, paused = () => {};
  const wait = new Map<number, (r: Reply) => void>();
  const stopped = new Promise<void>((done) => { paused = done; });
  ws.onmessage = ({ data }) => { const m = JSON.parse(data); if (m.id) wait.get(m.id)?.(m.result ?? {}); if (m.method === "Debugger.paused") paused(); if (m.method === "Runtime.executionContextDestroyed") ws.close(); /* the app ends, and waits for this */ };
  const send = (method: string, params = {}) => new Promise<Reply>((done) => { wait.set(++id, done); ws.send(JSON.stringify({ id, method, params })); });
  const run = async (expression: string) => {
    const r = await within(Promise.race([send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true }), gone.then((): Reply => ({}))]), expression.slice(0, 200));
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
    return r.result?.value;
  };
  await send("Runtime.enable");
  await send("Debugger.enable");
  await send("Runtime.runIfWaitingForDebugger");
  await within(stopped, "the stop before the app's own code");
  await send("Runtime.evaluate", { expression: `globalThis.electron = process.getBuiltinModule("module").createRequire("/x.js")("electron"); ${first}` });
  await send("Debugger.disable");
  await send("Debugger.resume");
  const kill = async () => {
    ws.close();
    child.kill("SIGKILL");
    await gone;
    for (const f of ["SingletonLock", "SingletonSocket", "SingletonCookie"]) rmSync(path.join(dir, f), { force: true });
  };
  return { run, gone, kill, pid: child.pid!, log: () => log };
}

/** Runs this in the app's program with an entry's name, without the app itself. So the entry is its own. */
async function withEntry(name: string, expression: string) {
  const app = await launch(folder(), `{ const set = electron.app.setName.bind(electron.app); electron.app.setName = () => set("${name}${suffix}"); } /* whatever name the app wants */
    electron.app.requestSingleInstanceLock = () => false; electron.app.quit = () => {};`);
  try { return await app.run(`electron.app.whenReady().then(async () => { if (electron.app.getName() !== "${name}${suffix}") throw new Error("Not a test entry"); const fs = process.getBuiltinModule("fs"), box = electron.safeStorage; ${expression} })`); }
  finally { await app.kill(); }
}
/** The real app in its window, with a person's clicks. `stub` runs before it, in place of what a keychain would do. */
async function use(dir: string, stub = "") {
  const app = await launch(dir, `const show = electron.dialog.showMessageBox; electron.dialog.showMessageBox = (...a) => { process.stderr.write("\\nA BOX\\n"); return show(...a); }; ${stub}`);
  let code: number | null | undefined;
  void app.gone.then((c) => { code = c; });
  const page = (js: string) => app.run(`electron.BrowserWindow.getAllWindows()[0]?.webContents.executeJavaScript(${JSON.stringify(js)})`);
  const text = async () => String(await page("document.body.innerText") ?? "");
  const button = (name: string, act: string) => page(`(() => { const b = [...document.querySelectorAll("button")].filter((b) => (b.getAttribute("aria-label") ?? b.textContent).trim().startsWith(${JSON.stringify(name)}) && !b.disabled).at(-1); ${act} })()`);
  return {
    ...app, page, text,
    see: (what: string | RegExp) => expect.poll(text, { timeout: 15_000 }).toMatch(what),
    has: async (name: string) => !!await button(name, "return !!b;"),
    click: async (name: string) => { await expect.poll(() => button(name, "if (b) setTimeout(() => b.click()); return !!b;"), { message: `the button ${name}` }).toBe(true); },
    shot: async (name: string) => {
      mkdirSync(path.join(root, "test-results/shots"), { recursive: true });
      for (const theme of ["light", "dark"]) {
        await app.run(`electron.nativeTheme.themeSource = "${theme}"; new Promise((r) => setTimeout(r, 400))`);
        const png = await app.run("electron.BrowserWindow.getAllWindows()[0].webContents.capturePage().then((i) => i.toPNG().toString('base64'))");
        writeFileSync(path.join(root, "test-results/shots", `${name}-${theme}.png`), Buffer.from(String(png), "base64"));
      }
    },
    ended: async () => { await expect.poll(() => code !== undefined, { timeout: 5000, message: "the app ends within 5 seconds" }).toBe(true); return code; },
    quit: async () => { const t = Date.now(); void app.run("electron.app.quit()").catch(() => {}); await expect.poll(() => code !== undefined, { timeout: 5000 }).toBe(true); expect(app.log()).not.toContain("A BOX"); return Date.now() - t; },
  };
}
const READY = /What would you like to know|Welcome to DataMyna/;
const refuse = (...what: ("encrypt" | "decrypt")[]) => what.map((w) => `electron.safeStorage.${w}StringAsync = () => Promise.reject(new Error("no access to safeStorage"));`).join(" ");
/** With a saved API key, locked by the key in key.bin. */
async function profile() {
  const dir = folder(), app = await use(dir);
  await app.see(READY);
  await app.quit();
  const db = new DatabaseSync(path.join(dir, "data", "app.db"));
  db.prepare("insert into providers (id, secret) values ('openai', ?)").run(fernet(own));
  db.close();
  await withEntry("DataMyna", `fs.writeFileSync(${JSON.stringify(path.join(dir, "key.bin"))}, await box.encryptStringAsync("${own}"));`);
  return dir;
}
const secret = (dir: string) => { const db = new DatabaseSync(path.join(dir, "data", "app.db"), { readOnly: true }); try { return db.prepare("select secret from providers where id = 'openai'").get()?.secret; } finally { db.close(); } };
const REFUSED = "DataMyna can't open its saved keys, because macOS refused access.";
const settings = async (app: Awaited<ReturnType<typeof use>>) => { await app.click("Settings"); await app.see("Providers"); };

test.afterEach(() => { for (const c of running) c.kill("SIGKILL"); removeEntries(); }); // after a failed test, too
test.afterAll(() => { for (const d of dirs) rmSync(d, { recursive: true, force: true, maxRetries: 3 }); });

test("the entry has the name of the app, and a saved key works at the next start", async () => {
  const dir = await profile(), app = await use(dir);
  await app.see(READY);
  await settings(app);
  await app.see("Ready");
  await app.quit();
  expect(has("DataMyna")).toBe(true);
});

for (const [name, make] of [["a new user", async () => folder()], ["with saved keys", profile]] as const) test(`access refused, ${name}: the app opens, works and ends, and no key is lost`, async () => {
  const dir = await make(), file = () => existsSync(path.join(dir, "key.bin")) && readFileSync(path.join(dir, "key.bin"), "hex");
  const before = file(), saved = existsSync(path.join(dir, "data")) && secret(dir);
  const app = await use(dir, refuse("encrypt", "decrypt"));
  await app.see(READY);
  await app.see(REFUSED);
  await app.click("How to allow it");
  await app.see("Nothing is lost");
  await app.shot("72-no-access");
  await app.run('electron.BrowserWindow.getAllWindows()[0].webContents.sendInputEvent({ type: "keyDown", keyCode: "Escape" })');
  await expect.poll(() => app.text()).not.toContain("Nothing is lost");
  if (!saved) { await app.click(await app.has("Try it with sample data") ? "Try it with sample data" : "SQL Editor"); await app.see(/What would you like to know|New query/); }
  await settings(app);
  await app.click(saved ? "Change" : "Add key");
  await app.page(`(() => { const i = document.querySelector("input[type=password]"); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(i, "made-up"); i.dispatchEvent(new Event("input", { bubbles: true })); })()`);
  await app.click("Check and save");
  await app.see("This can't be saved now.");
  expect(await app.text()).not.toMatch(/safeStorage|Error:|Nothing is lost/);
  await app.shot("73-not-saved");
  expect(readFileSync(path.join(dir, "data", "engine.log"), "utf8")).toContain("no access to safeStorage");
  expect([file(), secret(dir)]).toEqual([before, saved || undefined]);
  await app.click("Try again");
  expect(await app.ended()).toBe(75);
  expect(app.log()).not.toContain("A BOX");
  const after = await use(dir); // allowed now
  await after.see(READY);
  expect(await after.text()).not.toContain("refused");
  await after.quit();
  if (saved) expect([file(), secret(dir)]).toEqual([before, saved]);
});

test("refused only for writing", async () => {
  const dir = folder();
  const write = await use(dir, refuse("encrypt"));
  await write.see(REFUSED);
  await write.quit();
  expect(existsSync(path.join(dir, "key.bin"))).toBe(false); // no key in plain text either
});

test("a key file that does not open is not replaced without a click when it locks something", async () => {
  const dir = await profile(), key = readFileSync(path.join(dir, "key.bin"), "hex");
  const read = await use(dir, refuse("decrypt"));
  await read.see("because their file is damaged");
  await read.quit();
  expect(readFileSync(path.join(dir, "key.bin"), "hex")).toBe(key);
});

test("a key file that does not open and locks nothing is put aside without a word", async () => {
  const dir = folder(), first = await use(dir);
  await first.see(READY);
  await first.quit();
  const key = readFileSync(path.join(dir, "key.bin"), "hex");
  security("delete-generic-password", "DataMyna"); // the next entry has another password
  for (let i = 0; i < 2; i++) {
    const app = await use(dir);
    await app.see(READY);
    expect(await app.text()).not.toContain("saved keys");
    await app.quit();
  }
  const [file, ...more] = readdirSync(dir).filter((f) => f.endsWith(".bak"));
  expect([readFileSync(path.join(dir, file), "hex"), more]).toEqual([key, []]);
});

test("a damaged key file: new keys after a click, and the file is kept", async () => {
  const dir = await profile();
  writeFileSync(path.join(dir, "key.bin"), "damaged");
  const app = await use(dir);
  await app.see("because their file is damaged");
  await app.click("Start with new keys");
  await app.see("The damaged file is kept.");
  await app.click("Start with new keys");
  await expect.poll(() => app.text()).not.toContain("damaged");
  await settings(app);
  await app.see("Enter again");
  await app.quit();
  const [file] = readdirSync(dir).filter((f) => /^key\.bin\.\d+\.bak$/.test(f));
  expect(readFileSync(path.join(dir, file), "utf8")).toBe("damaged");
  const again = await use(dir);
  await again.see(READY);
  expect(await again.text()).not.toContain("saved keys");
  await again.quit();
});

test("the question of macOS stays open: the window is there, says so, and can be quit", async () => {
  const app = await use(folder(), 'electron.safeStorage.encryptStringAsync = () => new Promise(() => {});');
  await app.see("If macOS asks about “DataMyna Safe Storage”, answer that first.");
  expect(await app.quit()).toBeLessThan(5000);
});

test("the engine hangs: the app still quits", async () => {
  const app = await use(folder());
  await app.see(READY);
  const engine = execFileSync("sh", ["-c", `pgrep -P ${app.pid} -f "run.py|datamyna-engine"`]).toString().trim().split("\n").map(Number);
  for (const p of engine) process.kill(p, "SIGSTOP");
  try { expect(await app.quit()).toBeLessThan(5000); } finally { for (const p of engine) { try { process.kill(p, "SIGKILL"); } catch { /* gone */ } } }
});

test("the app opens no message box: without a window, one blocks the whole app on macOS", () => {
  for (const f of readdirSync(path.join(root, "electron"))) expect(readFileSync(path.join(root, "electron", f), "utf8"), f).not.toMatch(/showMessageBox|showErrorBox/);
});

test("the app can be quit while something is attached to its window", async () => {
  const app = await use(folder());
  await app.see(READY);
  // Attached as a message or the choice of a file would be, but with a page in it: on GitHub's Intel Mac every app stops as soon
  // as it makes a message or a file window of macOS, also one of a few lines without our code.
  void app.run('{ const { app, BrowserWindow } = electron, [parent] = BrowserWindow.getAllWindows(); parent.once("sheet-begin", () => setTimeout(() => app.quit(), 1000)); void new BrowserWindow({ parent, modal: true, width: 300, height: 200 }).loadURL("about:blank"); }').catch(() => {});
  await expect.poll(() => app.ended().then(() => true, () => false), { timeout: 30_000, message: "the app ends" }).toBe(true);
});
