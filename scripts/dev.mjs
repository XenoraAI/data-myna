// `npm run dev`: Vite with hot reload, and Electron showing it.
import { spawn } from "node:child_process";
import { createServer } from "vite";
import { devApp } from "./dev-app.mjs";
import "./electron.mjs";

const server = await createServer();
await server.listen();
const start = () => spawn(devApp(), ["."], { stdio: "inherit", env: { ...process.env, DM_DEV_URL: server.resolvedUrls.local[0].replace(/\/$/, "") } });
const onExit = async (code) => {
  if (code === 75) return start().on("exit", onExit); // the app asks for a new start (electron/keys.ts)
  await server.close();
  process.exit(code ?? 0);
};
start().on("exit", onExit);
