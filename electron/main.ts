import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { app, BrowserWindow, dialog, ipcMain, Menu, nativeTheme, net, protocol, session, shell, type MenuItemConstructorOptions } from "electron";
import { Engine, type Repair } from "./engine";
import { hasSecrets, keychainProtected, openKeys, putAside, restart, type Keys } from "./keys";
import { APP_NAME } from "../src/lib/name";
import { Terminals } from "./terminal";

const DEV_URL = process.env.DM_DEV_URL; // Vite, when started with `npm run dev`
const ORIGIN = "app://app";
const DIST = path.join(import.meta.dirname, "..", "dist");
const CSP = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; "
  + "connect-src http://127.0.0.1:*; form-action 'none'; frame-ancestors 'none'; base-uri 'none'";
const FILES = ["csv", "tsv", "xlsx", "json", "jsonl", "ndjson"];
const SQL_FILE = [{ name: "SQL", extensions: ["sql"] }];
const SQL_BYTES = 1_000_000; // what the engine accepts
const ICON = path.join(import.meta.dirname, "..", "build", "icon.png");
const mac = process.platform === "darwin";

// Before Electron is ready, for it takes the keychain entry with this name. Tests have entries of their own.
app.setName(APP_NAME + (process.env.DM_USER_DATA ? process.env.DM_KEYCHAIN_SUFFIX ?? "" : ""));
app.setPath("userData", process.env.DM_USER_DATA ?? path.join(app.getPath("appData"), APP_NAME));
app.commandLine.appendSwitch("disable-component-update"); // no calls home
protocol.registerSchemesAsPrivileged([{ scheme: "app", privileges: { standard: true, secure: true, supportFetchAPI: true } }]);

let window: BrowserWindow | undefined;
let engine: Engine | undefined;
let keys: Keys;
const terminals = new Terminals((id, data) => { if (window && !window.isDestroyed()) window.webContents.send("terminal", id, data); });
const dataDir = () => path.join(app.getPath("userData"), "data");
const stateFile = () => path.join(app.getPath("userData"), "window.json");

const colors = () => nativeTheme.shouldUseDarkColors ? { bg: "#111517", ink: "#e6ebeb" } : { bg: "#f5f7f7", ink: "#17211f" };
const overlay = () => ({ color: "#00000000", symbolColor: colors().ink, height: 44 });

function createWindow() {
  let bounds: Partial<Electron.Rectangle> & { maximized?: boolean } = { width: 1280, height: 820 };
  try { bounds = JSON.parse(readFileSync(stateFile(), "utf8")); } catch { /* first start */ }
  const { maximized, ...size } = bounds;
  window = new BrowserWindow({
    ...(DEV_URL ? { icon: ICON } : {}), // the installer sets it otherwise
    ...size, minWidth: 880, minHeight: 560, show: false, backgroundColor: colors().bg,
    titleBarStyle: mac ? "hiddenInset" : "hidden",
    ...(mac ? { trafficLightPosition: { x: 16, y: 15 } } : { titleBarOverlay: overlay() }),
    webPreferences: { preload: path.join(import.meta.dirname, "preload.cjs"), contextIsolation: true, sandbox: true, nodeIntegration: false,
      spellcheck: mac /* elsewhere Chromium would download dictionaries */ },
  });
  if (maximized) window.maximize();
  window.once("ready-to-show", () => window?.show());
  window.on("close", () => {
    if (window) writeFileSync(stateFile(), JSON.stringify({ ...window.getNormalBounds(), maximized: window.isMaximized() }));
  });
  window.on("closed", () => { window = undefined; terminals.endAll(); });
  window.webContents.on("did-start-navigation", (e) => { if (e.isMainFrame && !e.isSameDocument) terminals.endAll(); }); // a reload
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("https://")) void shell.openExternal(url);
    return { action: "deny" };
  });
  window.webContents.on("will-navigate", (e) => e.preventDefault());
  void window.loadURL(DEV_URL ?? `${ORIGIN}/index.html`);
}

