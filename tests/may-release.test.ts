import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
// @ts-expect-error: a plain script without types
import { ciPassed, commands, decide } from "../scripts/may-release.mjs";
// @ts-expect-error: a plain script without types
import { systems } from "../scripts/systems.mjs";

const merge = { version: "1.2.0", event: "push", refType: "branch", refName: "main", release: false, tagExists: false, existing: null };
const hand = { ...merge, event: "workflow_dispatch", release: true };
const tag = { ...merge, refType: "tag", refName: "v1.2.0", tagExists: true };
const draft = { isDraft: true, files: ["a.deb"] }, published = { isDraft: false, files: ["a.deb"] };
const answer = (build: boolean, publish: boolean) => ({ tag: "v1.2.0", build, publish });

test("a merge with a new version makes a draft, once", () => {
  assert.deepEqual(decide(merge), answer(true, true));
  for (const more of [{ tagExists: true }, { existing: draft }, { existing: published }, { refName: "topic" }])
    assert.deepEqual(decide({ ...merge, ...more }), answer(true, false)); // the installers are built and tested all the same
});

test("by hand: a draft on main, also again, and never over a release", () => {
  assert.deepEqual(decide(hand), answer(true, true));
  assert.deepEqual(decide({ ...hand, existing: draft }), answer(true, true));
  assert.deepEqual(decide({ ...hand, release: false, refName: "topic" }), answer(true, false));
  assert.throws(() => decide({ ...hand, tagExists: true }), /exists already/);
  assert.throws(() => decide({ ...hand, existing: published }), /exists already/);
  assert.throws(() => decide({ ...hand, refName: "topic" }), /on main/);
});

test("a tag: a release, but nothing after a draft was published", () => {
  assert.deepEqual(decide(tag), answer(true, true));
  assert.deepEqual(decide({ ...tag, existing: { isDraft: false, files: [] } }), answer(true, true)); // made on GitHub first
  assert.deepEqual(decide({ ...tag, existing: published }), answer(false, false));
  assert.throws(() => decide({ ...tag, refName: "v9" }), /package.json says/);
});

test("a release needs a green CI on the same commit", () => {
  const green = { head_sha: "abc", event: "push", run_number: 7, status: "completed", conclusion: "success" };
  assert.equal(ciPassed([green], "abc"), true);
  assert.equal(ciPassed([{ ...green, conclusion: "failure" }, { ...green, run_number: 8 }], "abc"), true);
  assert.equal(ciPassed([{ ...green, status: "in_progress", conclusion: null }], "abc"), false);
  for (const runs of [[], [{ ...green, head_sha: "other" }], [{ ...green, event: "pull_request" }], [{ ...green, conclusion: "failure" }], [green, { ...green, run_number: 8, conclusion: "cancelled" }]])
    assert.throws(() => ciPassed(runs, "abc"), /CI has not passed/);
});

test("a published release keeps its files", () => {
  const about = { tag: "v1.2.0", sha: "abc", files: ["installers/a.deb", "installers/b.exe"] };
  const [create, ...none] = commands({ ...about, existing: null });
  assert.ok(create[0] === "create" && create.includes("--draft") && create.includes("abc") && !none.length);
  assert.deepEqual(commands({ ...about, existing: draft }), [["upload", "v1.2.0", ...about.files, "--clobber"], ["edit", "v1.2.0", "--target", "abc"]]);
  assert.deepEqual(commands({ ...about, existing: published }), [["upload", "v1.2.0", "installers/b.exe"]]);
  assert.deepEqual(commands({ ...about, existing: { isDraft: false, files: ["a.deb", "b.exe"] } }), []);
});

test("the version is the same in the lock file, the changelog and the release notes", () => {
  const read = (f: string) => readFileSync(new URL(`../${f}`, import.meta.url), "utf8"), { version } = JSON.parse(read("package.json"));
  const lock = JSON.parse(read("package-lock.json"));
  assert.deepEqual([lock.version, lock.packages[""].version], [version, version]);
  assert.match(read("CHANGELOG.md"), new RegExp(`^## ${version.replaceAll(".", "\\.")}\\b`, "m"));
  assert.ok(read(".github/release-notes.md").includes(version));
});

test("a pull request builds on Linux and Windows, on a Mac for changes in packaging, and never waits for Apple silicon", () => {
  const names = (event: string, ...files: string[]) => systems(event, files).map((s: { name: string }) => s.name).join(" ");
  assert.equal(names("push"), "linux-x64 windows-x64 macos-x64 macos-arm64");
  assert.equal(names("pull_request", "src/app.tsx", "docs/package.json", ""), "linux-x64 windows-x64");
  for (const f of ["package-lock.json", "engine/requirements.txt", "engine/engine.spec", "electron/main.ts", "scripts/engine.mjs", ".github/workflows/ci.yml"])
    assert.equal(names("pull_request", f), "linux-x64 windows-x64 macos-x64", f);
});
