import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
// @ts-expect-error: a plain script without types
import { decide } from "../scripts/may-release.mjs";

const green = { head_sha: "abc", event: "push", run_number: 7, status: "completed", conclusion: "success" };
const main = { version: "1.0.0", refType: "branch", refName: "main", release: true, tagExists: false, sha: "abc", runs: [green] };

test("a release needs a green CI on the same commit", () => {
  assert.deepEqual(decide(main), { tag: "v1.0.0", publish: true });
  assert.deepEqual(decide({ ...main, refType: "tag", refName: "v1.0.0", release: false, tagExists: true }), { tag: "v1.0.0", publish: true });
  for (const runs of [[], [{ ...green, head_sha: "other" }], [{ ...green, event: "pull_request" }], [{ ...green, conclusion: "failure" }], [{ ...green, status: "in_progress", conclusion: null }],
    [green, { ...green, run_number: 8, conclusion: "cancelled" }]]) {
    assert.throws(() => decide({ ...main, runs }), /CI has not passed/);
    assert.throws(() => decide({ ...main, refType: "tag", refName: "v1.0.0", runs }), /CI has not passed/);
  }
});

test("nothing is released by accident", () => {
  assert.deepEqual(decide({ ...main, release: false, runs: [] }), { tag: "v1.0.0", publish: false });
  assert.throws(() => decide({ ...main, tagExists: true }), /exists already/);
  assert.throws(() => decide({ ...main, refName: "topic" }), /on main/);
  assert.throws(() => decide({ ...main, refType: "tag", refName: "v9" }), /package.json says/);
  const on = readFileSync(".github/workflows/release.yml", "utf8").match(/^on:\n([\s\S]*?)^\w/m)![1];
  assert.ok(!on.includes("branches"), "a push to a branch must not start a release");
});