function buildMenu() {
  const send = (command: string) => () => {
    if (!window) createWindow();
    window?.webContents.send("command", command);
  };
  const settings: MenuItemConstructorOptions = { label: "Settings…", accelerator: "CmdOrCtrl+,", click: send("settings") };
  const template: MenuItemConstructorOptions[] = [
    ...(mac ? [{
      label: app.name, submenu: [{ role: "about" }, { type: "separator" }, settings, { type: "separator" }, { role: "services" },
        { type: "separator" }, { role: "hide" }, { role: "hideOthers" }, { role: "unhide" }, { type: "separator" }, { role: "quit" }],
    } as MenuItemConstructorOptions] : []),
    {
      label: "File", submenu: [
        { label: "New question", accelerator: "CmdOrCtrl+N", click: send("ask") },
        { label: "New query tab", accelerator: "CmdOrCtrl+T", click: send("new-query") },
        { label: "Add data source…", accelerator: "CmdOrCtrl+Shift+A", click: send("add-source") },
        { type: "separator" }, ...(mac ? [{ role: "close" } as const] : [settings, { type: "separator" } as const, { role: "quit" } as const])],
    },
    { role: "editMenu" },
    {
      label: "View", submenu: [
        { label: "Ask", accelerator: "CmdOrCtrl+1", click: send("ask") },
        { label: "SQL Editor", accelerator: "CmdOrCtrl+2", click: send("editor") },
        { label: "Data sources", accelerator: "CmdOrCtrl+3", click: send("sources") },
        { label: "Quality", accelerator: "CmdOrCtrl+4", click: send("quality") },
        { label: "Show or hide sidebar", accelerator: "CmdOrCtrl+B", click: send("sidebar") },
        { id: "terminal", label: "Terminal", accelerator: "Ctrl+`", click: send("terminal") },
        { type: "separator" }, { role: "resetZoom" }, { role: "zoomIn" }, { role: "zoomOut" }, { role: "togglefullscreen" },
        ...(app.isPackaged ? [] : [{ type: "separator" } as const, { role: "reload" } as const, { role: "toggleDevTools" } as const])],
    },
    { role: "windowMenu" },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

/** Calls from the page. Only our own page may make them. */
function handle(channel: string, fn: (arg: never) => unknown) {
  ipcMain.handle(channel, (e, arg) => {
    const from = e.senderFrame?.url ?? "";
    if (!from.startsWith(`${ORIGIN}/`) && !(DEV_URL && from.startsWith(DEV_URL))) throw new Error("Not allowed");
    return fn(arg as never);
  });
}

/** One file window at a time: macOS never shows a second one, and what asked for it would wait for ever. */
let choosing = false;
async function choose<T>(ask: () => Promise<T>): Promise<T | null> {
  if (choosing) return null;
  choosing = true;
  try { return await ask(); } finally { choosing = false; }
}

/** A path from the save dialog that surely has this ending, so a page can never have another kind of file written. */
async function savePath(name: string, kind: string, label: string) {
  const safe = String(name).replace(/[^\p{L}\p{N} _-]+/gu, " ").trim().slice(0, 60) || "query";
  const filePath = (await choose(() => dialog.showSaveDialog(window!, { defaultPath: `${safe}.${kind}`, filters: [{ name: label, extensions: [kind] }] })))?.filePath;
  if (!filePath) return null;
  if (path.extname(filePath).toLowerCase() === `.${kind}`) return filePath;
  const full = `${filePath}.${kind}`; // the dialog has not asked about replacing this one
  if (existsSync(full)) throw new Error(`${path.basename(full)} already exists. Choose another name.`);
  return full;
}

async function main() {
  await app.whenReady();
  app.setName(APP_NAME);
  if (DEV_URL) app.dock?.setIcon(ICON);
  mkdirSync(dataDir(), { recursive: true });
  protocol.handle("app", async (request) => {
    const file = path.normalize(path.join(DIST, decodeURIComponent(new URL(request.url).pathname)));
    if (!file.startsWith(DIST + path.sep) || !existsSync(file)) return new Response("Not found", { status: 404 });
    const res = await net.fetch(pathToFileURL(file).toString());
    const headers = new Headers(res.headers);
    headers.set("Content-Security-Policy", CSP);
    return new Response(res.body, { headers });
  });
  // The app copies text and talks to its own engine on this computer. It needs nothing else.
  const allowed = new Set(["clipboard-sanitized-write", "local-network-access", "local-network", "loopback-network"]);
  session.defaultSession.setPermissionRequestHandler((_wc, permission, done) => done(allowed.has(permission)));
  session.defaultSession.setPermissionCheckHandler((_wc, permission) => allowed.has(permission));

  if (!mac) session.defaultSession.setSpellCheckerEnabled(false); // it would download dictionaries
  // The window does not wait for the keychain: macOS may be asking the person, who may take their time or refuse.
  const keyFile = path.join(app.getPath("userData"), "key.bin");
  const started = openKeys(keyFile).then(async (opened) => {
    if (opened.problem === "damaged" && !hasSecrets(dataDir())) { // nothing is locked by it
      putAside(keyFile);
      opened = await openKeys(keyFile);
    }
    keys = opened;
    engine = new Engine(dataDir(), keys, () => window?.webContents.send("engine-restarted", ""));
    engine.info.catch(() => {}); // the page shows it
    return engine;
  });
  handle("keys", async () => { await started; return { problem: keys.problem }; });
  handle("keys-retry", () => { end(); restart(); });
  handle("keys-fresh", async () => {
    if (keys.problem !== "damaged") return false;
    putAside(keyFile);
    keys = await openKeys(keyFile);
    await (await started).useKeys(keys);
    return !keys.problem;
  });
  handle("engine", async () => (await started).info);
  handle("engine-retry", async (repair: Repair) => (await started).retry(["restore", "empty"].includes(repair) ? repair : ""));
  handle("about", () => ({ version: app.getVersion(), dataDir: dataDir(), keychain: keychainProtected() }));
  handle("choose-files", async () => {
    const picked = await choose(() => dialog.showOpenDialog(window!, {
      properties: ["openFile", "multiSelections"], filters: [{ name: "CSV, Excel and JSON files", extensions: FILES }],
    }));
    return picked?.filePaths ?? [];
  });
  handle("open-sql", async () => {
    const file = (await choose(() => dialog.showOpenDialog(window!, { properties: ["openFile"], filters: SQL_FILE })))?.filePaths[0];
    if (!file) return null;
    if (path.extname(file).toLowerCase() !== ".sql") return { error: "Choose a file that ends in .sql." };
    if (statSync(file).size > SQL_BYTES) return { error: "This file is larger than 1 MB. Open a part of it instead." };
    return { name: path.basename(file, path.extname(file)), text: readFileSync(file, "utf8").replace(/^\ufeff/, "").replace(/\r\n?/g, "\n") };
  });
  handle("save-sql", async ({ name, text }: { name: string; text: string }) => {
    const file = await savePath(name, "sql", "SQL");
    if (file) writeFileSync(file, String(text));
    return file && path.basename(file);
  });
  handle("choose-export", ({ name, kind }: { name: string; kind: string }) => {
    const label = { csv: "CSV", json: "JSON", xlsx: "Excel" }[kind];
    if (!label) throw new Error("Not allowed");
    return savePath(name, kind, label);
  });
  handle("open-data-folder", () => shell.openPath(dataDir()));
  handle("terminal-start", terminals.start);
  handle("terminal-write", terminals.write);
  handle("terminal-resize", terminals.resize);
  handle("terminal-drawn", terminals.drawn);
  handle("terminal-end", terminals.end);
  handle("theme", (theme: "system" | "light" | "dark") => { nativeTheme.themeSource = theme; });
  nativeTheme.on("updated", () => {
    window?.setBackgroundColor(colors().bg);
    if (!mac) window?.setTitleBarOverlay(overlay());
  });
  buildMenu();
  createWindow();
  app.on("activate", () => { if (!window) createWindow(); });
}

const end = () => { terminals.endAll(); engine?.stop(); };

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on("second-instance", () => {
    if (window?.isMinimized()) window.restore();
    window?.focus();
  });
  app.on("window-all-closed", () => { if (!mac) app.quit(); });
  app.on("will-quit", end);
  void main();
}
