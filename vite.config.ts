import path from "node:path";
import tailwind from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwind()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "src") } },
  build: { target: "chrome150", chunkSizeWarningLimit: 1500, license: { fileName: "licenses.md" } },
  server: { host: "127.0.0.1", port: 5199, strictPort: true },
});
