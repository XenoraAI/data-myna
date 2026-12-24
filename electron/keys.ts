import { randomBytes } from "node:crypto";
import { existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { app, safeStorage } from "electron";

/** `key`: encrypts saved API keys and passwords; the system's keychain locks the file it is in. Empty when that did not
 *  work: the app then runs without saved keys and saves none. refused: the keychain gives no access. damaged: it does, but
 *  not this file opens. `details` is for the log. */
export interface Keys { key: string; problem: "" | "refused" | "damaged"; details: string }

const newKey = () => randomBytes(32).toString("base64").replaceAll("+", "-").replaceAll("/", "_");

/** Never replaces a key on its own: every saved password would be unreadable for good. */
export async function openKeys(file: string): Promise<Keys> {
  try {
    if (existsSync(file)) {
      const { result, shouldReEncrypt } = await safeStorage.decryptStringAsync(readFileSync(file));
      if (!/^[\w-]{43}=$/.test(result)) throw new Error("not a key"); // another entry can open a file by chance
      if (shouldReEncrypt) await store(file, result).catch(() => {}); // it opens as it is
      return { key: result, problem: "", details: "" };
    }
    const key = newKey();
    await store(file, key);
    return { key, problem: "", details: "" };
  } catch (e) {
    const open = existsSync(file) && await safeStorage.encryptStringAsync("x").then(() => true, () => false);
    return { key: "", problem: open ? "damaged" : "refused", details: String(e) };
  }
}

/** Whether anything is saved that the key locks. When in doubt, yes. */
export function hasSecrets(dir: string) {
  const file = path.join(dir, "app.db");
  if (!existsSync(file)) return false;
  try {
    const db = new DatabaseSync(file, { readOnly: true });
    try { return !!db.prepare("select 1 from providers where secret is not null union all select 1 from datasources where secret is not null").get(); }
    finally { db.close(); }
  } catch { return true; }
}

/** To go on without what a damaged file locks. The file is kept. */
export const putAside = (file: string) => renameSync(file, `${file}.${Date.now()}.bak`);

async function store(file: string, key: string) {
  const locked = await safeStorage.encryptStringAsync(key);
  writeFileSync(file, locked, { mode: 0o600, flush: true });
}

/** False on a Linux desktop without a keychain: the key is then only as safe as the user's files. */
export const keychainProtected = () =>
  process.platform !== "linux" || !["basic_text", "unknown"].includes(safeStorage.getSelectedStorageBackend());

/** A new start. Electron asks the keychain only once in each: after a refusal nothing else helps. */
export function restart() {
  const started = process.env.DM_DEV_URL || process.env.DM_USER_DATA; // by `npm run dev` or a test, which start it again
  if (!started) app.relaunch();
  app.exit(started ? 75 : 0);
}
