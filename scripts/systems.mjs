// Which systems package.yml builds the installers on. After a merge, and by hand: on all. For a pull request: on Linux and
// Windows, and on a Mac with Intel when it changes what goes into the installers or how they are built. Never on Apple
// silicon there: GitHub has so few of those machines that ordinary pull requests would wait for one in vain.
import { execFileSync } from "node:child_process";

const mac = "DataMyna.app/Contents/MacOS/DataMyna";
const LINUX = { name: "linux-x64", os: "ubuntu-22.04", app: "release/linux-unpacked/datamyna", screen: "xvfb-run -a" };
const WINDOWS = { name: "windows-x64", os: "windows-latest", app: "release/win-unpacked/DataMyna.exe" };
const INTEL = { name: "macos-x64", os: "macos-26-intel", app: `release/mac/${mac}` };
const APPLE = { name: "macos-arm64", os: "macos-latest", app: `release/mac-arm64/${mac}` };
const PACKAGING = /^(package(-lock)?\.json$|engine\/(requirements|engine\.spec)|electron\/|build\/|scripts\/|\.github\/workflows\/)/;

/** `changed`: the files of the pull request. */
export function systems(event, changed) {
  if (event !== "pull_request") return [LINUX, WINDOWS, INTEL, APPLE];
  return changed.some((f) => PACKAGING.test(f)) ? [LINUX, WINDOWS, INTEL] : [LINUX, WINDOWS];
}

if (process.argv[1] === import.meta.filename) {
  const event = process.env.GITHUB_EVENT_NAME;
  // A pull request is checked out as its merge with main, so the first parent is main.
  const changed = event === "pull_request" ? execFileSync("git", ["diff", "--name-only", "HEAD^1", "HEAD"], { encoding: "utf8" }).split("\n") : [];
  console.log(`systems=${JSON.stringify(systems(event, changed))}`);
}
