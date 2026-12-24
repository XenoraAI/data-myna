// Whether a run of the release workflow may make a release. Prints "tag=" and "publish=" for the next jobs, and fails
// when a release was asked for that must not happen: another version, a tag that exists, or a commit without a green CI.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";

/** `runs`: the runs of ci.yml for this commit. Only those after a push count: a pull request tests another commit. */
export function decide({ version, refType, refName, release, tagExists, sha, runs }) {
  const tag = `v${version}`;
  if (refType === "tag") {
    if (refName !== tag) throw new Error(`The tag is ${refName}, but package.json says ${tag}.`);
  } else if (!release) return { tag, publish: false };
  else if (refName !== "main") throw new Error("Start a release on main, or push a tag.");
  else if (tagExists) throw new Error(`${tag} exists already. Set a new version in package.json first.`);
  const last = runs.filter((r) => r.head_sha === sha && r.event === "push").sort((a, b) => b.run_number - a.run_number)[0];
  if (last?.status !== "completed" || last.conclusion !== "success")
    throw new Error(`CI has not passed on this commit (${last ? last.conclusion ?? last.status : "it did not run"}). Start this again when it has.`);
  return { tag, publish: true };
}

if (process.argv[1] === import.meta.filename) {
  const { GITHUB_REF_TYPE, GITHUB_REF_NAME, GITHUB_SHA, GITHUB_REPOSITORY, RELEASE } = process.env;
  const { version } = JSON.parse(readFileSync("package.json", "utf8"));
  const release = RELEASE === "true";
  const out = (cmd, ...args) => execFileSync(cmd, args, { encoding: "utf8" });
  try {
    const { tag, publish } = decide({
      version, refType: GITHUB_REF_TYPE, refName: GITHUB_REF_NAME, release, sha: GITHUB_SHA,
      tagExists: !!out("git", "tag", "--list", `v${version}`).trim(),
      runs: release || GITHUB_REF_TYPE === "tag" ? JSON.parse(out("gh", "api", `repos/${GITHUB_REPOSITORY}/actions/workflows/ci.yml/runs?head_sha=${GITHUB_SHA}&per_page=100`)).workflow_runs : [],
    });
    console.log(`tag=${tag}\npublish=${publish}`);
  } catch (e) {
    console.error(`::error::${e.message}`);
    process.exit(1);
  }
}
