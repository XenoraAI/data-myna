// Bundles the Electron main process and the preload script. A sandboxed preload must be CommonJS.
import { build } from "esbuild";

const shared = { bundle: true, platform: "node", target: "node24", external: ["electron", "node-pty"], logLevel: "warning" };
await build({ ...shared, entryPoints: ["electron/main.ts"], outfile: "dist-electron/main.mjs", format: "esm" });
await build({ ...shared, entryPoints: ["electron/preload.ts"], outfile: "dist-electron/preload.cjs", format: "cjs" });
