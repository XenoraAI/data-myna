// The decisions of the release workflow (.github/workflows/release.yml). It has two steps:
//   node scripts/may-release.mjs          before the build: prints "tag=", "build=" and "publish=" for the next jobs
//   node scripts/may-release.mjs draft    after it: waits for CI on the same commit, then makes the draft from installers/
// Both fail when a release was asked for that must not happen. Publishing the draft stays with a person.
import { execFileSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";

/** What starts a release: `event` "push" on main with a new version, "workflow_dispatch" with `release` ticked, or a tag.
 *  `existing`: the release of this version as { isDraft, files }, or null. Before the build no draft is visible. */
export function decide({ version, event, refType, refName, release, tagExists, existing }) {
  const tag = `v${version}`;
  if (refType === "tag") {
    if (refName !== tag) throw new Error(`The tag is ${refName}, but package.json says ${tag}.`);
    const done = !!existing && !existing.isDraft && existing.files.length > 0; // publishing a draft makes its tag, which starts this
    return { tag, build: !done, publish: !done };
  }
  if (event === "push") return { tag, build: true, publish: refName === "main" && !tagExists && !existing };
  if (!release) return { tag, build: true, publish: false };
  if (refName !== "main") throw new Error("Start a release on main, or push a tag.");
  if (tagExists || (existing && !existing.isDraft)) throw new Error(`${tag} exists already. Set a new version in package.json first.`);
  return { tag, build: true, publish: true };
}

/** Whether CI has passed on this commit; false while it runs. `runs`: the runs of ci.yml. Only those after a push count:
 *  a pull request tests another commit. */
export function ciPassed(runs, sha) {
  const last = runs.filter((r) => r.head_sha === sha && r.event === "push").sort((a, b) => b.run_number - a.run_number)[0];
  if (last && last.status !== "completed") return false;
  if (last?.conclusion !== "success") throw new Error(`CI has not passed on this commit (${last?.conclusion ?? "it did not run"}). Start this again when it has.`);
  return true;
}

/** The calls of `gh release` for these files. A published release only gets files that it lacks; nothing in it is replaced. */
export function commands({ tag, sha, files, existing }) {
  if (!existing) return [["create", tag, ...files, "--draft", "--target", sha, "--title", `DataMyna ${tag.slice(1)}`, "--notes-file", ".github/release-notes.md"]];
  if (existing.isDraft) return [["upload", tag, ...files, "--clobber"], ["edit", tag, "--target", sha]]; // its notes stay
  const missing = files.filter((f) => !existing.files.includes(f.split("/").at(-1)));
  return missing.length ? [["upload", tag, ...missing]] : [];
}

const gh = (...args) => execFileSync("gh", args, { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });

function find(tag) {
  try {
    const { isDraft, assets } = JSON.parse(gh("release", "view", tag, "--json", "isDraft,assets"));
    return { isDraft, files: assets.map((a) => a.name) };
  } catch (e) {
    if (/release not found/i.test(String(e.stderr))) return null;
    throw e; // not knowing is not the same as "there is none"
  }
}

async function run(step) {
  const { GITHUB_EVENT_NAME, GITHUB_REF_TYPE, GITHUB_REF_NAME, GITHUB_SHA, GITHUB_REPOSITORY, RELEASE } = process.env;
  const { version } = JSON.parse(readFileSync("package.json", "utf8"));
  const existing = find(`v${version}`);
  const { tag, build, publish } = decide({
    version, existing, event: GITHUB_EVENT_NAME, refType: GITHUB_REF_TYPE, refName: GITHUB_REF_NAME, release: RELEASE === "true",
    tagExists: !!execFileSync("git", ["ls-remote", "--tags", "origin", `refs/tags/v${version}`], { encoding: "utf8" }).trim(),
  });
  const passed = () => ciPassed(JSON.parse(gh("api", `repos/${GITHUB_REPOSITORY}/actions/workflows/ci.yml/runs?head_sha=${GITHUB_SHA}&per_page=100`)).workflow_runs, GITHUB_SHA);
  if (step !== "draft") {
    // After a merge, CI has only just begun; the draft waits for it.
    if (publish && GITHUB_EVENT_NAME !== "push" && !passed()) throw new Error("CI is still running on this commit. Start this again when it has passed.");
    console.log(`tag=${tag}\nbuild=${build}\npublish=${publish}`);
    return;
  }
  if (!publish) return console.log(`::notice::There is a release or a draft of ${tag} already, and it was left as it is.`);
  for (let minutes = 0; !passed(); minutes++) {
    if (minutes === 40) throw new Error("CI did not end in 40 minutes. Start this job again when it has passed.");
    await sleep(60_000);
  }
  const files = readdirSync("installers").map((f) => `installers/${f}`);
  if (!files.length) throw new Error("There are no installers.");
  for (const args of commands({ tag, sha: GITHUB_SHA, files, existing: find(tag) })) console.log(gh("release", ...args));
}

if (process.argv[1] === import.meta.filename) {
  try {
    await run(process.argv[2]);
  } catch (e) {
    console.error(`::error::${e.message}${e.stderr ? ` ${e.stderr}` : ""}`.replaceAll("\n", " "));
    process.exit(1);
  }
}
