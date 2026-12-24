// Writes THIRD_PARTY_NOTICES.txt: every package that ends up in the installers, with its license text.
// Stops at a license that does not go with Apache 2.0 (GPL, AGPL and the like).
import { spawnSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

const LIST = `
import json, sys
from importlib import metadata
SKIP = {"pyinstaller-hooks-contrib", "pytest", "pluggy", "iniconfig", "ruff", "altgraph", "setuptools", "pip", "macholib", "pefile", "pywin32-ctypes"}
out = []
for d in metadata.distributions():
    m = d.metadata
    if d.name.lower() in SKIP: continue
    kinds = [c.split("::")[-1].strip() for c in m.get_all("Classifier", []) if c.startswith("License")]
    short = m.get("License-Expression") or ((m.get("License") or "").strip().splitlines() or [""])[0][:80] or ", ".join(kinds)
    texts = [f.read_text() for f in d.files or [] if ".dist-info" in str(f) and any(w in f.name.upper() for w in ("LICEN", "COPYING", "NOTICE"))]
    out.append({"name": d.name, "version": d.version, "license": short, "text": "\\n\\n".join(texts)})
out.append({"name": "Python", "version": sys.version.split()[0], "license": "PSF-2.0", "text": "https://docs.python.org/3/license.html"})
print(json.dumps(out))`;
const python = path.resolve("engine/.venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const { stdout, stderr, status } = spawnSync(python, ["-c", LIST], { encoding: "utf8", maxBuffer: 1 << 28, env: { ...process.env, PYTHONUTF8: "1" } });
if (status) { console.error(stderr); process.exit(1); }

/** LGPL is fine for a library that stays a separate file. PyInstaller's GPL has an exception for what it bundles. */
function allowed(name, license) {
  if (license && (name === "pyinstaller" || !/\bA?GPL|General Public|SSPL|BUSL|Commons Clause|UNLICENSED|Proprietary/i.test(license.replace(/LGPL[-\w.]*|Lesser General Public/gi, "")))) return;
  console.error(`${name}: the license "${license}" may not go with Apache 2.0`);
  process.exitCode = 1;
}

const line = "-".repeat(80);
const engine = JSON.parse(stdout).sort((a, b) => a.name.localeCompare(b.name))
  .map((p) => allowed(p.name, p.license) ?? `${line}\n${p.name} ${p.version} (${p.license})\n\n${p.text.trim()}\n`);
const app = readFileSync("dist/licenses.md", "utf8"); // written by Vite
for (const [, name, license] of app.matchAll(/^## (.+?) - .* \((.*)\)$/gm)) allowed(name, license);
const pty = JSON.parse(readFileSync("node_modules/node-pty/package.json", "utf8")); // not in Vite's list: the main process loads it
allowed("node-pty", pty.license);
const terminal = `${line}\nnode-pty ${pty.version} (${pty.license})\n\n${readFileSync("node_modules/node-pty/LICENSE", "utf8").trim()}\n`;
writeFileSync("THIRD_PARTY_NOTICES.txt", `DataMyna contains the software below, under these licenses.\n\nPART 1: THE APP WINDOW\n\n${app}\n${terminal}\n\nPART 2: THE ENGINE\n\n${engine.join("\n")}`);
console.log(`THIRD_PARTY_NOTICES.txt: ${engine.length} engine packages and the app's`);
