// The program that runs the app from source. On macOS the Dock and the menu bar take the name from the program's own
// bundle, so this makes a copy of Electron.app called DataMyna.app in .dev/. Its code and signature stay the same:
// the signature does not cover Info.plist, and the keychain would ask again after a new one.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import electron from "electron";

const ICON = "build/icon.icns";

export function devApp() {
  if (process.platform !== "darwin") return electron;
  try {
    const { productName, version, build } = JSON.parse(readFileSync("package.json", "utf8"));
    const from = path.resolve(electron, "../../.."); // Electron.app
    const app = path.resolve(".dev", `${productName}.app`);
    const run = path.join(app, "Contents/MacOS/Electron");
    const made = createHash("sha256").update(from + productName + version + build.appId)
      .update(readFileSync(path.join(from, "Contents/Info.plist"))).update(readFileSync(ICON)).update(readFileSync(import.meta.filename)).digest("hex");
    const stamp = path.resolve(".dev/made-from");
    if (existsSync(run) && existsSync(stamp) && readFileSync(stamp, "utf8") === made) return run;
    rmSync(".dev", { recursive: true, force: true });
    mkdirSync(".dev");
    execFileSync("cp", ["-Rc", from, app]); // -c: a clone, which takes no space
    const names = { CFBundleName: productName, CFBundleDisplayName: productName, CFBundleIdentifier: `${build.appId}.dev`, CFBundleShortVersionString: version, CFBundleVersion: version };
    for (const [key, value] of Object.entries(names)) execFileSync("plutil", ["-replace", key, "-string", value, path.join(app, "Contents/Info.plist")]);
    execFileSync("cp", [ICON, path.join(app, "Contents/Resources/electron.icns")]);
    writeFileSync(stamp, made);
    return run;
  } catch (e) {
    console.warn(`The Dock will say "Electron": the copy with the app's name could not be made. ${e.message}`);
    return electron;
  }
}
