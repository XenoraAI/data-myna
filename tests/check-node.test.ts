import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error: a plain script without types
import { problem } from "../scripts/check-node.mjs";

test("an older or an Intel Node.js on Apple silicon is refused, with what to do", () => {
  for (const v of ["v12.22.12", "v20.20.2", "v21.7.3", "v22.11.0"]) assert.match(problem(v, "22.12", false), /22\.12 or newer, but this terminal uses v.*npm run setup/);
  assert.match(problem("v24.1.0", "22.12", true), /for Apple silicon.*for Intel/);
  for (const v of ["v22.12.0", "v24.0.0", "v26.15.1"]) assert.equal(problem(v, "22.12", false), "");
});
