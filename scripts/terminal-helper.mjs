// Runs after `npm install`. node-pty's Mac helper arrives without its executable bit, and then no shell starts.
import { chmodSync, existsSync } from "node:fs";

for (const arch of ["arm64", "x64"]) {
  const helper = `node_modules/node-pty/prebuilds/darwin-${arch}/spawn-helper`;
  if (existsSync(helper)) chmodSync(helper, 0o755);
}
