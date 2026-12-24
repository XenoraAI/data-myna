// The Python engine: `venv` prepares it for development, `lint` and `test` check it, `build` bundles it for the
// installer (PyInstaller cannot cross-compile, so build on the system you build for).
import { spawnSync } from "node:child_process";
import { existsSync, rmSync } from "node:fs";
import path from "node:path";

const dir = path.resolve("engine");
const win = process.platform === "win32";
const python = path.join(dir, ".venv", win ? "Scripts" : "bin", win ? "python.exe" : "python");

function run(cmd, args) {
  const { status, error } = spawnSync(cmd, args, { cwd: dir, stdio: "inherit" });
  if (error || status) {
    console.error(error?.message ?? `${path.basename(cmd)} failed`);
    process.exit(1);
  }
}

/** Python 3.11 to 3.14, whatever it is called here. */
function findPython() {
  const ok = "import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))";
  const names = [process.env.PYTHON, "python3.13", "python3.14", "python3.12", "python3.11", "python3", "python"].filter(Boolean);
  const found = names.find((n) => spawnSync(n, ["-c", ok]).status === 0);
  if (found) return found;
  console.error("Python 3.11 to 3.14 is needed: https://www.python.org/downloads/ (or set PYTHON to its path)");
  process.exit(1);
}

function venv() {
  if (!existsSync(python)) run(findPython(), ["-m", "venv", ".venv"]);
  run(python, ["-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", "requirements-dev.txt"]);
}

const task = process.argv[2];
if (task === "venv") venv();
else if (task === "lint") run(python, ["-m", "ruff", "check", "--quiet", "--select", "E9,F", "."]); // errors, not style
else if (task === "test") run(python, ["-m", "pytest", "-q", "tests"]);
else if (task === "build") {
  if (!existsSync(python)) venv();
  rmSync(path.join(dir, "dist"), { recursive: true, force: true });
  run(python, ["-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN", "engine.spec"]);
} else {
  console.error("usage: node scripts/engine.mjs venv | lint | test | build");
  process.exit(1);
}
