import { defineConfig } from "@playwright/test";

// Runs the real app (`npm run test:app`). On a Linux machine without a screen: xvfb-run -a npm run test:app
export default defineConfig({ testDir: "tests/app", workers: 1, timeout: 115_000, expect: { timeout: 15_000 }, reporter: process.env.GITHUB_ACTIONS ? [["list"], ["github"]] : "list", outputDir: "test-results" });
