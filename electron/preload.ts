import { contextBridge, ipcRenderer, webUtils } from "electron";
import type { EngineInfo, Repair } from "./engine";
import type { Keys } from "./keys";

const api = {
  platform: process.platform,
  engine: (): Promise<EngineInfo> => ipcRenderer.invoke("engine"),
  /** After a start that failed. */
  retryEngine: (repair: Repair): Promise<EngineInfo> => ipcRenderer.invoke("engine-retry", repair),
  about: (): Promise<{ version: string; dataDir: string; keychain: boolean }> => ipcRenderer.invoke("about"),
  /** `problem`: why saved keys are off. */
  keys: (): Promise<{ problem: Keys["problem"] }> => ipcRenderer.invoke("keys"),
  /** Starts the app again, so that the system asks once more. */
  retryKeys: (): Promise<void> => ipcRenderer.invoke("keys-retry"),
  freshKeys: (): Promise<boolean> => ipcRenderer.invoke("keys-fresh"),
  chooseFiles: (): Promise<string[]> => ipcRenderer.invoke("choose-files"),
  pathOf: (file: File) => webUtils.getPathForFile(file),
  openSql: (): Promise<{ name: string; text: string } | { error: string } | null> => ipcRenderer.invoke("open-sql"),
  saveSql: (file: { name: string; text: string }): Promise<string | null> => ipcRenderer.invoke("save-sql", file),
  /** Where to export to. The engine writes the file. */
  chooseExport: (file: { name: string; kind: "csv" | "json" | "xlsx" }): Promise<string | null> => ipcRenderer.invoke("choose-export", file),
  openDataFolder: () => ipcRenderer.invoke("open-data-folder"),
  terminal: {
    start: (size: { cols: number; rows: number }): Promise<{ id: number; name: string }> => ipcRenderer.invoke("terminal-start", size),
    write: (to: { id: number; data: string }): Promise<void> => ipcRenderer.invoke("terminal-write", to),
    resize: (to: { id: number; cols: number; rows: number }): Promise<void> => ipcRenderer.invoke("terminal-resize", to),
    drawn: (what: { id: number; count: number }): Promise<void> => ipcRenderer.invoke("terminal-drawn", what),
    end: (id: number): Promise<void> => ipcRenderer.invoke("terminal-end", id),
    /** Output of a shell; null when it has ended. */
    on: (fn: (id: number, data: string | null) => void) => { ipcRenderer.on("terminal", (_e, id: number, data: string | null) => fn(id, data)); },
  },
  setTheme: (theme: "system" | "light" | "dark") => ipcRenderer.invoke("theme", theme),
  on: (event: "command" | "engine-restarted", fn: (arg: string) => void) => {
    const listener = (_e: unknown, arg: string) => fn(arg);
    ipcRenderer.on(event, listener);
    return () => { ipcRenderer.off(event, listener); };
  },
};

export type Desktop = typeof api;
contextBridge.exposeInMainWorld("desktop", api);
