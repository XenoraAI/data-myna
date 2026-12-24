// Runs before setup, dev and build. With an older Node.js, npm leaves out the packages made for this system, and the
// build then stops with "Cannot find native binding". Plain old syntax: it has to run on that older Node.js.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

/** What is wrong with this Node.js, or "". `needed` is "22.12"; `translated`: an Intel Node.js on Apple silicon. */
export function problem(version, needed, translated) {
  const [major, minor] = version.replace("v", "").split(".").map(Number);
  const [wantMajor, wantMinor] = needed.split(".").map(Number);
  const old = major < wantMajor || (major === wantMajor && minor < wantMinor);
  if (!old && !translated) return "";
  return `DataMyna needs Node.js ${needed} or newer${translated ? " for Apple silicon" : ""}, but this terminal uses ${version}${translated ? " for Intel" : ""}. `
    + "Install it from https://nodejs.org (with nvm: `nvm install`), then run `npm run setup` and try again.";
}

function isTranslated() {
  if (process.platform !== "darwin" || process.arch !== "x64") return false;
  try {
    return execFileSync("/usr/sbin/sysctl", ["-n", "hw.optional.arm64"], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim() === "1";
  } catch (e) {
    return false; // an Intel Mac does not know this setting
  }
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { engines } = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
  const text = problem(process.version, engines.node.replace(">=", ""), isTranslated());
  if (text) {
    console.error(`\n${text}\n`);
    process.exit(1);
  }
}
