// One walk through the whole app with a stand-in AI server, taking pictures on the way (test-results/shots).
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { once } from "node:events";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { _electron, expect, test, type ElectronApplication, type Page } from "@playwright/test";
// @ts-expect-error: a plain script without types
import { devApp } from "../../scripts/dev-app.mjs";

const root = path.resolve(import.meta.dirname, "../..");
const shots = path.join(root, "test-results", "shots");
const userData = mkdtempSync(path.join(tmpdir(), "datamyna-test-"));
const python = path.join(root, "engine", ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
let ai: ChildProcess, app: ElectronApplication, page: Page;
const problems: string[] = [];

async function open() {
  const built = process.env.DM_APP; // the executable of a packaged app; without it, the app in this folder
  app = await _electron.launch({ executablePath: built ?? devApp(), args: [...(process.platform === "linux" ? ["--no-sandbox"] : process.platform === "darwin" ? ["--use-mock-keychain"] /* a test never asks for your keychain */ : []), ...(built ? [] : ["."])], cwd: root, env: { ...process.env, DM_USER_DATA: userData, ...(process.platform === "win32" ? {} : { SHELL: "/bin/sh" }) /* keeps the tests out of your shell history */ } as Record<string, string> });
  page = await app.firstWindow();
  page.setDefaultTimeout(10_000);
  page.on("pageerror", (e) => problems.push(e.message));
  page.on("console", (m) => { if (m.type() === "error" && !m.text().includes("status of 400")) problems.push(m.text()); });
}
const shot = async (name: string) => { await page.waitForTimeout(450); await page.screenshot({ path: path.join(shots, `${name}.png`) }); };
const logosLoad = async (count: number) => {
  const logos = page.locator("main img");
  await expect(logos).toHaveCount(count);
  await expect.poll(() => logos.evaluateAll((all) => all.every((i) => (i as HTMLImageElement).naturalWidth > 0))).toBe(true);
};
const choose = async (menu: string, item: string, nth = 0) => {
  await page.getByRole("button", { name: menu, exact: true }).click();
  await page.getByRole("menuitem").filter({ hasText: item }).nth(nth).click();
};
/** A new query tab with this text. */
const write = async (sql: string) => {
  await page.getByRole("button", { name: "New query" }).click();
  await page.getByLabel("Query", { exact: true }).fill(sql);
};
/** SQL straight to the test server, past the app. Once `second` is set: in the database that the walk makes there. */
let second = false;
const inDatabase = (name: string, ...sql: string[]) => execFileSync(python, ["-c", `import json, os, sys, psycopg
with psycopg.connect(os.environ["PG_TEST_URL"], autocommit=True, **({"dbname": sys.argv[2]} if sys.argv[2] else {})) as c:
    for s in json.loads(sys.argv[1]): c.execute(s)`, JSON.stringify(sql), name]);
const onServer = (...sql: string[]) => inDatabase(second ? "dm_walk_second" : "", ...sql);
const saveAs = (file: string) => app.evaluate(({ dialog }, f) => { dialog.showSaveDialog = async () => ({ canceled: false, filePath: f }); }, file);
const questionsSent = async () => (await (await fetch("http://127.0.0.1:9999/seen")).json()).seen;
/** The last steps of adding a source, without going into them, to the choice of what to open. */
const finish = async (name?: string) => {
  const main = page.getByRole("main");
  if (name) await main.getByRole("textbox", { name: "Name", exact: true }).fill(name);
  await main.getByRole("button", { name: "Finish" }).click();
  await expect(main.getByRole("heading", { name: name ? `${name} is ready` : / is ready$/ })).toBeVisible();
};
const goOn = () => page.getByRole("main").getByRole("button", { name: "Continue", exact: true }).click();
const nav = (name: string) => page.getByRole("complementary").getByRole("button", { name }).first().click();

// The tests share one app and build on each other. After a failure the next one starts with a new app that has a model and the
// sample data, so that one run shows more than its first failure. Those that need more from earlier tests may then fail, too.
test.beforeAll(async ({}, info) => {
  mkdirSync(shots, { recursive: true });
  ai = spawn(python, [path.join(root, "engine/tests/fake_ai.py"), "9999"]);
  // Until it listens, macOS drops a connection to it without an answer.
  await Promise.race([once(ai.stdout!, "data"), once(ai, "exit").then(() => { throw new Error("The stand-in AI server did not start. Is port 9999 in use?"); })]);
  await open();
  if (!info.workerIndex) return;
  await page.getByRole("button", { name: "Add an API key" }).click();
  const local = page.getByRole("listitem").filter({ hasText: "Local or custom server" });
  await local.getByRole("button", { name: "Connect" }).click();
  await local.getByLabel("Server address").fill("http://127.0.0.1:9999/v1");
  await local.getByLabel(/^API key/).fill("test-key");
  await local.getByRole("button", { name: "Check and save" }).click();
  await expect(local.getByText("Ready")).toBeVisible();
  await nav("New question");
  await page.getByRole("button", { name: "Try it with sample data" }).click();
  await expect(page.getByRole("heading", { name: "What would you like to know?" })).toBeVisible();
});
test.afterEach(({}, info) => {
  const log = path.join(userData, "data", "engine.log");
  if (info.status !== info.expectedStatus && existsSync(log)) writeFileSync(info.outputPath("engine.log"), readFileSync(log));
});
test.afterAll(async () => {
  await app?.close();
  ai?.kill();
  if (second) { second = false; onServer("drop database if exists dm_walk_second with (force)"); }
  rmSync(userData, { recursive: true, force: true, maxRetries: 5 });
});

test("first start: connect a model and the sample data", async () => {
  await expect(page.getByRole("heading", { name: "Welcome to DataMyna" })).toBeVisible();
  await shot("01-welcome");
  await page.getByRole("button", { name: "Add an API key" }).click();
  const local = page.getByRole("listitem").filter({ hasText: "Local or custom server" });
  await local.getByRole("button", { name: "Connect" }).click();
  // A server that is not on this computer: asked first, and nothing goes there before.
  await local.getByLabel("Server address").fill("http://192.168.250.250:11434/v1");
  await local.getByRole("button", { name: "Check and save" }).click();
  await expect(local.getByRole("alert")).toContainText("is another computer in your private network");
  await expect(local.getByRole("button", { name: "Use this address" })).toBeVisible();
  await shot("67-network-address");
  await local.getByLabel("Server address").fill("http://127.0.0.1:9999/v1");
  await expect(local.getByRole("alert")).toHaveCount(0);
  await local.getByLabel(/^API key/).fill("wrong");
  await local.getByRole("button", { name: "Check and save" }).click();
  await expect(local.getByRole("alert")).toBeVisible();
  await local.getByLabel(/^API key/).fill("test-key");
  await local.getByRole("button", { name: "Check and save" }).click();
  await expect(local.getByText("Ready")).toBeVisible();
  await logosLoad(5);
  await shot("02-settings");
  await nav("New question");
  await page.getByRole("button", { name: "Try it with sample data" }).click();
  await expect(page.getByRole("heading", { name: "What would you like to know?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Total order amount by month" })).toBeVisible();
  await shot("68-ask-starters");
  expect(await questionsSent()).toBe(0); // the page made these itself
  await page.getByRole("button", { name: "Suggest questions with AI" }).click();
  await expect(page.getByRole("button", { name: "Revenue by month" })).toBeVisible();
  expect(await questionsSent()).toBe(1);
  await shot("03-ask");
});

test("ask, follow up, investigate and open the query", async () => {
  await page.getByRole("button", { name: "Revenue by month" }).click();
  await expect(page.locator("canvas").first()).toBeVisible();
  await expect(page.getByText("is the highest, at")).toBeVisible();
  await shot("04-answer");
  await page.getByRole("button", { name: "Show the query" }).click();
  const terminal = page.locator("article").getByRole("button", { name: "Open terminal" });
  await expect(terminal).toBeVisible();
  await terminal.scrollIntoViewIfNeeded();
  await shot("04-answer-query");
  await page.getByRole("radio", { name: "Table" }).click();
  await expect(page.getByRole("row").nth(3)).toBeVisible();
  await page.getByRole("button", { name: "Good answer" }).click();
  await page.getByRole("button", { name: "Save as a verified question" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Save", exact: true }).click(); // its rows are in the chat, so it need not run first
  await expect(page.locator("article").getByText("Saved as a verified question")).toBeVisible();
  await page.getByLabel("Your question").fill("Top 10 customers by revenue");
  await page.keyboard.press("Enter");
  await expect(page.locator("article")).toHaveCount(2);
  await expect(page.locator("article").nth(1).locator("canvas").first()).toBeVisible();
  await shot("05-follow-up");
  await page.getByRole("radio", { name: "Investigate" }).click();
  await page.getByLabel("Your question").fill("Predict revenue for the next 3 months");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Revenue should keep growing")).toBeVisible({ timeout: 60_000 });
  const box = page.getByRole("region", { name: "Forecast: revenue" });
  await expect(box.getByRole("row")).toHaveCount(4);
  await expect(box).toContainText("calculated on this computer and not by the AI");
  await shot("06-investigate");
  await box.scrollIntoViewIfNeeded();
  await shot("105-forecast");
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await shot("105-forecast-dark");
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  await page.locator("article").nth(0).getByRole("button", { name: "Open in SQL Editor" }).click();
  await expect(page.getByLabel("Query", { exact: true })).toContainText(/strftime/i);
  await page.getByRole("button", { name: "Back to chat" }).click();
  await expect(page.locator("article")).toHaveCount(3);
});

test("business terms: found, suggested, and set from an answer", async () => {
  const main = page.getByRole("main"), next = page.getByRole("status", { name: "Next step" }), tab = page.getByRole("radio", { name: /^Business terms/ }), dialog = page.getByRole("dialog");
  const looks = async (name: string) => { await shot(name); await page.evaluate(() => document.documentElement.classList.add("dark")); await shot(`${name}-dark`); await page.evaluate(() => document.documentElement.classList.remove("dark")); };
  const open = async () => { await nav("Data sources"); await page.getByRole("button", { name: "Settings for Sample shop" }).click(); };
  const text = async () => (await page.evaluate(async () => { const { url, token } = await window.desktop.engine() as { url: string; token: string }; const h = { Authorization: `Bearer ${token}` };
    const all = await (await fetch(`${url}/datasources`, { headers: h })).json(); return (await (await fetch(`${url}/datasources/${all.find((s: { name: string }) => s.name === "Sample shop").id}`, { headers: h })).json()).semanticYaml; })) as string;
  const start = await text(), put = (yaml: string) => page.evaluate(async (semanticYaml) => { const { url, token } = await window.desktop.engine() as { url: string; token: string }; const h = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
    const all = await (await fetch(`${url}/datasources`, { headers: h })).json(); return (await fetch(`${url}/datasources/${all.find((s: { name: string }) => s.name === "Sample shop").id}`, { method: "PATCH", headers: h, body: JSON.stringify({ semanticYaml }) })).status; }, yaml);

  // Without descriptions there is a way too.
  await open();
  await expect(next).toContainText("need a description");
  await shot("139-terms-before-describing");
  await next.getByRole("button", { name: "Business terms" }).click();
  await expect(main.getByRole("heading", { name: "Terms", exact: true })).toBeVisible();
  expect(await put(start.replace(/description: ''/g, "description: Described"))).toBe(200);
  const before = await text(), asked = await questionsSent();

  // The box leads there, once. The tab stays.
  await open();
  await expect(next).toContainText("Tell the AI what your terms mean, for example: Valid order = ");
  await expect(tab).toHaveText("Business terms (0)");
  await looks("140-terms-guide");
  const size = await app.evaluate(({ BrowserWindow }) => { const w = BrowserWindow.getAllWindows()[0], was = w.getSize(); w.setSize(880, 560); return was; });
  await shot("140-terms-guide-small");
  expect(await main.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await app.evaluate(({ BrowserWindow }, [w, h]) => BrowserWindow.getAllWindows()[0].setSize(w, h), size);
  await open();
  await expect(next).toContainText(/You can ask your (first|next) question now\./);

  // Suggested on a click, and nothing is used before it is accepted and saved.
  await tab.click();
  await expect(main.getByText(/Uses 1 AI request\. It sends the names, types and descriptions/)).toBeVisible();
  expect(await questionsSent()).toBe(asked);
  await main.getByRole("button", { name: "Suggest with AI" }).click();
  await main.getByRole("button", { name: "Stop" }).click();
  await expect(main.getByText("Stopped. Nothing was added.")).toBeVisible();
  await main.getByRole("button", { name: "Suggest with AI" }).click();
  const found = main.getByRole("region", { name: "Suggested terms" });
  await expect(found.getByRole("listitem")).toHaveCount(2);
  await expect(found).toContainText("1 more was left out, because the calculation does not work with your tables.");
  await expect(found.getByRole("listitem").nth(1)).toContainText("Please check. The app does not know whether 5000 fits your data.");
  expect(await questionsSent()).toBe(asked + 2);
  expect(await text()).toBe(before);
  await looks("141-suggested-terms");
  await nav("New question"); // still there afterwards
  await open();
  await tab.click();
  await found.getByRole("button", { name: "Edit Big order" }).click();
  await found.getByLabel("What it means, in plain words").fill("More than 7,000");
  await found.getByLabel(/^How it is calculated/).fill("orders.order_amount > 7000");
  await shot("142-edit-a-suggestion");
  await found.getByRole("button", { name: "Accept Big order" }).click();
  await found.getByRole("button", { name: "Remove Net revenue" }).click();
  await expect(found).toContainText("That was all.");
  await expect(tab).toHaveText("Business terms (1)");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Changes saved")).toBeVisible();
  expect(await text()).toContain("orders.order_amount > 7000");

  // Under an answer that adds something up.
  await nav("New question");
  await page.getByLabel("Your question").fill("Revenue by month, please");
  await page.keyboard.press("Enter");
  const answer = page.locator("article").last(), set = answer.getByRole("button", { name: "Set the term" });
  await expect(set).toBeVisible();
  await set.scrollIntoViewIfNeeded();
  await looks("143-set-the-term");
  await answer.getByRole("button", { name: "Good answer" }).click(); // then it is right
  await expect(set).toHaveCount(0);
  await answer.getByRole("button", { name: "Something is wrong" }).click();
  await expect(set).toHaveCount(1); // in the box, beside "Correct the query"
  await shot("144-set-the-term-wrong");
  await set.click();
  await expect(dialog.getByLabel("Term", { exact: true })).toHaveValue("Revenue");
  await expect(dialog.getByLabel("How this answer calculated it")).toHaveValue("SUM(orders.order_amount) WHERE orders.status <> 'cancelled'");
  await expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
  await page.keyboard.type("Paid orders only");
  await looks("145-term-dialog");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(dialog).toContainText("“Revenue” is saved");
  expect(await text()).toMatch(/Revenue:\n\s+description: Paid orders only\n(?!\s+sql)/);
  await shot("146-term-saved");
  await dialog.getByRole("button", { name: "Ask again with this term" }).click();
  await expect(page.locator("article").last()).toContainText("Uses your term: Revenue");
  await expect(set).toHaveCount(0);
  await answer.getByText("Uses your term").scrollIntoViewIfNeeded();
  await looks("147-uses-your-term");
  await answer.getByRole("button", { name: "Revenue", exact: true }).click();
  await expect(dialog.getByLabel("What it means, in plain words")).toHaveValue("Paid orders only");
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);

  // As before, for the tests that follow.
  expect(await put(start)).toBe(200);
});

test("an answer that was cut says so", async () => {
  await nav("New question");
  await page.getByLabel("Your question").fill("List every order");
  await page.keyboard.press("Enter");
  await expect(page.getByText(/^Only the first 5,000 rows are shown/)).toBeVisible();
  await expect(page.locator("canvas").first()).toBeVisible();
  await shot("56-cut");
  await page.getByRole("radio", { name: "Table" }).click();
  await expect(page.getByText(/^Only the first 5,000 rows are shown/)).toBeVisible();
  // Saved with the chat: still there when it is opened again.
  await page.reload();
  await page.getByRole("complementary").getByRole("button", { name: "List every order" }).first().click();
  await expect(page.getByText(/^Only the first 5,000 rows are shown/)).toBeVisible();
});

test("quality: vote, correct the query, test verified questions", async () => {
  const dialog = page.getByRole("dialog"), main = page.getByRole("main");
  await nav("Quality");
  await expect(page.getByText("Nothing needs attention")).toBeVisible();
  await expect(page.getByText(/in the last 30 days, 1 of 1 vote good\. 1 verified question, not tested yet\./)).toBeVisible();
  await shot("70-quality-empty");
  await nav("New question");
  await page.getByLabel("Your question").fill("Which categories sell best?");
  await page.keyboard.press("Enter");
  await expect(page.locator("canvas").first()).toBeVisible();
  await page.getByRole("button", { name: "Something is wrong" }).click();
  await page.getByRole("radio", { name: "Wrong number" }).click();
  await page.getByLabel("Note").fill("I want the number of orders");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "Correct the query" }).scrollIntoViewIfNeeded();
  await shot("71-vote-down");
  const sent = await questionsSent();

  await nav("Quality");
  const row = main.getByRole("listitem").filter({ hasText: "Which categories sell best?" });
  await expect(row).toContainText("Voted down: wrong number. “I want the number of orders”");
  await shot("72-needs-attention");
  await row.getByRole("button", { name: "Mark as resolved" }).click();
  await row.getByRole("button", { name: "Undo" }).click();
  await row.getByRole("button", { name: "More for Which categories sell best?" }).click();
  await page.getByRole("menuitem", { name: "Add a hint…" }).click();
  await dialog.getByRole("textbox").fill("Best sellers are counted in orders");
  await dialog.getByRole("button", { name: "Add hint" }).click();
  await expect(dialog).toHaveCount(0);
  await row.getByRole("button", { name: "Correct the query" }).click();
  const query = dialog.getByLabel("Query", { exact: true }), save = dialog.getByRole("button", { name: "Save", exact: true });
  await query.fill("delete from orders");
  await expect(save).toBeDisabled();
  await dialog.getByRole("button", { name: "Run" }).click();
  await expect(dialog.getByRole("alert")).toBeVisible();
  await query.fill("select p.category, count(*) as orders from orders o join products p on p.product_id = o.product_id group by 1 order by 2 desc");
  await dialog.getByRole("button", { name: "Run" }).click();
  await expect(dialog.getByRole("row").nth(3)).toBeVisible();
  await shot("73-correct-the-query");
  await save.click();
  await expect(page.getByText("Nothing needs attention")).toBeVisible();

  await page.getByRole("tab", { name: /Verified questions/ }).click();
  await page.getByRole("button", { name: "Test all" }).click();
  await expect(dialog).toContainText("2 AI requests, or up to 6");
  await shot("74-before-a-test");
  expect(await questionsSent()).toBe(sent); // nothing yet
  await dialog.getByRole("button", { name: "Start the tests" }).click();
  const best = main.getByRole("listitem").filter({ hasText: "Which categories sell best?" }), months = main.getByRole("listitem").filter({ hasText: "Revenue by month" });
  await expect(best).toContainText("Different result");
  await expect(months).toContainText("Passed");
  expect(await questionsSent()).toBe(sent + 2);
  await expect(page.getByText("1 of 2 verified questions passed at the last test.")).toBeVisible();
  await best.getByRole("button", { expanded: false }).first().click();
  await expect(best.getByRole("heading", { name: /Query of the AI/ })).toBeVisible();
  await shot("75-different-result");
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(880, 560));
  await shot("76-quality-small");
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(1280, 820));

  // Edited: its last test was about another question. Stopped: no result.
  await months.getByRole("button", { name: "More for Revenue by month" }).click();
  await page.getByRole("menuitem", { name: "Edit…" }).click();
  await dialog.getByLabel("Question").fill("Slow revenue by month");
  await save.click();
  await expect(months).toHaveCount(0);
  const slow = main.getByRole("listitem").filter({ hasText: "Slow revenue by month" });
  await slow.getByRole("button", { name: "Test", exact: true }).click();
  await expect(dialog).toContainText("1 AI request, or up to 3");
  await dialog.getByRole("button", { name: "Start the test" }).click();
  await expect(slow).toContainText("Testing now");
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(slow).toContainText("Not tested yet");
  await slow.getByRole("button", { name: "More for Slow revenue by month" }).click();
  await page.getByRole("menuitem", { name: "Remove" }).click();
  await dialog.getByRole("button", { name: "Remove" }).click();
  await expect(slow).toHaveCount(0);

  // The vote is part of the chat
  await page.reload();
  await page.getByRole("complementary").getByRole("button", { name: "Which categories sell best?" }).first().click();
  await expect(page.getByLabel("Note")).toHaveValue("I want the number of orders");
  await expect(page.getByRole("button", { name: "Something is wrong" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("article").getByText("Saved as a verified question")).toHaveCount(0); // it was corrected on the Quality page
  await page.getByLabel("Your question").fill("Revenue by month, voted down");
  await page.keyboard.press("Enter");
  await expect(page.locator("article")).toHaveCount(2);
  await page.locator("article").nth(1).getByRole("button", { name: "Something is wrong" }).click();
  await expect(page.locator("article").nth(1).getByText("What is wrong?").first()).toBeVisible();
  await nav("Quality");
  await main.getByRole("button", { name: "Revenue by month, voted down", exact: true }).click();
  await expect(page.locator("article").nth(1)).toBeInViewport();
  expect(problems).toEqual([]);
});

test("leaving a chart that is still being drawn", async () => {
  await nav("New question");
  // As on a slow computer. A chart of thousands of points is then drawn in parts, over many frames.
  await page.evaluate(() => {
    const p = CanvasRenderingContext2D.prototype, { fill } = p;
    Object.assign(window, { drawn: 0, fast: () => { p.fill = fill; } });
    p.fill = function (this: CanvasRenderingContext2D, ...a: unknown[]) { (window as unknown as { drawn: number }).drawn++; for (const t = performance.now(); performance.now() - t < 1;); fill.apply(this, a as [Path2D]); };
  });
  const drawn = () => page.evaluate(() => (window as unknown as { drawn: number }).drawn);
  await page.getByRole("complementary").getByRole("button", { name: "List every order" }).first().click();
  await expect.poll(drawn).toBeGreaterThan(20);
  await nav("New question");
  await expect(page.locator("canvas")).toHaveCount(0);
  const left = await drawn();
  await page.waitForTimeout(300);
  expect(await drawn()).toBe(left);
  expect(left).toBeLessThan(5000); // it was not finished
  await page.evaluate(() => (window as unknown as { fast: () => void }).fast());
  expect(problems).toEqual([]);
});

test("stop a question", async () => {
  await nav("New question");
  await page.getByLabel("Your question").fill("slow one");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Writing the query and reading your data")).toBeVisible();
  await page.waitForTimeout(300);
  await page.getByRole("button", { name: "Stop" }).dblclick(); // the second click must do nothing
  await expect(page.getByText(/^Stopped\./)).toBeVisible({ timeout: 500 });
  await shot("65-stopped");
  // The next question works at once, and the stopped one never gets an answer.
  await page.getByRole("button", { name: "Ask again" }).click();
  await page.getByRole("button", { name: "Stop" }).click();
  await page.getByLabel("Your question").fill("How many orders are there?");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("table").or(page.getByRole("img")).first()).toBeVisible();
  await expect(page.getByText(/^Stopped\./)).toHaveCount(1);
  // Also when another chat is shown meanwhile.
  await nav("New question");
  await page.getByLabel("Your question").fill("slow one more");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Stop" })).toBeVisible();
  await page.getByRole("button", { name: "slow one", exact: true }).click();
  await expect(page.getByText(/^Stopped\./)).toHaveCount(1);
  await page.getByRole("button", { name: "slow one more", exact: true }).click();
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByText(/^Stopped\./)).toBeVisible({ timeout: 500 });
});

test("SQL Editor: run, error, fix, save, chart", async () => {
  await nav("SQL Editor");
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(page.getByLabel("Results").getByRole("row").nth(3)).toBeVisible();
  await expect(page.getByRole("button", { name: "orders", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "orders", exact: true }).click();
  await shot("07-editor");
  await expect(page.getByRole("radio", { name: "Tables" })).toHaveCSS("background-color", "rgb(255, 255, 255)");
  await page.getByRole("button", { name: "Hide sidebar" }).click();
  const show = page.getByRole("button", { name: "Show sidebar" }).last();
  await shot("07-editor-wide");
  if (process.platform === "darwin") expect((await show.boundingBox())!.x).toBeGreaterThan(76); // clear of the window's own buttons
  await show.click();
  await page.getByRole("radio", { name: "Chart" }).click();
  await expect(page.getByLabel("Results").locator("canvas").first()).toBeVisible();
  await shot("08-editor-chart");
  await page.getByRole("radio", { name: "Table", exact: true }).click();

  // The terminal opens from a result, with the query on the clipboard and nothing typed.
  const copied = await app.evaluate(({ clipboard }) => clipboard.readText());
  await page.getByRole("button", { name: "Open terminal" }).click();
  await expect(page.getByText("The query is copied. Paste it in the terminal.")).toBeVisible();
  expect(await app.evaluate(({ clipboard }) => clipboard.readText())).toMatch(/strftime/i);
  await app.evaluate(({ clipboard }, text) => clipboard.writeText(text), copied); // the clipboard is the developer's own
  const panel = page.getByRole("region", { name: "Terminal" });
  const output = panel.locator(".xterm-rows").filter({ visible: true });
  await expect(output).toContainText(/\S/);
  expect(await output.textContent()).not.toMatch(/strftime/i);
  await page.keyboard.type("echo xen$((40+2))"); // the same in PowerShell
  await page.keyboard.press("Enter");
  await expect(output).toContainText("xen42");
  await page.keyboard.type(process.platform === "win32" ? "(gci env:DM_*).Count" : 'echo "left:$(env | grep -c ^DM_)"');
  await page.keyboard.press("Enter");
  await expect(output).toContainText(process.platform === "win32" ? /\.Count\s*0\D/ : "left:0");
  await shot("20-terminal");
  await panel.getByRole("button", { name: "Hide terminal" }).click();
  await expect(panel).toBeHidden();
  await app.evaluate(({ Menu }) => Menu.getApplicationMenu()!.getMenuItemById("terminal")!.click());
  await expect(output).toContainText("xen42");
  await panel.getByRole("button", { name: "New terminal" }).click();
  await expect(panel.getByRole("tab")).toHaveCount(2);
  await expect(output).toContainText(/\S/);
  await expect(output).not.toContainText("xen42");
  await page.keyboard.type("exit"); // a shell that ends closes its tab
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("tab")).toHaveCount(1);
  await expect(output).toContainText("xen42");
  if (process.platform !== "win32") { // a flood neither freezes the window nor is lost
    await page.keyboard.type("yes | head -c 3000000; echo flood$((1+1))");
    await page.keyboard.press("Enter");
    await expect(output).toContainText("flood2");
  }
  await panel.getByRole("button", { name: "End this terminal" }).click();
  await expect(panel).toHaveCount(0);

  await page.getByRole("button", { name: "New query" }).click();
  await page.getByRole("button", { name: "Ask in chat" }).click();
  await expect(page.getByRole("heading", { name: "What would you like to know?" })).toBeVisible();
  await nav("SQL Editor");
  const code = page.getByLabel("Query", { exact: true });
  await code.click();
  await page.keyboard.type("select 1 as one; select 2 as two");
  await page.keyboard.press("ControlOrMeta+Enter"); // only the statement at the cursor
  await expect(page.getByRole("columnheader", { name: "two" })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "one" })).toHaveCount(0);
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type("select * from ordrs");
  await page.keyboard.press("ControlOrMeta+Enter");
  await expect(page.getByRole("alert")).toBeVisible();
  await shot("09-editor-error");
  await page.getByRole("button", { name: "Fix with AI" }).click();
  await expect(code).toContainText(/strftime/i);
  await page.getByRole("button", { name: "Explain" }).click();
  await page.getByRole("menuitem", { name: "Explain with AI" }).click();
  await expect(page.getByText("This adds up order value")).toBeVisible();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.getByLabel("Name").fill("Monthly revenue");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tab", { name: "Monthly revenue" })).toBeVisible();
  await page.getByRole("radio", { name: "Saved" }).click();
  await expect(page.getByRole("button", { name: "Monthly revenue", exact: true })).toBeVisible();
  await page.getByRole("radio", { name: "History" }).click();
  await expect(page.getByText(", failed").first()).toBeVisible();
});

test("SQL Editor: run all, sort, filter, copy, export, plan, format, files, structure", async () => {
  const results = page.getByLabel("Results", { exact: true });
  const code = page.getByLabel("Query", { exact: true });
  const cells = results.locator("tbody td:nth-child(2)");
  await nav("SQL Editor");
  await page.getByRole("radio", { name: "Tables" }).click();
  await write("select * from (values (2, 'b;b'), (10, 'a'), (null, 'c')) t(n, s); -- one; two\nselect nmae from orders;\nselect 3 as three");
  await page.keyboard.press("ControlOrMeta+Shift+Enter");
  const statements = page.getByRole("tablist", { name: "Statements" }).getByRole("tab");
  await expect(statements).toHaveCount(3);
  await expect(results.getByRole("alert")).toBeVisible(); // the one that failed is shown first
  await expect(code.locator(".cm-failed-word")).toHaveText("nmae");
  await expect(statements.nth(2).getByLabel("Not run")).toBeVisible();
  await shot("21-run-all");
  await statements.nth(0).click();
  await expect(cells).toHaveText(["2", "10", "NULL"]);
  const heading = results.getByRole("columnheader", { name: "n", exact: true });
  await heading.getByRole("button").click();
  await heading.getByRole("button").click();
  await expect(cells).toHaveText(["10", "2", "NULL"]);
  await page.getByLabel("Filter these rows").fill("b;");
  await expect(cells).toHaveText(["2"]);
  const before = await app.evaluate(({ clipboard }) => clipboard.readText());
  await choose("Copy", "INSERT statements");
  await expect.poll(() => app.evaluate(({ clipboard }) => clipboard.readText())).toBe("INSERT INTO table_name (n, s) VALUES (2, 'b;b');");
  await page.getByLabel("Filter these rows").fill("");
  await results.getByRole("cell", { name: "10", exact: true }).click();
  await results.getByRole("cell", { name: "b;b" }).click({ modifiers: ["Shift"] });
  await choose("Copy", "Rows with headings");
  await expect.poll(async () => (await app.evaluate(({ clipboard }) => clipboard.readText())).replaceAll("\r\n", "\n") /* as Windows keeps it */).toBe("n\ts\n10\ta\n2\tb;b");
  await app.evaluate(({ clipboard }, text) => clipboard.writeText(text), before);

  const file = path.join(userData, "all.csv");
  await write("select range as n from range(30000)");
  await page.keyboard.press("ControlOrMeta+Enter");
  await expect(results.getByText(/^First 1,000 rows/)).toBeVisible();
  await saveAs(file);
  await choose("Export", "CSV", 1); // all rows of the query
  await expect(page.getByText("30,000 rows saved to all.csv")).toBeVisible();
  expect(readFileSync(file, "utf8").trim().split("\n")).toHaveLength(30001);
  await choose("Export", "JSON");
  await expect.poll(() => existsSync(path.join(userData, "all.csv.json"))).toBe(true); // the ending always fits the kind

  await choose("Explain", "Query plan");
  await expect(results.getByText("Query plan. The query was not run.")).toBeVisible();
  await shot("22-plan");
  await write("-- keep me\nselect a,b from t where x=1");
  await choose("More", "Format");
  await expect(code).toContainText("SELECT");
  await expect(code).toContainText("-- keep me");
  const sql = path.join(userData, "mine.sql");
  await saveAs(sql);
  await choose("More", "Save as a .sql file…");
  await expect.poll(() => existsSync(sql) && readFileSync(sql, "utf8")).toContain("-- keep me");
  writeFileSync(sql, "select 'from a file' as x");
  await app.evaluate(({ dialog }, f) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [f] }); }, sql);
  await choose("More", "Open a .sql file…");
  await expect(page.getByRole("tab", { name: "mine", exact: true })).toBeVisible();
  await expect(code).toHaveText("select 'from a file' as x");
  await choose("More", "Find and replace");
  await page.getByPlaceholder("Find", { exact: true }).fill("file");
  await shot("23-find");
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "orders", exact: true }).click({ button: "right" });
  await shot("24-table-menu");
  await page.getByRole("menuitem", { name: "UPDATE" }).click();
  await expect(code).toContainText("update orders");
  await page.getByRole("button", { name: "orders", exact: true }).click({ button: "right" });
  await page.getByRole("menuitem", { name: "Structure" }).click();
  await expect(page.getByRole("heading", { name: "CREATE statement" })).toBeVisible();
  await shot("25-structure");
});

test("several files: at once, one after the other, and the same one again", async () => {
  const main = page.getByRole("main"), rows = main.locator("li").filter({ hasText: "Preview" }), choose = main.getByRole("button", { name: "Choose files" });
  const file = (name: string, text: string) => { const at = path.join(userData, name); writeFileSync(at, text); return at; };
  const many = Array.from({ length: 200_000 }, (_, i) => `2026-01-${String((i % 28) + 1).padStart(2, "0")},Store ${i % 40},${i * 1.5},some words in a note ${i}`);
  const big = file("sales.csv", `day,store,amount,note\n${many.join("\n")}\n`), stores = file("stores.csv", "store,city\nStore 1,Pune\n"), targets = file("targets.csv", "store,target\nStore 1,10\n"), empty = file("empty.csv", "");
  mkdirSync(path.join(userData, "other"), { recursive: true });
  const twin = file(path.join("other", "stores.csv"), "store,city\nStore 2,Bonn\n");
  // Stands in for the window of the system, which stays open for a moment.
  const pick = (...files: string[]) => app.evaluate(({ dialog }, files) => { const g = globalThis as unknown as { asked: number }; g.asked = 0; dialog.showOpenDialog = async () => { g.asked++; await new Promise((r) => setTimeout(r, 300)); return { canceled: !files.length, filePaths: files }; }; }, files);
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: /^Files/ }).click();
  await expect(main.getByText(/^Hold (Command|Ctrl) to choose several files\.$/)).toBeVisible();
  await pick(big, stores);
  await choose.dblclick(); // one window, not two
  await expect(rows).toHaveCount(2);
  await page.waitForTimeout(500);
  expect(await app.evaluate(() => (globalThis as unknown as { asked: number }).asked)).toBe(1);
  // Again: what is there stays, also when a file has the same name.
  await pick(targets, twin);
  await choose.click();
  await expect(rows).toHaveCount(4);
  expect(new Set(await main.getByLabel("Table name", { exact: true }).evaluateAll((all) => all.map((x) => (x as HTMLInputElement).value))).size).toBe(4);
  // The same file, and one that cannot be read beside a good one that was left out before.
  await main.getByRole("button", { name: "Leave out" }).nth(2).click();
  await expect(rows).toHaveCount(3);
  await pick(big, empty, targets);
  await choose.click();
  await expect(rows).toHaveCount(4);
  await expect(main.getByRole("status").filter({ hasText: "already" })).toHaveText("sales.csv is already in the list.");
  await expect(main.getByRole("alert")).toContainText("empty.csv");
  await shot("150-several-files");
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await shot("150-several-files-dark");
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  // Nothing goes on while a file is still being read, or it would be left out.
  await main.getByRole("button", { name: "Leave out" }).first().click();
  await pick(big);
  let read = () => {};
  const held = new Promise<void>((done) => { read = done; });
  await page.route("**/files/preview", async (r) => { await held; await r.continue(); });
  await choose.click();
  await expect(main.getByText("Reading the file")).toBeVisible();
  await expect(main.getByRole("button", { name: "Continue", exact: true })).toBeDisabled();
  read();
  await expect(rows).toHaveCount(4);
  await page.unroute("**/files/preview");
  // Closed without a choice: nothing changes. Then all of them are loaded.
  await pick();
  await choose.click();
  await page.waitForTimeout(500);
  await expect(rows).toHaveCount(4);
  await goOn();
  await expect(main.getByText("4 of 4 selected", { exact: true })).toBeVisible();
  await main.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Remove it" }).click();
});

test("more files after going back, in one table or their own, and later in the settings", async () => {
  test.setTimeout(120_000);
  const main = page.getByRole("main"), listed = () => page.getByRole("button", { name: /^(Preview \d|Hide preview)/ }), choose = () => page.getByRole("button", { name: "Choose files" }).click();
  const file = (name: string, text: string) => { const at = path.join(userData, name); writeFileSync(at, text); return at; };
  const orders = (n: number, status = "paid") => file(`orders-${n}.csv`, `Order ID,Amount,Status\n${n},${n * 10},${status}\n`);
  const pick = async (...files: string[]) => { await app.evaluate(({ dialog }, files) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: files }); }, files); await choose(); };
  const both = async (name: string) => { await shot(name); await page.evaluate(() => document.documentElement.classList.add("dark")); await shot(`${name}-dark`); await page.evaluate(() => document.documentElement.classList.remove("dark")); };
  /** What is loaded, straight from the engine. */
  const rows = async (sql: string) => page.evaluate(async (sql) => { const { url, token } = await window.desktop.engine() as { url: string; token: string }; const h = { Authorization: `Bearer ${token}`, "content-type": "application/json" };
    const s = (await (await fetch(`${url}/datasources`, { headers: h })).json()).find((x: { name: string }) => x.name === "Shop files");
    return (await (await fetch(`${url}/datasources/${s.id}/run`, { method: "POST", headers: h, body: JSON.stringify({ runId: crypto.randomUUID(), sql }) })).json()).results[0].rows; }, sql);
  const table = (n = 0) => page.getByLabel("Table name", { exact: true }).nth(n);

  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: /^Files/ }).click();
  await pick(orders(1), orders(2), file("staff.csv", "id,name\n1,Asha\n"));
  await expect(listed()).toHaveCount(3);
  // Nothing is joined unasked. Then one table, with a name of their own.
  const ask = page.getByRole("group", { name: "orders-1.csv and orders-2.csv have the same columns. Put them in one table?" });
  await expect(ask.getByRole("radio", { name: "Separate tables" })).toBeChecked();
  await expect(table(1)).toHaveValue("orders_2");
  await ask.getByRole("radio", { name: "One table" }).check();
  await expect(ask.getByRole("checkbox")).toHaveCount(2);
  await ask.getByLabel("Table name").fill("staff");
  await expect(ask.getByRole("alert")).toHaveText("Two tables would have this name.");
  await expect(main.getByRole("button", { name: "Continue", exact: true })).toBeDisabled();
  await ask.getByLabel("Table name").fill("orders");
  await both("151-one-table");
  await goOn();
  await expect(main.getByText("2 of 2 selected", { exact: true })).toBeVisible();

  // Back, more files, and Continue: this is where they were lost.
  await main.getByRole("button", { name: "Back", exact: true }).click();
  await pick(orders(3), file("stores.csv", "store,city\nA,Pune\n"));
  await expect(listed()).toHaveCount(2);
  const more = page.getByRole("group", { name: "orders-3.csv has the same columns as the table orders. Add its rows to that table?" });
  await expect(more.getByRole("radio", { name: "A new table" })).toBeChecked();
  await more.getByRole("radio", { name: "Add to orders" }).check();
  await expect(page.getByText("Different columns: a new table.")).toHaveCount(1);
  await table().fill("branches");
  await both("152-after-back");
  await goOn();
  await expect(main.getByText("3 of 3 selected", { exact: true })).toBeVisible();
  // And once more, dropped this time.
  await main.getByRole("button", { name: "Back", exact: true }).click();
  await expect(listed()).toHaveCount(0);
  const input = await page.evaluateHandle(() => { const i = document.createElement("input"); i.type = "file"; i.id = "dropped"; document.body.append(i); return i; });
  await input.asElement()!.setInputFiles(file("cities.csv", "city,people\nPune,5\n"));
  await page.evaluate(() => { const data = new DataTransfer(), i = document.getElementById("dropped") as HTMLInputElement; data.items.add(i.files![0]); i.remove();
    [...document.querySelectorAll("p")].find((p) => p.textContent === "Drop CSV, Excel or JSON files here")!.parentElement!.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: data })); });
  await expect(listed()).toHaveCount(1);
  await goOn();
  await expect(main.getByText("4 of 4 selected", { exact: true })).toBeVisible();
  await finish("Shop files");
  expect(await rows("select order_id from orders order by 1")).toEqual([[1], [2], [3]]);

  // In the settings: a value that does not fit is said, and nothing is loaded.
  const settings = async () => { await nav("Data sources"); await page.getByRole("button", { name: "Settings for Shop files" }).click(); await page.getByRole("button", { name: /^Files and Read-only/ }).click(); };
  const load = (n: string) => page.getByRole("button", { name: `Load ${n}` }).click();
  await settings();
  await pick(file("orders-4.csv", "Order ID,Amount,Status\n4,free,paid\n"));
  await page.getByRole("radio", { name: "Add to orders" }).check();
  await load("1 file");
  await expect(page.getByRole("alert")).toContainText('"free" in amount, row 1 of orders-4.csv, is not a whole number');
  await page.getByRole("button", { name: "Leave out" }).click();
  // Several: one of them a second time, which is not ticked by itself.
  await pick(orders(5), orders(6), orders(1));
  const again = page.getByRole("group", { name: /^orders-5\.csv, orders-6\.csv and orders-1\.csv have the same columns as the table orders\. Add their rows/ });
  await again.getByRole("radio", { name: "Add to orders" }).check();
  await expect(again.getByRole("checkbox", { name: "orders-1.csv" })).not.toBeChecked();
  await expect(again.getByRole("status")).toHaveText("orders-1.csv was already added to orders. With it, its rows would be there twice.");
  await both("153-in-the-settings");
  // Leaving would lose them, so that asks.
  await nav("Quality");
  await expect(page.getByRole("dialog")).toContainText("Leave without saving?");
  await page.getByRole("button", { name: "Stay here" }).click();
  await page.getByRole("button", { name: "Leave out" }).nth(2).click();
  await load("2 files");
  await expect(page.getByText("Files added")).toBeVisible();
  await expect(listed()).toHaveCount(0);

  // After quitting and starting, twice.
  await app.close();
  await open();
  await settings();
  await expect(page.getByText("orders-6.csv")).toBeVisible();
  await pick(orders(7), file("orders-8.csv", "Order ID,Amount\n8,80\n"));
  await page.getByRole("radio", { name: "Add to orders" }).check();
  await page.getByRole("button", { name: /^Preview 2/ }).click();
  await expect(page.getByText("Compared with orders: without status.")).toBeVisible();
  await table().fill("orders");
  await expect(page.getByRole("alert")).toHaveText("There is already a table called orders.");
  await expect(page.getByRole("button", { name: "Load 2 files" })).toBeDisabled();
  await table().fill("short_orders");
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(880, 700));
  await page.getByRole("radio", { name: "Add to orders" }).scrollIntoViewIfNeeded();
  await both("154-narrow");
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(1280, 820));
  await load("2 files");
  await expect(listed()).toHaveCount(0);
  await pick(orders(9));
  await page.getByRole("radio", { name: "Add to orders" }).check();
  await load("1 file");
  await expect(listed()).toHaveCount(0);
  expect(await rows("select order_id, amount from orders order by 1")).toEqual([1, 2, 3, 5, 6, 7, 9].map((n) => [n, n * 10]));
  expect(await rows("select order_id from short_orders")).toEqual([[8]]);
  await shot("155-files-of-a-table");
  // The same file again, in place of its table: only when that is ticked.
  await pick(file("cities.csv", "city,people\nBonn,6\n"));
  await page.getByRole("checkbox", { name: /^Replace the table cities/ }).check();
  await load("1 file");
  await expect(listed()).toHaveCount(0);
  expect(await rows("select city from cities")).toEqual([["Bonn"]]);
});

test("add a CSV file and change a data source", async () => {
  const csv = path.join(userData, "Shop Visits.csv");
  writeFileSync(csv, "Day,Visitors,City\n2026-01-01,120,Pune\n2026-01-02,95,Mumbai\n2026-01-03,143,Pune\n");
  await app.evaluate(({ dialog }, file) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [file] }); }, csv);
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await logosLoad(5);
  await shot("10-add-source");
  await page.getByRole("button", { name: /^Files/ }).click();
  await page.getByRole("button", { name: "Choose files" }).click();
  await page.getByRole("button", { name: "Preview 3 columns" }).click();
  await shot("11-add-files");
  await goOn();
  await expect(page.getByRole("heading", { name: "Select tables to ask questions about" })).toBeVisible();
  await finish();
  await nav("Data sources");
  await shot("12-sources");
  await page.getByRole("button", { name: /^Settings for .*Shop Visits/ }).click();
  await expect(page.getByRole("button", { name: /^shop_visits/ })).toBeVisible();
  await shot("13-context");
  await page.getByRole("tab", { name: "Answers" }).click();
  const rules = page.getByLabel("Instructions"), insert = page.getByRole("button", { name: "Insert examples" });
  const allShown = () => rules.evaluate((e: HTMLTextAreaElement) => e.scrollHeight <= e.clientHeight);
  await expect(rules).toHaveAttribute("placeholder", /^For example:\nRevenue means paid orders only/);
  await shot("76-instructions");
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await shot("76-instructions-dark");
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  await insert.press("Enter");
  await expect(rules).toBeFocused();
  await expect(rules).toHaveValue(/^Revenue means paid orders only[^]*branches table\.$/); // to edit, saved only with Save
  await expect(insert).toHaveCount(0);
  const wide = await app.evaluate(({ BrowserWindow }) => { const w = BrowserWindow.getAllWindows()[0], was = w.getSize(); w.setSize(880, 560); return was; });
  expect(await allShown()).toBe(true);
  await rules.fill("");
  await expect(insert).toBeVisible();
  await shot("76-instructions-small");
  await app.evaluate(({ BrowserWindow }, [w, h]) => BrowserWindow.getAllWindows()[0].setSize(w, h), wide);
  await rules.fill("The week starts on Monday.");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved", { exact: true }).last()).toBeVisible();
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: "PostgreSQL" }).click();
  await page.getByLabel("Port", { exact: true }).fill("1");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("alert")).toHaveText("Enter the user name.");
  await page.getByLabel("User name").fill("ann");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Nothing is listening on localhost port 1. Check that PostgreSQL is running.");
  await shot("14-connect-failed");
  await nav("Data sources"); // what was typed is not lost without a question
  await page.getByRole("dialog", { name: "Leave without saving?" }).getByRole("button", { name: "Leave without saving" }).click();
  await expect(page.getByRole("heading", { name: "Data sources" })).toBeVisible();
});

test("a data source asks what to open", async () => {
  const main = page.getByRole("main"), row = main.getByRole("listitem").filter({ hasText: "Shop Visits" });
  const settings = page.getByRole("heading", { name: "Shop Visits", exact: true });
  await nav("Data sources");
  // The row itself: the same three, and nothing opens before one is chosen.
  await row.getByRole("button", { name: /^Shop Visits/ }).click();
  await expect(page.getByRole("menuitem")).toHaveText(["New question", "SQL Editor", "Settings"]);
  await shot("80-source-menu");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Data sources" })).toBeVisible();
  // With the keyboard alone.
  await expect(row.getByRole("button", { name: /^Shop Visits/ })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menuitem", { name: "New question" })).toBeFocused();
  await page.keyboard.press("End");
  await expect(page.getByRole("menuitem", { name: "Settings" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(settings).toBeVisible();
  await expect(main.getByRole("button", { name: "New question" })).toBeVisible();
  await shot("81-source-settings");
  // Another source was chosen before: the button of this one decides.
  await nav("New question");
  await main.locator("button[aria-haspopup=menu]").first().click();
  await page.getByRole("menuitemcheckbox").or(page.getByRole("menuitem")).filter({ hasText: "Sample shop" }).first().click();
  await nav("Data sources");
  await page.getByRole("button", { name: "New question about Shop Visits" }).click();
  await expect(page.getByPlaceholder("Ask about Shop Visits")).toBeFocused();
  await nav("Data sources");
  const before = await page.evaluate(() => JSON.parse(localStorage.getItem("editor-tabs")!).list.length);
  await page.getByRole("button", { name: "SQL Editor for Shop Visits" }).click();
  await expect(page.getByLabel("Query", { exact: true })).toBeVisible();
  const open = await page.evaluate(() => { const t = JSON.parse(localStorage.getItem("editor-tabs")!); return { n: t.list.length, sql: t.list.at(-1).sql, last: t.list.at(-1).id === t.active }; });
  expect(open).toEqual({ n: before + 1, sql: "", last: true });
  await expect(page.getByRole("button", { name: "shop_visits", exact: true })).toBeVisible();
  // The name above a chat.
  await page.getByRole("complementary").getByRole("button", { name: "Revenue by month", exact: true }).click();
  await main.getByRole("button", { name: "Sample shop", exact: true }).click();
  await expect(page.getByRole("menuitem")).toHaveText(["New question", "SQL Editor", "Settings"]);
  await shot("82-chat-source-menu");
  await page.keyboard.press("Escape");
  // What a source can be like, in the smallest window, light and dark.
  const list = page.waitForResponse((r) => r.url().endsWith("/datasources") && r.request().method() === "GET");
  await page.reload();
  const all = await (await list).json();
  const like = (i: number, change: object) => ({ ...all[0], id: `x${i}`, ...change });
  await page.route((u) => u.pathname.endsWith("/datasources"), (route) => route.fulfill({ json: [...all,
    like(1, { name: "Orders of all shops in the northern region since the year 2019, copied every night", connector: "mongodb", location: "reporting.internal.example.com:27017/orders_of_all_shops_and_every_warehouse" }),
    like(2, { name: "Payroll", connector: "postgres", location: "db.example.com:5432/payroll", locked: true }),
    like(3, { name: "Old stock", status: "Needs attention", tablesSelected: 0, rowsApprox: 0, statusMessage: "Select tables for questions: the ones that were selected are gone." }),
    like(4, { name: "Web shop", connector: "mysql", location: "shop.example.com:3306/shop", status: "Error", statusMessage: "Nothing is listening on shop.example.com port 3306. Check that MySQL is running" })] }));
  const size = await app.evaluate(({ BrowserWindow }) => { const w = BrowserWindow.getAllWindows()[0], was = w.getSize(); w.setSize(880, 560); return was; });
  await page.reload();
  await nav("Data sources");
  await expect(page.getByRole("button", { name: "New question about Payroll" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "SQL Editor for Payroll" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Settings for Payroll" })).toBeEnabled();
  await expect(main.getByText("Enter it again in Settings, under Connection.")).toBeVisible();
  await expect(page.getByRole("button", { name: "New question about Old stock" })).toBeDisabled(); // no tables to ask about
  await expect(page.getByRole("button", { name: "SQL Editor for Old stock" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "New question about Web shop" })).toBeEnabled(); // the server may be back
  await expect(main.getByText("port 3306. Check that MySQL is running. Open Settings to fix it.")).toBeVisible();
  expect(await main.evaluate((el) => [...el.querySelectorAll("*")].filter((x) => x.scrollWidth > x.clientWidth + 1 && getComputedStyle(x).overflowX !== "hidden" && x.clientWidth > 0 && getComputedStyle(x).display !== "inline").length)).toBe(0);
  await shot("83-sources-small");
  await main.getByRole("button", { name: /^Payroll/ }).click();
  await expect(page.getByRole("menuitem", { name: "New question" })).toHaveText("New questionNeeds its password");
  await page.keyboard.press("Escape");
  await app.evaluate(({ BrowserWindow }, [w, h]) => BrowserWindow.getAllWindows()[0].setSize(w, h), size);
  await shot("84-sources");
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await shot("85-dark-sources");
  await main.getByRole("button", { name: /^Web shop/ }).click();
  await shot("86-dark-source-menu");
  await page.keyboard.press("Escape");
  await page.unrouteAll();
  // Without an AI model the SQL Editor opens as always, and a new question says what is missing.
  await page.route((u) => u.pathname.endsWith("/settings"), async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), defaultModel: null } }); });
  await page.reload();
  await nav("Data sources");
  await page.getByRole("button", { name: "New question about Shop Visits" }).click();
  await expect(page.getByText("Questions need an AI model.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Add an API key" })).toBeVisible();
  await nav("Data sources");
  await page.getByRole("button", { name: "SQL Editor for Shop Visits" }).click();
  await expect(page.getByLabel("Query", { exact: true })).toBeVisible();
  // A source that is added now ends at the same choice, not in its settings.
  const csv = path.join(userData, "till.csv");
  writeFileSync(csv, "day,sum\n2026-01-01,12\n");
  await app.evaluate(({ dialog }, file) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [file] }); }, csv);
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: /^Files/ }).click();
  await page.getByRole("button", { name: "Choose files" }).click();
  await goOn();
  await finish();
  await expect(main.getByRole("button")).toHaveText(["Data sources", "New question", "SQL Editor", "Settings"]);
  await nav("Data sources");
  await expect(page.getByRole("button", { name: "SQL Editor for till" })).toBeVisible();
  await page.unrouteAll();
  await page.reload();
  await nav("Data sources");
  await page.getByRole("button", { name: "Settings for till" }).click();
  await choose("More", "Delete");
  await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
  await expect(page.getByRole("button", { name: "Settings for Shop Visits" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Settings for till" })).toHaveCount(0);
});

test("hidden fields can be looked at, for every kind of data source", async () => {
  const main = page.getByRole("main"), secret = "mongodb+srv://ann:Win@ter@cluster0.abcde.mongodb.net/a_database_with_a_long_name?retryWrites=true&w=majority";
  for (const [kind, logo] of [["PostgreSQL", "a"], ["MySQL", "b"], ["MariaDB", "c"], ["SQL Server", "d"], ["MongoDB", "e"]]) {
    await nav("Data sources");
    await page.getByRole("button", { name: "Add data source" }).click();
    await page.getByRole("button", { name: kind, exact: true }).click();
    const password = page.getByLabel("Password", { exact: true });
    await password.fill(`Winter ${logo}`);
    await expect(password).toHaveAttribute("type", "password");
    await page.getByRole("button", { name: "Show password" }).click();
    await expect(password).toHaveAttribute("type", "text");
    await expect(password).toHaveValue(`Winter ${logo}`);
    await page.getByRole("radio", { name: "Connection string" }).click();
    await expect(page.getByLabel("Connection string", { exact: true }).last()).toHaveAttribute("type", "password");
    await expect(page.getByRole("button", { name: "Show connection string" })).toBeVisible();
    await page.getByRole("radio", { name: "Fields" }).click();
    await expect(password).toHaveAttribute("type", "password"); // hidden again
    // Another kind and back: what was typed is still there. Leaving altogether asks first.
    await main.getByRole("button", { name: "Back", exact: true }).click();
    await page.getByRole("button", { name: kind, exact: true }).click();
    await expect(password).toHaveValue(`Winter ${logo}`);
    if (kind === "MongoDB") break;
    await nav("Data sources");
    await page.getByRole("dialog").getByRole("button", { name: "Leave without saving" }).click();
  }
  await page.getByRole("radio", { name: "Connection string" }).click();
  const field = page.getByLabel("Connection string", { exact: true }).last();
  await field.fill(secret);
  await shot("87-string-hidden");
  await field.evaluate((el: HTMLInputElement) => el.setSelectionRange(5, 9));
  await page.getByRole("button", { name: "Show connection string" }).click();
  await expect(field).toBeFocused();
  expect(await field.evaluate((el: HTMLInputElement) => [el.selectionStart, el.selectionEnd, el.spellcheck, el.autocomplete, el.scrollWidth > el.clientWidth])).toEqual([5, 9, false, "off", true]);
  // The keyboard alone: Tab, then Space. The form is not sent.
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Hide connection string" })).toBeFocused();
  await page.keyboard.press("Space");
  await expect(field).toHaveAttribute("type", "password");
  await expect(main.getByRole("status")).toHaveCount(0);
  await page.keyboard.press("Space");
  await expect(field).toHaveValue(secret);
  // The engine itself says it, before it goes anywhere.
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(main.getByRole("status")).toContainText("The user name or password in the connection string has a special character.");
  await expect(main.getByRole("status")).toContainText("@ is %40");
  await expect(main.getByText("where you type the password as it is")).toBeInViewport();
  await shot("88-string-shown");
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await shot("89-dark-string-shown");
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  await nav("Settings");
  await page.getByRole("dialog").getByRole("button", { name: "Leave without saving" }).click();
  await main.getByRole("listitem").filter({ hasText: "Anthropic" }).getByRole("button", { name: "Add key" }).click();
  await main.getByLabel("API key", { exact: true }).fill("not-a-key");
  await main.getByRole("button", { name: "Show API key" }).click();
  await expect(main.getByLabel("API key", { exact: true })).toHaveAttribute("type", "text");
  await shot("90-key-shown");
  // A saved password is not sent to the page: it says that there is one.
  await page.route((u) => /\/datasources\/[^/]+$/.test(u.pathname), async (route) => { const r = await route.fetch(), s = await r.json(); await route.fulfill({ response: r, json: { ...s, connector: "mongodb", connection: { mode: "uri", hasPassword: true, uriDisplay: "cluster0.abcde.mongodb.net/shop" } } }); });
  await nav("Data sources");
  await page.getByRole("button", { name: "Settings for Shop Visits" }).click();
  await expect(page.getByRole("tab", { name: "Connection" })).toHaveAttribute("aria-selected", "true");
  await expect(field).toHaveValue("");
  await expect(field).toHaveAttribute("placeholder", "Saved. Paste a new one to replace it.");
  await shot("91-saved-string");
  await page.unrouteAll();
  await nav("New question");
});

test("it is clear that questions use only the selected tables", async () => {
  const main = page.getByRole("main"), all = main.getByRole("checkbox", { name: /^All (table|collection)s$/ });
  const settings = async () => { await nav("Data sources"); await page.getByRole("button", { name: /^Settings for .*Sample/ }).click(); };
  await settings();
  await expect(main.getByText("Selected: the AI uses only these")).toBeVisible();
  const count = main.getByText(/^\d+ of \d+ selected$/), save = main.getByRole("button", { name: "Save changes" });
  const total = Number((await count.textContent())!.split(" ")[2]);
  await expect(count).toHaveText(`${total} of ${total} selected`);
  await all.click();
  await expect(main.getByText("Questions need at least one table.", { exact: true })).toBeVisible();
  await expect(save).toBeDisabled();
  await all.click();
  await main.getByRole("checkbox", { name: /products/ }).click();
  await expect(main.getByText("Not saved yet. Questions use your changes after you save.")).toBeVisible();
  await expect(main.getByText("Not selected: only the SQL Editor uses these")).toBeVisible();
  await shot("94-select-tables");
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await shot("95-dark-select-tables");
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  await save.click();
  await expect(page.getByText("Changes saved")).toBeVisible();
  await expect(main.getByText(/^Not saved yet/)).toHaveCount(0);
  // The AI has no answer: it cannot know of the table that is left out, so the app says it.
  await nav("Data sources");
  await page.getByRole("button", { name: "New question about Sample shop" }).click();
  await page.getByRole("textbox").last().fill("help me with the products");
  await page.keyboard.press("Enter");
  await expect(main.getByText(new RegExp(`^The AI uses ${total - 1} of ${total} tables in .*select it in Settings, under Tables and context\\.$`))).toBeVisible();
  await shot("96-table-not-selected");
  await main.getByRole("button", { name: "Settings", exact: true }).click();
  await all.click();
  await save.click();
  await expect(count).toHaveText(`${total} of ${total} selected`);
  // The same words when a database is added, and MongoDB has collections. No server is asked.
  const seen = { id: "shop.visits", schema: "shop", name: "visits", kind: "collection", rowCount: 3, comment: "", columns: [] };
  await page.route((u) => /\/(test|datasources|schema|context)$|\/datasources\/[^/]+$/.test(u.pathname), async (route) => {
    const at = new URL(route.request().url()).pathname, reply = (json: object) => route.fulfill({ json });
    if (at.endsWith("/schema")) return reply({ dialect: "mongodb", defaultSchema: "shop", schemas: [], tables: [seen] });
    if (at.endsWith("/context")) return reply({ text: "", context: { tables: {} }, kept: {} });
    if (at.endsWith("/test")) return reply({ ok: true, steps: [] });
    if (at.endsWith("/datasources") && route.request().method() === "GET") return route.continue();
    const list = await (await route.fetch({ url: route.request().url().replace(/\/datasources.*/, "/datasources"), method: "GET" })).json();
    return reply({ ...list[0], connector: "mongodb", connection: { mode: "uri", hasPassword: true, uriDisplay: "db.example.com/shop" }, tables: [], changedTables: [], settings: {}, semanticYaml: "" });
  });
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: "MongoDB" }).click();
  await page.getByRole("radio", { name: "Connection string" }).click();
  await page.getByLabel("Connection string", { exact: true }).last().fill("mongodb://db.example.com/shop");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(main.getByRole("heading", { name: "Select collections to ask questions about" })).toBeVisible();
  await expect(main.getByRole("list", { name: "Steps" }).getByRole("listitem")).toHaveText(["1. Connection", "2. Collections and context", "3. Answers"]);
  await expect(main.getByText("The AI uses only the selected collections to answer your questions. The SQL Editor can still use every collection.")).toBeVisible();
  await expect(main.getByText("1 of 1 selected", { exact: true }).first()).toBeVisible();
  await all.click();
  for (const button of ["Continue", "Finish"]) {
    await main.getByRole("button", { name: button }).click();
    await expect(main.getByRole("alert")).toHaveText("Questions need at least one collection.");
  }
  await shot("97-select-collections");
  await page.unrouteAll();
  await nav("New question");
});

test("adding a data source has the steps of its settings", async () => {
  const main = page.getByRole("main"), steps = main.getByRole("list", { name: "Steps" }), here = steps.locator("[aria-current=step]");
  const dark = async (name: string) => { await page.evaluate(() => document.documentElement.classList.add("dark")); await shot(name); await page.evaluate(() => document.documentElement.classList.remove("dark")); };
  const csv = path.join(userData, "bookings.csv");
  writeFileSync(csv, "day,guests\n2026-01-01,12\n");
  await app.evaluate(({ dialog }, file) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [file] }); }, csv);
  const add = async (kind: string | RegExp) => { await nav("Data sources"); await page.getByRole("button", { name: "Add data source" }).click(); await page.getByRole("button", { name: kind }).click(); };
  // The same parts, in the same order, for every kind of database.
  await page.route((u) => /\/datasources\/[^/]+$/.test(u.pathname), async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), ...like } }); });
  let like: object = {};
  const parts = () => main.evaluate((el) => [...el.querySelectorAll("form label, form button, section h2")].map((x) => (x.getAttribute("aria-label") ?? x.textContent ?? "").replace(" (optional)", "").trim()).filter((x) => x && !["Connect", "Save connection", "Schema"].includes(x)));
  for (const [kind, connector] of [["PostgreSQL", "postgres"], ["MySQL", "mysql"], ["MariaDB", "mariadb"], ["SQL Server", "sqlserver"], ["MongoDB", "mongodb"]]) {
    await add(new RegExp(`^${kind}$`));
    await expect(steps.getByRole("listitem")).toHaveText(["1. Connection", connector === "mongodb" ? "2. Collections and context" : "2. Tables and context", "3. Answers"]);
    await expect(here).toHaveText("1. Connection");
    const adding = await parts();
    if (connector === "postgres") { await shot("98-steps-connection"); await dark("98-steps-connection-dark"); }
    like = { connector, connection: { mode: "fields", host: "db.example.com", port: "1", database: "shop", username: "ann", hasPassword: true } };
    await nav("Data sources");
    await page.getByRole("button", { name: "Settings for Shop Visits" }).click();
    await expect(main.getByRole("button", { name: "Save connection" })).toBeVisible();
    expect(await parts()).toEqual(adding);
    expect(adding).toContain("SQL Editor");
  }
  await page.unrouteAll();
  // A connection that fails: nothing is saved, and what was typed stays.
  await add("PostgreSQL");
  await main.getByLabel("Port", { exact: true }).fill("1");
  await main.getByLabel("User name").fill("ann");
  await main.getByLabel("Password", { exact: true }).fill("Winter");
  await main.getByRole("button", { name: "Test", exact: true }).click();
  await expect(main.getByRole("status")).toContainText("Nothing is listening on localhost port 1.");
  await main.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(main.getByRole("status")).toContainText("Nothing is listening on localhost port 1.");
  await expect(main.getByLabel("Password", { exact: true })).toHaveValue("Winter");
  await expect(here).toHaveText("1. Connection");
  await main.getByRole("button", { name: "Back", exact: true }).click();
  // Files: the files, then the same places as in the settings.
  await page.getByRole("button", { name: /^Files/ }).click();
  await expect(steps.getByRole("listitem")).toHaveText(["1. Files", "2. Tables and context", "3. Answers"]);
  await page.getByRole("button", { name: "Choose files" }).click();
  await goOn();
  await expect(here).toHaveText("2. Tables and context");
  await page.getByRole("button", { name: /^bookings/ }).click();
  await page.getByLabel("What guests means").fill("People, not rooms");
  await page.getByLabel("What day means").fill("The day of the stay");
  await page.getByLabel("What is in this table?").fill("One row per day");
  // Then to the business terms, and past them for those who do not want any.
  const next = main.getByRole("status", { name: "Next step" });
  await expect(next).toContainText("for example: Active employee = no leaving date.");
  await next.getByRole("button", { name: "Skip" }).press("Enter");
  await expect(next).not.toContainText("terms");
  await shot("99-steps-tables");
  await dark("99-steps-tables-dark");
  const size = await app.evaluate(({ BrowserWindow }) => { const w = BrowserWindow.getAllWindows()[0], was = w.getSize(); w.setSize(880, 560); return was; });
  expect(await main.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await shot("99-steps-tables-small");
  await app.evaluate(({ BrowserWindow }, [w, h]) => BrowserWindow.getAllWindows()[0].setSize(w, h), size);
  // With the keyboard: on, and back to what was typed.
  await main.getByRole("button", { name: "Continue", exact: true }).press("Enter");
  await expect(here).toHaveText("3. Answers");
  await main.getByLabel("Instructions").fill("A guest is one person.");
  await main.getByLabel("Rows per answer").selectOption("100");
  await shot("100-steps-answers");
  await dark("100-steps-answers-dark");
  await main.getByRole("button", { name: "Back", exact: true }).press("Enter");
  await expect(main.getByLabel("What guests means")).toHaveValue("People, not rooms");
  await main.getByRole("button", { name: "Back", exact: true }).press("Enter");
  await expect(here).toHaveText("1. Files");
  await expect(main.getByText("bookings.csv", { exact: true })).toBeVisible();
  await goOn(); await goOn();
  await expect(main.getByLabel("Instructions")).toHaveValue("A guest is one person.");
  // Cancel asks. Closed, the question changes nothing.
  await main.getByRole("button", { name: "Cancel" }).click();
  await shot("101-steps-cancel");
  await page.keyboard.press("Escape");
  await expect(main.getByLabel("Instructions")).toHaveValue("A guest is one person.");
  await finish("Hotel");
  await shot("102-steps-ready");
  await dark("102-steps-ready-dark");
  await expect(main.getByRole("button")).toHaveText(["Data sources", "New question", "SQL Editor", "Settings"]);
  await main.getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: /^bookings/ }).click();
  await expect(main.getByLabel("What guests means")).toHaveValue("People, not rooms");
  await main.getByRole("tab", { name: "Answers" }).click();
  await expect(main.getByLabel("Instructions")).toHaveValue("A guest is one person.");
  await expect(main.getByLabel("Rows per answer")).toHaveValue("100");
  // Another one: closed in the middle it stays in the list, and Cancel can remove it.
  for (const end of ["close", "remove"]) {
    await add(/^Files/);
    await page.getByRole("button", { name: "Choose files" }).click();
    await goOn();
    await expect(main.getByRole("textbox", { name: "Name", exact: true })).toHaveValue(end === "close" ? "bookings" : "bookings 2");
    if (end === "close") { // from here on without an AI model
      await page.route((u) => u.pathname.endsWith("/settings"), async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), defaultModel: null } }); });
      await page.reload();
      continue;
    }
    await expect(main.getByRole("status", { name: "Next step" })).toContainText("set up an AI model that does. You can also go on without it");
    await expect(main.getByRole("button", { name: "Finish" })).toBeEnabled();
    await shot("104-steps-no-ai");
    await main.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Remove it" }).click();
  }
  await expect(page.getByRole("button", { name: "Settings for bookings", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Settings for bookings 2" })).toHaveCount(0);
  for (const name of ["bookings", "Hotel"]) {
    await page.getByRole("button", { name: `Settings for ${name}`, exact: true }).click();
    await choose("More", "Delete");
    await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
    await expect(page.getByRole("button", { name: `Settings for ${name}`, exact: true })).toHaveCount(0);
  }
  await page.unrouteAll();
  await page.reload();
});

test("the settings of a database start with its connection", async () => {
  const main = page.getByRole("main"), tabs = main.getByRole("tab"), chosen = main.getByRole("tab", { selected: true });
  let like: object = {};
  const open = async (change: object) => {
    like = change;
    await nav("Data sources");
    await page.getByRole("button", { name: "Settings for Shop Visits" }).click();
  };
  await open({}); // files have no connection
  await expect(tabs).toHaveText(["Tables and context", "Answers"]);
  await expect(chosen).toHaveText("Tables and context");
  await page.route((u) => /\/datasources\/[^/]+$/.test(u.pathname), async (route) => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...(await r.json()), ...like } }); });
  const connection = { mode: "fields", host: "db.example.com", port: "5432", database: "shop", username: "ann", defaultSchema: "public", hasPassword: true };
  const size = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].getSize());
  for (const connector of ["postgres", "mysql", "mariadb", "sqlserver", "mongodb"]) {
    await open({ connector, connection });
    await expect(tabs).toHaveText(["Connection", connector === "mongodb" ? "Collections and context" : "Tables and context", "Answers"]);
    await expect(chosen).toHaveText("Connection");
    if (connector === "postgres") await shot("92-connection-first");
    for (const [w, h] of [[880, 560], size]) {
      await app.evaluate(({ BrowserWindow }, [w, h]) => BrowserWindow.getAllWindows()[0].setSize(w, h), [w, h]);
      const [button, more] = [await main.getByRole("button", { name: "Choose from the server" }).boundingBox(), await main.getByRole("button", { name: "Security options" }).boundingBox()];
      expect(more!.y - button!.y - button!.height).toBeGreaterThanOrEqual(12);
      expect(more!.x).toBe(button!.x);
    }
  }
  // Of a saved connection string the page does not know the password, so Fields does not say that there is one.
  await expect(main.getByText("Leave blank to keep the saved one.")).toBeVisible();
  await open({ connector: "mongodb", connection: { mode: "uri", hasPassword: true, uriDisplay: "db.example.com/shop" } });
  await expect(main.getByText("Saved: db.example.com/shop. Leave blank to keep it.")).toBeVisible();
  await main.getByRole("radio", { name: "Fields" }).click();
  await expect(main.getByLabel("Password", { exact: true })).toHaveAttribute("placeholder", "");
  await expect(main.getByText("Leave blank to keep the saved one.")).toHaveCount(0);
  await open({ connector: "mongodb", connection });
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await shot("93-dark-connection-first");
  await page.evaluate(() => document.documentElement.classList.remove("dark"));
  // What needs a change opens at the place for it.
  await open({ connector: "postgres", connection, tables: [] });
  await expect(chosen).toHaveText("Tables and context");
  await open({ connector: "postgres", connection, status: "Needs attention" });
  await expect(chosen).toHaveText("Tables and context");
  await open({ connector: "postgres", connection, status: "Needs attention", locked: true });
  await expect(chosen).toHaveText("Connection");
  await page.unrouteAll();
  await nav("New question");
});

test("loaded files are a SQL database: edit, make tables, load again, undo", async () => {
  const csv = path.join(userData, "stock.csv"), other = path.join(userData, "shops.csv");
  const text = "item,pieces\nLamp,4\nLamp,4\nMug,9\n";
  writeFileSync(csv, text);
  writeFileSync(other, "shop,city\nNorth,Pune\n");
  await app.evaluate(({ dialog }, files) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: files }); }, [csv, other]);
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: /^Files/ }).click();
  await page.route("**/files/preview", async (route) => { if (route.request().postData()?.includes("shops.csv")) await page.waitForTimeout(1500); await route.continue(); });
  await page.getByRole("button", { name: "Choose files" }).click();
  await expect(page.getByText("shops.csv")).toBeVisible();
  await page.unroute("**/files/preview");
  await goOn();
  await finish("Warehouse");
  await page.getByRole("main").getByRole("button", { name: "New question" }).click();
  await expect(page.getByRole("heading", { name: "What would you like to know?" })).toBeVisible();
  await shot("32-files-ask-or-edit");
  await nav("SQL Editor"); // it shows the new files, not the source of the last tab
  await expect(page.getByRole("button", { name: "stock", exact: true })).toBeVisible();
  await nav("New question");
  await page.getByRole("button", { name: "Open in SQL Editor" }).click();
  const results = page.getByLabel("Results", { exact: true }), dialog = page.getByRole("dialog");
  const table = (name: string) => page.getByRole("button", { name, exact: true });
  await expect(table("stock")).toBeVisible();
  await expect(table("shops")).toBeVisible();

  await write("create table few as select * from stock where pieces < 5; create view mugs as select * from stock where item = 'Mug'");
  await page.keyboard.press("ControlOrMeta+Shift+Enter");
  await expect(dialog).toContainText("Changes are saved in DataMyna. Your files stay as they are.");
  await shot("33-files-confirm");
  await dialog.getByRole("button", { name: "Run 2 changes" }).click();
  await expect(table("few")).toBeVisible();
  await page.getByRole("button", { name: "Views" }).click();
  await expect(table("mugs")).toBeVisible();

  await table("stock").dblclick();
  await expect(results.getByRole("cell", { name: "Mug" })).toBeVisible();
  await page.getByRole("button", { name: "Edit rows" }).click();
  await expect(results.getByRole("columnheader", { name: "_row" })).toHaveCount(0);
  await expect(results.locator("tbody tr").first().locator("td")).toHaveCount(3); // the number and two columns, not the key of the row
  await results.locator("tbody tr").nth(1).locator("td").nth(2).dblclick(); // one of two equal rows
  await page.getByLabel("Edit pieces").fill("40");
  await page.keyboard.press("Enter");
  await shot("34-files-edit-rows");
  await page.getByRole("button", { name: "Review 1 change" }).click();
  await expect(dialog).not.toContainText("Your files stay"); // said once
  await dialog.getByRole("button", { name: "Run the change" }).click();
  await expect(page.getByText("1 change saved")).toBeVisible();
  await expect(results.getByRole("cell", { name: "40", exact: true })).toHaveCount(1);
  await expect(results.getByRole("cell", { name: "4", exact: true })).toHaveCount(1);
  await page.getByRole("button", { name: "Done" }).click();
  expect(readFileSync(csv, "utf8")).toBe(text);

  const stocked = async (n: number) => {
    await nav("SQL Editor");
    await write("select count(*) as n from stock where pieces = 40");
    await page.keyboard.press("ControlOrMeta+Enter");
    await expect(results.locator("tbody td:nth-child(2)")).toHaveText([String(n)]);
    await nav("Data sources");
    await page.getByRole("button", { name: /^Settings for .*Warehouse/ }).click();
  };
  await stocked(1);
  await expect(page.getByText("Changed in the SQL Editor")).toHaveCount(1);
  const again = async (answer: string) => {
    await choose("More", "Load the files again");
    await expect(dialog).toContainText("You changed stock in the SQL Editor.");
    await shot("35-files-replace");
    await dialog.getByRole("button", { name: answer }).click();
    await expect(dialog).toHaveCount(0);
  };
  await again("Keep my changes");
  await stocked(1);
  await again("Load and lose them");
  await expect(page.getByText("Files loaded again")).toBeVisible();
  await expect(page.getByText("Changed in the SQL Editor")).toHaveCount(0);
  await shot("36-files-tab");
  await stocked(0);
  await page.getByRole("button", { name: "Undo the last load" }).click();
  await expect(page.getByText("The last load was undone")).toBeVisible();
  await stocked(1);

  const mine = page.getByRole("checkbox", { name: /^few/ }); // a table of their own, for questions
  await expect(mine).not.toBeChecked();
  await mine.click();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Changes saved")).toBeVisible();
  await expect(mine).toBeChecked();

  await page.getByRole("button", { name: /^Files and Read-only/ }).click();
  await page.getByRole("checkbox", { name: /^Read-only/ }).click();
  await expect(page.getByText("Read-only is on")).toBeVisible();
  await nav("SQL Editor");
  await write("delete from stock");
  await page.keyboard.press("ControlOrMeta+Enter");
  await expect(results.getByRole("alert")).toContainText("Read-only is on for the database Warehouse");
});

test("tables and what they mean, in one place", async () => {
  await nav("Data sources");
  await page.getByRole("button", { name: "Settings for Sample shop" }).click();
  const panel = page.getByRole("tabpanel"), next = page.getByRole("status", { name: "Next step" }), row = (name: string) => panel.getByRole("button", { name: new RegExp(`^${name}`) });
  const both = async (name: string) => {
    await shot(name);
    await page.evaluate(() => document.documentElement.classList.add("dark"));
    await shot(`${name}-dark`);
    await page.evaluate(() => document.documentElement.classList.remove("dark"));
  };
  const text = async () => (await page.evaluate(async () => { const { url, token } = await window.desktop.engine() as { url: string; token: string }; const h = { Authorization: `Bearer ${token}` };
    const all = await (await fetch(`${url}/datasources`, { headers: h })).json(); return (await (await fetch(`${url}/datasources/${all.find((s: { name: string }) => s.name === "Sample shop").id}`, { headers: h })).json()).semanticYaml; })) as string;
  const before = await text();
  await expect(page.getByText("3 of 3 selected", { exact: true })).toBeVisible();
  await both("65-tables-and-context");

  // Written in the form, and only there it changes.
  await row("customers").click();
  await expect(row("customers")).toHaveAttribute("aria-expanded", "true");
  await page.getByLabel("What is in this table?").fill("One row per customer.");
  await page.getByLabel("What city means").fill("Where they live");
  await both("66-one-table");
  await page.getByRole("button", { name: "More about city" }).click();
  await page.getByLabel("What Mumbai means").fill("Head office");
  await shot("67-more");
  await expect(page.getByText("Not saved yet. Questions use your changes after you save.")).toBeVisible();

  // Leaving asks.
  await nav("Quality");
  await expect(page.getByRole("dialog")).toContainText("Leave without saving?");
  await page.getByRole("button", { name: "Stay here" }).click();
  await expect(page.getByLabel("What city means")).toHaveValue("Where they live");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Changes saved")).toBeVisible();
  const after = await text(), changed = after.split("\n").filter((l) => !before.split("\n").includes(l));
  expect(changed).toHaveLength(3); // the line of a column with many values is folded
  expect(changed.join()).toContain("Head office");

  // Unselecting keeps the text, and the focus goes with the table.
  await page.keyboard.press("Tab");
  await page.getByRole("checkbox", { name: "customers" }).focus();
  await page.keyboard.press("Space");
  await expect(page.getByText("Descriptions kept")).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "customers" })).toBeFocused();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("2 of 3 selected", { exact: true })).toBeVisible();
  await expect.poll(text).not.toContain("Head office");
  await both("68-descriptions-kept");
  await page.getByRole("checkbox", { name: "customers" }).check();
  await expect(page.getByLabel("What city means")).toHaveValue("Where they live");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect.poll(text).toContain("Head office");

  // One table for the AI.
  await row("products").click();
  await page.getByRole("button", { name: "Describe this table with AI" }).click();
  await expect(next).toContainText("The AI");

  // What belongs to no table.
  await page.getByRole("radio", { name: /^Business terms/ }).click();
  await page.getByRole("button", { name: "Add a term" }).click();
  await page.getByLabel("Term", { exact: true }).last().fill("net sales");
  await expect(page.getByRole("alert")).toContainText("Say what net sales means.");
  await expect(page.getByRole("button", { name: "Save changes" })).toBeDisabled();
  await page.getByRole("button", { name: /^More: how it is calculated/ }).last().click();
  await page.getByLabel("How it is calculated, in SQL").last().fill("sum(order_amount - discount_amount)");
  await page.getByRole("button", { name: "Add a rule" }).click();
  await page.keyboard.type("Weeks start on Monday");
  const rules = page.getByRole("textbox", { name: /^Rule \d+$/ }), mine = await rules.count(); // others may have added some before
  await both("69-business-terms");

  // The same as text, with what was not saved, and back.
  await page.getByRole("radio", { name: "Edit as text" }).click();
  const code = page.getByLabel("Business context");
  await expect(code).toBeVisible();
  await both("70-as-text");
  await code.click();
  await page.keyboard.press("ControlOrMeta+End");
  await page.keyboard.type("\n@broken"); // never YAML, also after a list
  await page.getByRole("radio", { name: "Tables" }).click();
  await expect(page.getByRole("alert")).toContainText("YAML does not parse");
  await expect(code).toBeVisible();
  await code.click();
  await page.keyboard.press("ControlOrMeta+End");
  await page.keyboard.press("Home");
  await page.keyboard.type("# mine ");
  await page.getByRole("radio", { name: "Tables" }).click();
  await expect(page.getByText("3 of 3 selected", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect.poll(text).toContain("# mine");
  expect(await text()).toContain("Weeks start on Monday");

  // A hint that came meanwhile is not overwritten.
  await page.getByRole("radio", { name: /^Business terms/ }).click();
  await page.getByRole("textbox", { name: `Rule ${mine}` }).fill("Weeks start on Sunday");
  await page.evaluate(async () => { const { url, token } = await window.desktop.engine() as { url: string; token: string }; const h = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
    const all = await (await fetch(`${url}/datasources`, { headers: h })).json(); await fetch(`${url}/datasources/${all.find((s: { name: string }) => s.name === "Sample shop").id}/hints`, { method: "POST", headers: h, body: JSON.stringify({ text: "From elsewhere" }) }); });
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByRole("alert")).toContainText("changed somewhere else");
  await page.getByRole("button", { name: "Load the newer one" }).click();
  await expect(page.getByRole("textbox", { name: `Rule ${mine + 1}` })).toHaveValue("From elsewhere");

  // The smallest window.
  const size = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].getSize());
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(880, 560));
  await page.getByRole("radio", { name: "Tables" }).click();
  await row("orders").click();
  await shot("71-small");
  expect(await page.evaluate(() => [...document.querySelectorAll("main *")].filter((e) => e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX === "auto").length)).toBe(0);
  await app.evaluate(({ BrowserWindow }, [w, h]) => BrowserWindow.getAllWindows()[0].setSize(w, h), size);
  // As it was, for the next steps.
  await page.evaluate(async (yaml) => { const { url, token } = await window.desktop.engine() as { url: string; token: string }; const h = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
    const all = await (await fetch(`${url}/datasources`, { headers: h })).json(); await fetch(`${url}/datasources/${all.find((s: { name: string }) => s.name === "Sample shop").id}`, { method: "PATCH", headers: h, body: JSON.stringify({ semanticYaml: yaml }) }); }, before);
  await nav("New question");
});

test("describe with AI: stopped, tried again, and seen after a look at another screen", async () => {
  const csv = path.join(userData, "slow_moves.csv");
  writeFileSync(csv, "day,moves\n2026-01-01,12\n2026-01-02,9\n");
  await app.evaluate(({ dialog }, file) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [file] }); }, csv);
  let asked = 0;
  page.on("request", (r) => { if (r.url().endsWith("/describe") && r.method() === "POST") asked++; });
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: /^Files/ }).click();
  await page.getByRole("button", { name: "Choose files" }).click();
  await goOn();
  await finish(); // without the AI for now
  await nav("Data sources");
  await page.getByRole("button", { name: /^Settings for .*slow moves/ }).click();
  const context = page.getByRole("tab", { name: "Tables and context" }), next = page.getByRole("status", { name: "Next step" });
  await expect(next).toContainText("The selected table needs a description.");
  await expect(next).toContainText("This uses 1 AI request.");
  await page.getByRole("button", { name: "Describe with AI" }).click();
  await expect(next).toContainText("AI is describing slow_moves");
  await shot("61-describing");
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("Stopped. Nothing was changed.")).toBeVisible();
  await page.getByRole("button", { name: "Describe with AI" }).click();
  // Another screen, and back: it goes on, once, and the result is there.
  await nav("New question");
  await nav("Data sources");
  await page.getByRole("button", { name: /^Settings for .*slow moves/ }).click();
  await expect(context).toHaveAttribute("aria-selected", "true");
  await expect(next).toContainText("The AI described slow_moves.");
  await page.getByRole("button", { name: /^slow_moves/ }).click();
  await expect(page.getByLabel("What moves means")).toHaveValue("How many were moved.");
  expect(asked).toBe(2);
  await shot("62-described");
  // The focus ring is for the Tab key, also when another key follows a mouse click.
  const ring = () => context.evaluate((el) => [getComputedStyle(el).outlineStyle, getComputedStyle(el, "::before").outlineStyle].join());
  await context.click();
  await page.keyboard.press("Shift");
  expect(await ring()).toBe("none,none");
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab");
  expect(await ring()).toBe("none,solid");
  await shot("63-focus-ring");
  await context.click();
});

test("a menu that closes late does not take the keyboard from the question", async () => {
  await nav("New question");
  // As in a window that is covered or on a busy computer: what should happen at once happens a second later.
  await page.evaluate(() => { const now = window.setTimeout; Object.assign(window, { now, setTimeout: (f: () => void, ms = 0, ...a: []) => now(f, ms || 1000, ...a) }); });
  await page.getByRole("main").locator("button[aria-haspopup=menu]").first().click();
  await page.getByRole("menuitem").first().click();
  const question = page.getByLabel("Your question");
  await question.fill("Revenue");
  await page.waitForTimeout(1500);
  await page.evaluate(() => { const w = window as unknown as { now: typeof setTimeout }; window.setTimeout = w.now; });
  await expect(question).toBeFocused();
  await question.fill("");
});

test("one question about two data sources", async () => {
  const csv = path.join(userData, "category_targets.csv");
  writeFileSync(csv, "category,target\nsports ,12000000\nOutdoor,5000000\nKITCHEN,7000000\nHome,2500000\nGarden,500000\n");
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: /^Files/ }).click();
  await app.evaluate(({ dialog }, file) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [file] }); }, csv);
  await page.getByRole("button", { name: "Choose files" }).click();
  await goOn();
  await finish("Targets 2026");
  await nav("Data sources");
  await page.getByRole("button", { name: /^Settings for .*Targets 2026/ }).click();
  await page.getByRole("tab", { name: "Answers" }).click();
  await page.getByLabel("Currency").selectOption("INR"); // as the sample shop
  await page.getByRole("button", { name: "Save" }).click();
  await nav("New question");
  await choose("Targets 2026", "Sample shop");
  await choose("Sample shop", "Targets 2026", -1); // under "Together with"
  await expect(page.getByRole("button", { name: "Sample shop + Targets 2026" })).toBeVisible();
  await expect(page.getByRole("radio", { name: "Investigate" })).toHaveCount(0);
  await page.getByLabel("Your question").fill("How does revenue compare with the target of each category?");
  await shot("50-two-sources");
  const asked: { sendTo?: object }[] = [];
  await page.route("**/ask", async (route) => {
    asked.push(route.request().postDataJSON());
    if (asked.length > 1) return route.continue();
    await route.fulfill({ contentType: "application/x-ndjson", headers: { "access-control-allow-origin": "*" }, body: JSON.stringify({ type: "result", result: {
      question: "", status: "model_needed", attempts: [], localOnly: [{ id: "targets", name: "Targets 2026", model: "the local model llama", gone: false }], localModel: "custom/llama",
      cloud: { provider: "anthropic", name: "Anthropic", model: "anthropic/claude-opus-5-6" } } }) + "\n" });
  });
  await page.keyboard.press("Enter");
  // The walk has no cloud provider. The engine's part has its own tests; here its question to the person is played.
  await expect(page.getByText("Send Targets 2026 to Anthropic?")).toBeVisible();
  await shot("57-local-or-cloud");
  await page.evaluate(() => { document.documentElement.classList.toggle("dark"); });
  await shot("58-dark-local-or-cloud");
  await page.evaluate(() => { document.documentElement.classList.toggle("dark"); });
  await page.getByRole("button", { name: /^Use the local model/ }).click();
  await expect(page.getByText("Do these columns hold the same thing?")).toBeVisible();
  expect(asked.at(-1)!.sendTo).toMatchObject({ provider: "custom", sources: ["targets"] });
  await expect(page.getByText("llama, for this chat")).toBeVisible();
  await shot("51-confirm-match");
  await page.getByRole("button", { name: "Yes, use this" }).click();
  await expect(page.locator("canvas").first()).toBeVisible();
  await page.getByRole("button", { name: /How this was answered/ }).click();
  await expect(page.getByText("4 of 5 values from Targets 2026 matched")).toBeVisible();
  const flip = () => page.evaluate(() => { document.documentElement.classList.toggle("dark"); });
  await shot("52-two-sources-answer");
  await page.getByText("Put together on this computer").scrollIntoViewIfNeeded();
  await shot("53-how-answered");
  await flip();
  await shot("54-dark-how-answered");
  await flip();
  // Confirmed once: a follow-up does not ask again. The match can be seen, and forgotten.
  await page.getByLabel("Your question").fill("And without Garden?");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: /How this was answered/ })).toHaveCount(2);
  await page.getByRole("button", { name: /How this was answered/ }).last().click();
  await page.getByRole("button", { name: "Show the query" }).nth(1).click();
  await page.getByRole("button", { name: "Open in SQL Editor" }).click();
  await expect(page.getByLabel("Query", { exact: true })).toContainText("category_targets");
  await choose("Targets 2026", "Sample shop"); // the next steps start from there
  await nav("Data sources");
  await page.getByRole("button", { name: /^Settings for .*Targets 2026/ }).click();
  await page.getByRole("radio", { name: /^Business terms/ }).click();
  await expect(page.getByRole("heading", { name: "Matches with other sources" })).toBeVisible();
  await page.getByRole("button", { name: /Forget the match/ }).scrollIntoViewIfNeeded();
  await shot("55-matches");
  await page.getByRole("button", { name: /Forget the match/ }).click();
  await expect(page.getByRole("heading", { name: "Matches with other sources" })).toHaveCount(0);
  await nav("New question"); // starts with one source again
  await expect(page.getByRole("button", { name: "Sample shop", exact: true })).toBeVisible();
});

test("tables and context of a large database with several schemas", async () => {
  test.skip(!process.env.PG_TEST_URL, "set PG_TEST_URL to run it");
  const name = "dm_walk_large";
  onServer(`drop database if exists ${name} with (force)`, `create database ${name}`);
  try {
    inDatabase(name, "create schema finance_reporting_and_planning", "create table a_wide (id int primary key, " + Array.from({ length: 130 }, (_, i) => `c${i} text`).join(", ") + ")",
      "comment on table a_wide is 'From the database'", ...Array.from({ length: 560 }, (_, i) => `create table ${i % 2 ? "finance_reporting_and_planning." : ""}a_table_with_quite_a_long_name_number_${i} (id int primary key, a_wide_id int references a_wide, x text)`));
    const url = new URL(process.env.PG_TEST_URL!); url.pathname = `/${name}`;
    await nav("Data sources");
    await page.getByRole("button", { name: "Add data source" }).click();
    await page.getByRole("button", { name: "PostgreSQL" }).click();
    await page.getByRole("radio", { name: "Connection string" }).click();
    await page.getByLabel("Connection string", { exact: true }).last().fill(url.toString());
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    // Two large schemas and nothing selected: both are closed, so that they are seen first.
    const tree = page.getByRole("tree", { name: "Tables" }), node = (name: string) => tree.getByRole("treeitem", { name, exact: true }).getByRole("button").first(), finance = node("finance_reporting_and_planning");
    await expect(tree.getByRole("treeitem")).toHaveCount(2);
    await finance.click();
    await page.getByRole("checkbox", { name: /number_13$/ }).check();
    await finish("Large");
    await nav("Data sources");
    await page.getByRole("button", { name: "Settings for Large" }).click();
    await page.getByRole("tab", { name: "Tables and context" }).click();
    await expect(page.getByText("1 of 561 selected", { exact: true })).toBeVisible();
    await shot("72-large");
    await expect(finance).toHaveAttribute("aria-expanded", "true"); // it has the selected table
    await node("public").click();
    // The list stays where it is, so that the next one can be ticked.
    const box = (n: number) => page.getByRole("checkbox", { name: new RegExp(`number_${n}$`) });
    await box(40).scrollIntoViewIfNeeded();
    const place = await box(42).boundingBox();
    const began = Date.now();
    await box(40).click();
    await expect(page.getByText("2 of 561 selected", { exact: true })).toBeVisible();
    console.log("ticked in ms", Date.now() - began);
    expect(Math.abs((await box(42).boundingBox())!.y - place!.y)).toBeLessThan(3);
    await box(42).click();
    await expect(page.getByText("3 of 561 selected", { exact: true })).toBeVisible();
    // A wide table: its text from the database is there, and the first columns only.
    await page.getByLabel("Find a table").fill("a_wide");
    await page.getByRole("checkbox", { name: "a_wide", exact: true }).click();
    await expect(page.getByLabel("What is in this table?")).toHaveValue("From the database");
    await expect(page.getByLabel(/^What c\d+ means$/)).toHaveCount(19);
    await page.getByRole("button", { name: "Show all 131 columns" }).click();
    await expect(page.getByLabel(/^What c\d+ means$/)).toHaveCount(130);
    const typed = Date.now();
    await page.getByLabel("What c129 means").pressSequentially("The last one of them");
    console.log("20 letters in ms", Date.now() - typed);
    await page.getByLabel("Find a table").fill("");
    await expect(node("public")).toHaveAttribute("aria-expanded", "true"); // as before the search
    await shot("73-large-open");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("Changes saved")).toBeVisible();
    // The foreign keys of the tables that were there before now lead to it.
    await page.getByRole("radio", { name: "Edit as text" }).click();
    await page.getByLabel("Find a table").waitFor({ state: "detached" });
    await expect(page.getByLabel("Business context")).toContainText("joins: a_wide.id");
    await page.getByRole("radio", { name: "Tables" }).click();
    // All of them: it asks, and more than the most is refused in words.
    await page.getByRole("checkbox", { name: "All tables" }).click();
    await expect(page.getByRole("dialog")).toContainText("Select 561 tables?");
    await page.getByRole("dialog").getByRole("button", { name: "Select 561 tables" }).click();
    await expect(page.getByText("Select at most 500 tables.")).toBeVisible();
    await expect(page.getByRole("status", { name: "Next step" })).toContainText("This uses 15 AI requests.");
    await page.getByRole("button", { name: "Discard" }).click();
    // More than one request goes out one after the other.
    await page.getByLabel("Find a table").fill("number_1");
    await page.getByRole("checkbox", { name: "All tables" }).click();
    await page.getByRole("dialog").getByRole("button", { name: /^Select/ }).click();
    let asked = 0;
    page.on("request", (r) => { if (r.url().endsWith("/describe") && r.method() === "POST") asked++; });
    const saving = Date.now();
    await page.getByRole("button", { name: "Save and describe with AI" }).click();
    await expect(page.getByRole("status", { name: "Next step" })).toContainText(/The AI described .* more/, { timeout: 40_000 });
    console.log("saved and described in ms", Date.now() - saving, "requests", asked);
    expect(asked).toBe(3);
    await shot("74-large-described");
    await page.getByRole("main").getByRole("button", { name: "More", exact: true }).first().click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
    await expect(page.getByRole("button", { name: /Large/ })).toHaveCount(0);
  } finally { onServer(`drop database if exists ${name} with (force)`); }
});

test("tables are a tree of their schemas", async () => {
  // No server is asked: 5,000 tables in 200 schemas, and later one schema.
  const name = (i: number) => `team_${String(i).padStart(3, "0")}`;
  const table = (schema: string, t: string, comment = "") => ({ id: `${schema}.${t}`, schema, name: t, kind: "table", rowCount: 1200, comment, columns: [{ name: "id", nativeType: "int", dataType: "integer", isPrimaryKey: true, foreignKey: null, comment: "" }] });
  const many = Array.from({ length: 200 }, (_, i) => Array.from({ length: 25 }, (_, k) => table(name(i), k ? `table_${String(k).padStart(2, "0")}` : "orders", k ? "" : "One row per order"))).flat();
  const long = "a_schema_with_a_name_that_is_much_longer_than_anybody_would_like_to_read_or_to_type_again";
  many.push(table(long, "and_a_table_with_a_name_that_is_much_longer_than_anybody_would_like_to_read_or_to_type"));
  let tables = many, selected: object = { "team_050.orders": {}, "team_050.table_07": {}, "team_120.table_03": { description: "Third" } };
  await page.route((u) => /\/(schema|context)$|\/datasources\/[^/]+$/.test(u.pathname), async (route) => {
    const at = new URL(route.request().url()).pathname;
    if (at.endsWith("/schema")) return route.fulfill({ json: { dialect: "postgres", defaultSchema: "public", schemas: [], tables } });
    if (at.endsWith("/context")) return route.fulfill({ json: { text: "", context: { tables: selected }, kept: {} } });
    const r = await route.fetch();
    return route.fulfill({ response: r, json: { ...(await r.json()), connector: "postgres", connection: { mode: "fields", host: "db.example.com", port: "5432", database: "shop", username: "ann", hasPassword: true } } });
  });
  const main = page.getByRole("main"), tree = main.getByRole("tree", { name: "Tables" }), node = (n: string) => tree.getByRole("treeitem", { name: n, exact: true }), knob = (n: string) => node(n).getByRole("button").first(), roots = tree.locator("> li");
  const dark = async (n: string) => { await shot(n); await page.evaluate(() => document.documentElement.classList.add("dark")); await shot(`${n}-dark`); await page.evaluate(() => document.documentElement.classList.remove("dark")); };
  const open = async () => { await nav("Data sources"); await page.getByRole("button", { name: "Settings for Sample shop" }).click(); await page.getByRole("tab", { name: "Tables and context" }).click(); await expect(tree).toBeVisible(); };
  let from = Date.now();
  await open();
  console.log("5,000 tables shown in ms", Date.now() - from);
  // Every schema once. Those with selected tables come first and are open, their selected tables first.
  await expect(roots).toHaveCount(201);
  await expect(tree.getByRole("treeitem", { expanded: true })).toHaveCount(2);
  expect(await roots.evaluateAll((all) => all.slice(0, 4).map((x) => x.ariaLabel))).toEqual(["team_050", "team_120", long, "team_000"]);
  expect(await node("team_050").getByRole("treeitem").evaluateAll((all) => all.slice(0, 3).map((x) => x.ariaLabel))).toEqual(["orders, team_050", "table_07, team_050", "table_01, team_050"]);
  await expect(knob("team_050")).toContainText("2 of 25 selected");
  await expect(node("team_050").getByRole("group")).not.toContainText("team_050"); // not said again in every row
  await dark("110-schemas");
  // Its checkbox: some, all, none.
  const box = main.getByRole("checkbox", { name: "All of team_050" });
  expect(await box.evaluate((x: HTMLInputElement) => x.indeterminate)).toBe(true);
  await box.click();
  await expect(knob("team_050")).toContainText("25 of 25 selected");
  await box.click();
  await expect(knob("team_050")).toContainText("0 of 25 selected");
  await expect(roots.first()).toHaveAttribute("aria-label", "team_050"); // it stays where it is
  await main.getByRole("button", { name: "Discard" }).click();
  await expect(knob("team_050")).toContainText("2 of 25 selected");
  // The name stays in view in a long schema.
  await main.getByRole("checkbox", { name: "team_050.table_24" }).scrollIntoViewIfNeeded();
  await expect(knob("team_050")).toBeInViewport();
  // Only the selected ones, of every schema.
  await main.getByRole("radio", { name: "Selected", exact: true }).click();
  await expect(roots).toHaveCount(2);
  await expect(tree.getByRole("treeitem", { level: 2 })).toHaveCount(3);
  await dark("111-schemas-selected");
  await main.getByRole("radio", { name: "All", exact: true }).click();
  // Search: names of tables and of schemas. The checkbox takes only what matches.
  const find = main.getByLabel("Find a table");
  await find.fill("TABLE_03");
  await expect(knob("team_001")).toContainText("1 of 25 match");
  await expect(knob("team_199")).toHaveAttribute("aria-expanded", "true");
  await expect(main.getByText("200 of 5,001 tables match. The checkbox of a schema selects only its matches.")).toBeVisible();
  await main.getByRole("checkbox", { name: "The matches in team_001" }).click();
  await dark("112-schemas-search");
  await knob("team_002").click();
  await expect(knob("team_002")).toHaveAttribute("aria-expanded", "false");
  await find.fill("team_19");
  await expect(roots).toHaveCount(10);
  await find.fill("no such name");
  await expect(main.getByText("No table matches.")).toBeVisible();
  from = Date.now();
  await find.fill("a");
  await expect(roots).toHaveCount(201);
  console.log("a search that matches all in ms", Date.now() - from);
  expect(await tree.getByRole("treeitem", { level: 2 }).count()).toBeLessThan(400); // not all are drawn
  await find.fill("");
  await expect(tree.getByRole("treeitem", { expanded: true })).toHaveCount(2); // as before
  await expect(knob("team_001")).toContainText("1 of 25 selected");
  await main.getByRole("button", { name: "Discard" }).click();
  // A great number asks first, and too many are said.
  await main.getByRole("checkbox", { name: "All tables" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Select 5001 tables" }).click();
  await expect(main.getByText("5,001 of 5,001 selected, at most 500")).toBeVisible();
  await expect(main.getByRole("button", { name: "Save changes" })).toBeDisabled();
  await main.getByRole("button", { name: "Discard" }).click();
  // Close all, open all.
  await main.getByRole("button", { name: "Open all" }).click();
  from = Date.now();
  await expect(tree.getByRole("treeitem", { level: 2 })).toHaveCount(5001);
  console.log("all open in ms", Date.now() - from);
  await main.getByRole("button", { name: "Close all" }).click();
  await expect(tree.getByRole("treeitem")).toHaveCount(201);
  // With the keyboard: one step down, open, in, tick, back to the schema, close.
  await find.focus();
  await page.keyboard.press("Tab");
  await main.getByRole("checkbox", { name: "All of team_050" }).focus();
  await page.keyboard.press("ArrowDown");
  await expect(main.getByRole("checkbox", { name: "All of team_120" })).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(knob("team_120")).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("ArrowRight");
  await expect(main.getByRole("checkbox", { name: "team_120.table_03" })).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Space");
  const orders = main.getByRole("checkbox", { name: "team_120.orders" });
  await expect(orders).toBeChecked();
  await expect(orders).toBeFocused();
  await shot("113-schemas-keyboard");
  const about = main.getByLabel("What is in this table?");
  await about.focus();
  await page.keyboard.press("Home");
  await expect(about).toBeFocused(); // a field keeps its keys
  await orders.focus();
  await page.keyboard.press("Enter");
  await expect(about).toHaveCount(0);
  await page.keyboard.press("ArrowLeft");
  await expect(main.getByRole("checkbox", { name: "All of team_120" })).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(knob("team_120")).toHaveAttribute("aria-expanded", "false");
  await page.keyboard.press("End");
  await expect(main.getByRole("checkbox", { name: "All of team_199" })).toBeInViewport();
  await page.keyboard.press("Home");
  await main.getByRole("button", { name: "Discard" }).click();
  // The smallest window, with long names.
  const size = await app.evaluate(({ BrowserWindow }) => { const w = BrowserWindow.getAllWindows()[0], was = w.getSize(); w.setSize(880, 560); return was; });
  await knob(long).click();
  await knob(long).scrollIntoViewIfNeeded();
  await dark("114-schemas-small");
  expect(await main.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await app.evaluate(({ BrowserWindow }, [w, h]) => BrowserWindow.getAllWindows()[0].setSize(w, h), size);
  // Another look at the page as text and back: what was open is still open.
  await main.getByRole("radio", { name: /^Business terms/ }).click();
  await main.getByRole("radio", { name: "Tables" }).click();
  await expect(knob(long)).toHaveAttribute("aria-expanded", "true");
  // One schema is a root like any other, and open.
  tables = [table("public", "orders", "One row per order"), table("public", "visits")];
  selected = { orders: { description: "Orders" } };
  await open();
  await expect(roots).toHaveCount(1);
  await expect(knob("public")).toContainText("1 of 2 selected");
  await expect(node("public").getByRole("treeitem")).toHaveCount(2);
  await expect(main.getByRole("button", { name: /^(Open|Close) all$/ })).toHaveCount(0);
  await dark("115-one-schema");
  await page.unrouteAll();
  await nav("New question");
});

test("collections and context: fields inside fields", async () => {
  test.skip(!process.env.MONGO_WALK_URL, "set MONGO_WALK_URL, a database with the collection orders and its field customer.name, to run it");
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: "MongoDB" }).click();
  await page.getByRole("radio", { name: "Connection string" }).click();
  await page.getByLabel("Connection string", { exact: true }).last().fill(process.env.MONGO_WALK_URL!);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("checkbox", { name: "orders", exact: true })).toBeChecked(); // few: all are selected
  await finish("Documents");
  await nav("Data sources");
  await page.getByRole("button", { name: "Settings for Documents" }).click();
  await page.getByRole("tab", { name: "Collections and context" }).click();
  await page.getByRole("button", { name: /^orders/ }).click();
  await expect(page.getByText(/^5 fields/)).toBeVisible();
  const inner = page.getByLabel("What customer.name means");
  await inner.fill("Who ordered");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Changes saved")).toBeVisible();
  await expect(inner).toHaveValue("Who ordered");
  await inner.scrollIntoViewIfNeeded();
  await shot("75-collections");
  await page.getByRole("radio", { name: "Edit as text" }).click();
  await expect(page.getByLabel("Business context")).toContainText("Who ordered");
  await page.getByRole("main").getByRole("button", { name: "More", exact: true }).first().click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
  await expect(page.getByRole("button", { name: /Documents/ })).toHaveCount(0);
});

test("MongoDB: a prediction, and Investigate leads to Quick", async () => {
  test.skip(!process.env.MONGO_WALK_URL, "set MONGO_WALK_URL, a throwaway database, to run it");
  const reviews = (body: string) => execFileSync(python, ["-c", `import datetime, os, pymongo\nc = pymongo.MongoClient(os.environ["MONGO_WALK_URL"]).get_default_database().reviews\nc.drop()\n${body}`]);
  // 18 months up to today, the date as text, and two documents without one that can be read.
  reviews(`t = datetime.date.today()
c.insert_many([{"team": "A", "held": {"on": f"{(t.year * 12 + t.month - 1 - i) // 12}-{(t.month - 1 - i) % 12 + 1:02}-0{d % 9 + 1}"}} for i in range(18) for d in range(20 + i * 7 % 5)] + [{"held": {"on": "soon"}}, {"team": "B"}])`);
  try {
    await nav("Data sources");
    await page.getByRole("button", { name: "Add data source" }).click();
    await page.getByRole("button", { name: "MongoDB" }).click();
    await page.getByRole("radio", { name: "Connection string" }).click();
    await page.getByLabel("Connection string", { exact: true }).last().fill(process.env.MONGO_WALK_URL!);
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(page.getByRole("checkbox", { name: "reviews", exact: true })).toBeChecked();
    await page.getByRole("radio", { name: /^Business terms/ }).click();
    await page.getByRole("button", { name: "Add a term" }).click();
    await page.keyboard.type("Rated review"); // the keyboard is in the new term
    await page.keyboard.press("Tab");
    await page.keyboard.type("Has a team");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await expect(page.getByLabel(/^How it is calculated, as in a MongoDB aggregation/)).toHaveAttribute("placeholder", '{"$sum": "$amount"}');
    await shot("149-mongodb-term");
    await finish("Reviews");
    await page.getByRole("main").getByRole("button", { name: /New question/ }).click();
    const dark = async (name: string) => { await page.evaluate(() => document.documentElement.classList.add("dark")); await shot(name); await page.evaluate(() => document.documentElement.classList.remove("dark")); };
    await page.getByRole("radio", { name: "Investigate" }).click();
    await page.getByLabel("Your question").fill("Number of performance reviews by month");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert")).toContainText("Investigate doesn't work with MongoDB yet.");
    await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
    await shot("106-mongodb-investigate");
    await dark("106-mongodb-investigate-dark");
    await page.getByRole("button", { name: "Ask in Quick" }).click();
    await expect(page.locator("canvas").first()).toBeVisible();
    await expect(page.locator("article")).toHaveCount(1); // the same question, asked again
    await expect(page.getByRole("radio", { name: "Quick" })).toHaveAttribute("aria-checked", "true");
    await shot("107-mongodb-quick");
    await page.getByLabel("Your question").fill("Predict the reviews for the next 3 months");
    await page.keyboard.press("Enter");
    const box = page.getByRole("region", { name: "Forecast: reviews" });
    await expect(box.getByRole("row")).toHaveCount(5); // the month that is running, and three more
    await expect(box).toContainText(/1 of [\d,]+ documents left out: no readable date in "held.on" \(for example _id \w+\)/);
    await expect(page.getByText("This asks for a prediction, so it was forecast from the past months.")).toBeVisible();
    await shot("108-mongodb-prediction");
    await dark("108-mongodb-prediction-dark");
    await box.getByRole("listitem").last().scrollIntoViewIfNeeded();
    await shot("109-mongodb-figures");
    await dark("109-mongodb-figures-dark");
  } finally {
    reviews("");
  }
});

test("MongoDB without a database name", async () => {
  test.skip(!process.env.MONGO_WALK_ALL, "set MONGO_WALK_ALL, a connection string without a database, whose user reads crm.orders, shop.orders, shop.eu.orders and more than 60 collections in big, to run it");
  const dark = async (name: string) => { await page.evaluate(() => document.documentElement.classList.add("dark")); await shot(name); await page.evaluate(() => document.documentElement.classList.remove("dark")); };
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: "MongoDB" }).click();
  await expect(page.getByText("Leave blank for every database that this user may read.")).toBeVisible();
  await shot("78-mongodb-fields");
  // A server without TLS, with the options as they are: the same steps as with a connection string.
  const server = new URL(process.env.MONGO_WALK_ALL!), status = page.getByRole("main").getByRole("status");
  await page.getByLabel("Port").fill(server.port);
  await page.getByLabel("User name").fill(decodeURIComponent(server.username));
  await page.getByLabel("Password", { exact: true }).fill(decodeURIComponent(server.password));
  await page.getByRole("button", { name: "Test", exact: true }).click();
  await expect(status.getByRole("listitem")).toHaveText([/^Resolve host/, /^Reach the server$/, /^Secure connection \(TLS\), TLS is off/, /^Sign in$/, /^Check read-only access/, /^List collections, \d+ databases/]);
  await shot("134-mongodb-fields-test");
  await page.getByRole("button", { name: "Security options" }).click();
  await page.getByLabel("Encrypted connection (TLS)").selectOption({ label: "Always" });
  await page.getByRole("button", { name: "Test", exact: true }).click();
  await expect(status).toContainText("This MongoDB server does not offer an encrypted connection.");
  await shot("135-mongodb-no-tls");
  await dark("135-mongodb-no-tls-dark");
  await page.getByLabel("Encrypted connection (TLS)").selectOption({ label: "Use it if the server offers it" }); // it counts for a string too
  await page.getByRole("radio", { name: "Connection string" }).click();
  await page.getByLabel("Connection string", { exact: true }).last().fill(process.env.MONGO_WALK_ALL!);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Select collections to ask questions about" })).toBeVisible();
  await expect(page.getByText(/^0 of \d+ selected$/).first()).toBeVisible(); // many: nothing is selected
  await page.getByRole("checkbox", { name: "All of shop" }).check();
  await page.getByRole("checkbox", { name: "All of crm" }).check();
  await expect(page.getByText(/^3 of \d+ selected$/).first()).toBeVisible();
  await shot("79-mongodb-collections");
  await dark("79-mongodb-collections-dark");
  await finish("Everything");
  await shot("80-mongodb-start");
  await page.getByRole("main").getByRole("button", { name: "New question" }).first().click();
  const step = page.getByRole("form", { name: "Choose the databases" });
  await step.getByRole("checkbox", { name: "All databases" }).check();
  await expect(step.getByRole("note")).toContainText("One question reads one database, so choosing one gives clearer answers. For clean answers, describe the collections. 3 of 3 collections are not fully described. orders exists in 2 databases: choose one, or say in your question which you mean.");
  await shot("130-mongodb-choose");
  await dark("130-mongodb-choose-dark");
  await step.getByRole("button", { name: "Use these databases" }).click();
  await expect(page.getByRole("button", { name: "Change the databases: All databases" })).toBeVisible();
  await nav("Data sources");
  await page.getByRole("button", { name: "Settings for Everything" }).click();
  await page.getByRole("tab", { name: "Collections and context" }).click();
  const tree = page.getByRole("tree", { name: "Collections" });
  await expect(tree.getByRole("treeitem", { expanded: true })).toHaveCount(2); // the databases with selected collections
  await tree.getByRole("button", { name: /^big/ }).click();
  await page.getByRole("checkbox", { name: "big.c001" }).check(); // only its name was read until now
  await expect(page.getByLabel("What v means")).toBeVisible();
  await page.getByLabel("What v means").fill("A number");
  await shot("81-mongodb-context");
  await dark("81-mongodb-context-dark");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Changes saved")).toBeVisible();
  await page.getByRole("tab", { name: "Connection" }).click();
  await page.getByRole("button", { name: "Choose from the server" }).click();
  await expect(page.getByRole("radio", { name: /As the connection string says/ })).toBeChecked();
  await shot("82-mongodb-choose");
  await page.getByRole("button", { name: "Cancel" }).click();
  await nav("SQL Editor");
  await page.getByRole("button", { name: "Database crm" }).click();
  await page.getByRole("button", { name: "Database big" }).click();
  await page.getByRole("button", { name: "c002", exact: true }).click();
  await expect(page.getByRole("button", { name: /^v int/ })).toBeVisible();
  await write(JSON.stringify({ database: "shop", collection: "eu.orders", pipeline: [] }));
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(page.getByText("Bonn")).toBeVisible();
  await shot("83-mongodb-editor");
  await dark("83-mongodb-editor-dark");
  await nav("Data sources");
  await page.getByRole("button", { name: "Settings for Everything" }).click();
  await page.getByRole("main").getByRole("button", { name: "More", exact: true }).first().click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
  await expect(page.getByRole("button", { name: /Everything/ })).toHaveCount(0);
});

test("a real PostgreSQL database", async () => {
  test.skip(!process.env.PG_TEST_URL, "set PG_TEST_URL to run it");
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: "PostgreSQL" }).click();
  await page.getByRole("radio", { name: "Connection string" }).click();
  await page.getByLabel("Connection string", { exact: true }).last().fill(process.env.PG_TEST_URL!);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Select tables to ask questions about" })).toBeVisible();
  await shot("17-choose-tables");
  // Closed here: it waits in the list, says what is missing, and has its password.
  await page.reload();
  await nav("Data sources");
  await expect(page.getByText(/^Not finished yet\. Select tables to ask questions about\. Open Settings/)).toBeVisible();
  await shot("103-not-finished");
  await page.getByRole("button", { name: /^Settings for / }).filter({ visible: true }).and(page.locator("li", { hasText: "Not finished yet" }).getByRole("button")).click();
  await choose("More", "Delete");
  await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
  await page.getByRole("button", { name: "Add data source" }).click();
  await page.getByRole("button", { name: "PostgreSQL" }).click();
  await page.getByRole("radio", { name: "Connection string" }).click();
  await page.getByLabel("Connection string", { exact: true }).last().fill(process.env.PG_TEST_URL!);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("checkbox", { name: /^All tables/ })).toBeChecked();
  await finish("Test database");
  // With a table choice that is not saved yet: it is saved first.
  await nav("Data sources");
  await page.getByRole("button", { name: /^Settings for .*Test database/ }).click();
  await page.getByRole("tab", { name: "Tables and context" }).click();
  const [count, first] = [page.getByText(/^\d+ of \d+ selected$/).first(), page.getByRole("treeitem", { level: 2 }).getByRole("checkbox").first()];
  const before = await count.textContent(), table = await first.getAttribute("aria-label");
  await first.click();
  await expect(count).not.toHaveText(before!);
  const left = await count.textContent();
  await page.getByRole("button", { name: "Save and describe with AI" }).click();
  await expect(page.getByRole("status", { name: "Next step" })).toContainText(/The AI described|nothing to add/);
  await expect(count).toHaveText(left!);
  await shot("64-described-tables");
  await page.getByRole("checkbox", { name: table!, exact: true }).click();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Changes saved")).toBeVisible();
  await nav("SQL Editor");
  await page.getByRole("button", { name: "New query" }).click();
  if (await page.getByRole("main").getByRole("button", { name: "Sample shop" }).count()) await choose("Sample shop", "Test database"); // a new tab stays on the data of the last one
  await page.getByLabel("Query", { exact: true }).click();
  await page.keyboard.type("select version() as version, 12.50::numeric as price, now() as at");
  await page.keyboard.press("ControlOrMeta+Enter");
  await expect(page.getByRole("columnheader", { name: "price" })).toBeVisible();
});

test("the schemas of a question: chosen, confirmed, changed, edited", async () => {
  test.skip(!process.env.PG_TEST_URL, "set PG_TEST_URL to run it");
  const db = "dm_walk_schemas", main = page.getByRole("main"), box = main.getByLabel("Your question"), step = main.getByRole("form", { name: "Choose the schemas" }), tick = (n: string) => step.getByRole("checkbox", { name: n, exact: true });
  const chip = (said: string) => main.getByRole("button", { name: `Change the schemas: ${said}`, exact: true });
  const looks = async (name: string) => { await shot(name); await page.evaluate(() => document.documentElement.classList.add("dark")); await shot(`${name}-dark`); await page.evaluate(() => document.documentElement.classList.remove("dark")); };
  const fresh = async () => { await nav("New question"); await expect(main.getByRole("heading", { name: "What would you like to know?" })).toBeVisible(); };
  inDatabase("", `drop database if exists ${db} with (force)`, `create database ${db}`);
  inDatabase(db, "create schema sales; create schema hr", "create table customers (id int primary key, name text)", "create table sales.orders (id int primary key, customer_id int references customers(id), amount int)",
    "create table sales.returns (id int primary key, customer_id int, reason text)", "create table hr.staff (id int primary key, name text)", "insert into customers values (1, 'Asha'), (2, 'Ben')", "insert into sales.orders values (1, 1, 10), (2, 1, 20), (3, 2, 5)");
  try {
    await nav("Data sources");
    await page.getByRole("button", { name: "Add data source" }).click();
    await page.getByRole("button", { name: "PostgreSQL" }).click();
    await page.getByRole("radio", { name: "Connection string" }).click();
    await page.getByLabel("Connection string", { exact: true }).last().fill(process.env.PG_TEST_URL!.replace(/\/[^/]*$/, `/${db}`));
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(page.getByRole("checkbox", { name: /^All tables/ })).toBeChecked();
    await finish("Company");
    await main.getByRole("button", { name: "New question" }).first().click();

    // Nothing is ticked, and nothing goes to the AI: Enter leads to the choice and keeps the question.
    await expect(step).toBeVisible();
    for (const n of ["All schemas", "public", "sales", "hr"]) await expect(tick(n)).not.toBeChecked();
    const before = await questionsSent();
    await page.getByRole("button", { name: "Suggest questions with AI" }).click();
    await expect(tick("All schemas")).toBeFocused();
    await box.fill("Sold per customer");
    await page.keyboard.press("Enter");
    await expect(tick("All schemas")).toBeFocused();
    await expect(step.getByText("Then your question is sent: Sold per customer")).toBeVisible();
    await step.getByRole("button", { name: "Use these schemas" }).click();
    await expect(step.getByRole("alert")).toHaveText("Tick at least one schema.");
    await tick("All schemas").check();
    await expect(step.getByRole("note")).toContainText("This question can use 3 schemas. For clean answers, describe the tables and link the columns that belong together. 4 of 4 tables are not fully described, and nothing links hr to the others.");
    await looks("120-choose-schemas");
    await tick("hr").uncheck();
    await expect(step.getByRole("note")).toContainText("3 of 3 tables are not fully described.");
    // The note leads to what is missing, and nothing is lost on the way.
    await step.getByRole("button", { name: "Tables and context" }).click();
    await expect(main.getByRole("radio", { name: "Not described" })).toBeChecked();
    const links = main.getByRole("region", { name: "Suggested links" });
    await expect(links.getByRole("listitem")).toHaveText(/sales\.returns\.customer_id is the same as customers\.id/);
    await looks("121-suggested-links");
    await links.getByRole("button", { name: "Link sales.returns.customer_id" }).click();
    await expect(links).toHaveCount(0);
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("Changes saved")).toBeVisible();
    await fresh();
    await expect(box).toHaveValue("Sold per customer");
    await expect(tick("sales")).toBeChecked();
    await expect(tick("hr")).not.toBeChecked();
    expect(await questionsSent()).toBe(before);
    // By keyboard only: Enter in the question, Enter on the button.
    await box.focus();
    await page.keyboard.press("Enter");
    await expect(step.getByRole("button", { name: "Use these schemas" })).toBeFocused();
    await page.keyboard.press("Enter");
    const answers = main.locator("article");
    await expect(answers.getByText("Used: public, sales")).toBeVisible();
    await expect(step).toHaveCount(0);
    await expect(chip("public, sales")).toBeVisible();
    await looks("122-used");

    // Changed in the middle: the next question uses the new one, the earlier answer keeps its line.
    await chip("public, sales").click();
    await tick("public").uncheck();
    await page.keyboard.press("Escape");
    await expect(chip("public, sales")).toBeVisible();
    await chip("public, sales").click();
    await tick("public").uncheck();
    await step.getByRole("button", { name: "Use these schemas" }).click();
    await expect(chip("sales")).toBeVisible();
    await expect(box).toBeFocused();
    await box.fill("What was sold?");
    await page.keyboard.press("Enter");
    await expect(answers.nth(1).getByText("Used: sales", { exact: true })).toBeVisible();
    await expect(answers.nth(0).getByText("Used: public, sales")).toBeVisible();
    // No answer, and not every schema was used.
    await box.fill("help me");
    await page.keyboard.press("Enter");
    await expect(answers.nth(2).getByText("Only sales was searched.")).toBeVisible();
    await looks("123-only-sales");
    await answers.nth(2).getByRole("button", { name: "Ask all schemas" }).click();
    await expect(tick("hr")).toBeChecked();
    await expect(step.getByText("Then your question is sent: help me")).toBeVisible();
    await step.getByRole("button", { name: "Cancel" }).click();
    // Editing an earlier question says what is different now.
    await main.getByRole("paragraph").filter({ hasText: "Sold per customer" }).hover();
    await main.getByRole("button", { name: /edit/i }).first().click();
    await expect(main.getByText("It was asked with public, sales. Now it uses sales.")).toBeVisible();
    await shot("124-edited");
    await page.keyboard.press("Enter");
    await expect(answers).toHaveCount(1);
    await expect(answers.getByText("Used: sales", { exact: true })).toBeVisible();

    // The source changes: a new schema is said and not used; one that is gone has to be chosen again.
    const chat = main.getByRole("heading", { level: 1 }), title = (await chat.textContent())!;
    const untick = async (...n: string[]) => {
      await nav("Data sources");
      await page.getByRole("button", { name: "Settings for Company" }).click();
      await page.getByRole("tab", { name: "Tables and context" }).click();
      for (const x of n) await main.getByRole("checkbox", { name: `All of ${x}` }).click();
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("Changes saved").last()).toBeVisible();
      await page.getByRole("complementary").getByRole("button", { name: title }).first().click();
    };
    await untick("sales");
    await expect(main.getByText("sales has no selected tables any more. Choose the schemas again before the next question.")).toBeVisible();
    await box.fill("What was sold?");
    await page.keyboard.press("Enter");
    await expect(step.getByText("sales has no selected tables any more.")).toBeVisible();
    await shot("125-gone");
    await tick("All schemas").check();
    await step.getByRole("button", { name: "Use these schemas" }).click();
    await expect(answers.nth(1).getByText("Used: public")).toBeVisible();
    await untick("sales");
    await expect(main.getByText("sales is new in Company, and not used in this chat.")).toBeVisible();
    await shot("126-new-schema");
    // Asking the same again after a change: said first, sent with one click.
    await main.getByRole("button", { name: "Change", exact: true }).click();
    await tick("hr").uncheck();
    await tick("sales").check();
    await step.getByRole("button", { name: "Use these schemas" }).click();
    await main.getByRole("button", { name: "Ask again" }).last().click();
    await expect(step.getByText("It was asked with hr, public. Now it uses public, sales.")).toBeVisible();
    await step.getByRole("button", { name: "Use these schemas" }).click();
    await expect(answers.nth(1).getByText("Used: public, sales")).toBeVisible();

    // A new chat has the last choice filled in, and still waits for the click.
    await fresh();
    await expect(tick("public")).toBeChecked();
    await expect(tick("sales")).toBeChecked();
    await expect(tick("hr")).not.toBeChecked();
    const sent = await questionsSent();
    // Narrow.
    await page.setViewportSize({ width: 880, height: 700 });
    await looks("127-choose-narrow");
    expect(await main.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);

    // Ask AI in the SQL Editor: once per tab, with the schema of the tab filled in.
    await nav("SQL Editor");
    await page.getByRole("button", { name: "New query" }).click();
    if (!(await main.getByRole("button", { name: "Company", exact: true }).count())) await main.getByRole("button", { name: /^(Sample shop|Test database|Picked)$/ }).first().click().then(() => page.getByRole("menuitem").filter({ hasText: "Company" }).click());
    await main.getByLabel("Ask AI", { exact: true }).fill("what was sold");
    await page.keyboard.press("Enter");
    await expect(tick("public")).toBeChecked();
    await expect(tick("sales")).not.toBeChecked();
    expect(await questionsSent()).toBe(sent);
    await tick("sales").check();
    await looks("128-editor-narrow");
    await page.setViewportSize({ width: 1280, height: 840 });
    await looks("129-editor");
    await step.getByRole("button", { name: "Use these schemas" }).click();
    await expect(page.getByLabel("Query", { exact: true })).toContainText("sales.orders");
    await expect(chip("public, sales")).toBeVisible();
    // A fix: the schemas in the query count, so nothing is asked.
    await write("select amout from sales.orders");
    await page.getByRole("button", { name: "Run", exact: true }).click();
    await page.getByRole("button", { name: "Fix with AI" }).click();
    await expect(page.getByText("Adds up order value, without cancelled orders.")).toBeVisible();
    await expect(step).toHaveCount(0);
    await nav("Data sources");
    await page.getByRole("button", { name: "Settings for Company" }).click();
    // Terms are suggested only from the schemas that are confirmed.
    await main.getByRole("tab", { name: "Tables and context" }).click();
    await main.getByRole("radio", { name: /^Business terms/ }).click();
    const before2 = await questionsSent(), pick = main.getByRole("form", { name: "Choose the schemas" });
    await main.getByRole("button", { name: "Suggest with AI" }).click();
    await expect(pick).toContainText("Which schemas may the AI look at?");
    expect(await questionsSent()).toBe(before2);
    await pick.getByRole("checkbox", { name: "public", exact: true }).uncheck();
    await pick.getByRole("checkbox", { name: "sales", exact: true }).check();
    await looks("148-terms-schemas");
    await pick.getByRole("button", { name: "Suggest with AI" }).press("Enter");
    await expect(main.getByRole("region", { name: "Suggested terms" }).getByRole("listitem")).toContainText("sum(orders.amount)");
    expect(await questionsSent()).toBe(before2 + 1);
    await main.getByRole("button", { name: "More", exact: true }).first().click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
  } finally { inDatabase("", `drop database if exists ${db} with (force)`); }
});

test("connect without a database name, choose it, and change it later", async () => {
  test.skip(!process.env.PG_TEST_URL, "set PG_TEST_URL to run it");
  const at = new URL(process.env.PG_TEST_URL!);
  onServer("drop database if exists dm_walk_pick with (force)", "create database dm_walk_pick");
  try {
    await nav("Data sources");
    await page.getByRole("button", { name: "Add data source" }).click();
    await page.getByRole("button", { name: "PostgreSQL" }).click();
    await page.getByLabel("Host").fill(at.hostname);
    await page.getByLabel("Port", { exact: true }).fill(at.port);
    await page.getByLabel("User name").fill(at.username);
    await page.getByLabel("Password", { exact: true }).fill(at.password);
    await shot("40-connect");
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Choose a database" })).toBeVisible();
    await expect(page.getByRole("dialog").getByRole("textbox", { name: "Schema" })).toHaveValue("public");
    await expect(page.getByRole("radio", { name: "template1" })).toHaveCount(0);
    await shot("41-choose-database");
    const flip = () => page.evaluate(() => { document.documentElement.classList.toggle("dark"); });
    await flip();
    await shot("43-dark-choose-database");
    await flip();
    await page.getByLabel("Find a database").fill("PICK");
    await expect(page.getByRole("radio")).toHaveCount(1);
    await page.getByLabel("Find a database").fill("");
    await page.getByRole("radio", { name: "postgres" }).check();
    await page.getByRole("dialog").getByRole("button", { name: "Choose", exact: true }).click(); // and it goes on by itself
    await expect(page.getByRole("heading", { name: "Select tables to ask questions about" })).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Name" })).toHaveValue(/^postgres/);
    await finish("Picked");
    await nav("Data sources");
    await page.getByRole("button", { name: /^Settings for .*Picked/ }).click();
    await page.getByRole("tab", { name: "Connection" }).click();
    await page.getByRole("button", { name: "Choose from the server" }).click();
    await page.getByRole("dialog").getByRole("radio", { name: "dm_walk_pick" }).check();
    await shot("42-change-database");
    await page.getByRole("button", { name: "Choose", exact: true }).click();
    await expect(page.getByLabel("Database", { exact: true })).toHaveValue("dm_walk_pick");
    await page.getByRole("button", { name: "Test", exact: true }).click();
    await expect(page.getByRole("status").filter({ hasText: "Sign in" })).toBeVisible();
    await page.getByRole("main").getByRole("button", { name: "More" }).click(); // chats have one too
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
    await expect(page.getByRole("button", { name: /^Settings for .*Test database/ })).toBeVisible();
    await expect(page.getByRole("button", { name: /Picked/ })).toHaveCount(0);
    await nav("SQL Editor");
  } finally { onServer("drop database if exists dm_walk_pick with (force)"); }
});

test("another database for the same source: choose its tables, refresh them, and go back", async () => {
  test.skip(!process.env.PG_TEST_URL, "set PG_TEST_URL to run it");
  const at = new URL(process.env.PG_TEST_URL!), names = ["dm_walk_shop", "dm_walk_clinic"];
  const drop = names.map((n) => `drop database if exists ${n} with (force)`);
  const flip = () => page.evaluate(() => { document.documentElement.classList.toggle("dark"); });
  const both = async (name: string) => { await shot(name); await flip(); await shot(`dark-${name}`); await flip(); };
  onServer(...drop, ...names.map((n) => `create database ${n}`));
  try {
    inDatabase(names[0], "create table orders (id int primary key, amount int)", "create table customers (id int primary key, name text)", "insert into orders values (1, 111)");
    inDatabase(names[1], "create table patients (id int primary key, name text)", "create table visits (id int primary key, patient_id int references patients)");
    await nav("Data sources");
    await page.getByRole("button", { name: "Add data source" }).click();
    await page.getByRole("button", { name: "PostgreSQL" }).click();
    for (const [label, value] of [["Host", at.hostname], ["User name", at.username]]) await page.getByLabel(label).fill(value);
    await page.getByLabel("Port", { exact: true }).fill(at.port);
    await page.getByLabel("Password", { exact: true }).fill(at.password);
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await page.getByRole("radio", { name: names[0] }).check();
    await page.getByRole("dialog").getByRole("button", { name: "Choose", exact: true }).click();
    await page.getByRole("button", { name: "Save and describe with AI" }).click();
    await expect(page.getByRole("status", { name: "Next step" })).toContainText("The AI described");
    await finish("Moving");
    await nav("Data sources");
    await page.getByRole("button", { name: /^Settings for .*Moving/ }).click();
    await page.getByRole("tab", { name: "Tables and context" }).click();
    await expect(page.getByRole("tabpanel")).toContainText("One row per customer."); // the AI wrote it when the source was added
    // A tab with rows and SQL that is not saved.
    await page.getByRole("button", { name: "SQL Editor", exact: true }).last().click();
    await page.getByLabel("Query", { exact: true }).fill("select amount from orders");
    await page.keyboard.press("ControlOrMeta+Enter");
    await expect(page.getByRole("gridcell", { name: "111" }).or(page.getByRole("cell", { name: "111" })).first()).toBeVisible();

    const change = async (name: string) => {
      await nav("Data sources");
      await page.getByRole("button", { name: /^Settings for .*Moving/ }).click();
      await page.getByRole("tab", { name: "Connection" }).click();
      await page.getByLabel("Database", { exact: true }).fill(name);
      await page.getByRole("button", { name: "Save connection" }).click();
    };
    await change("dm_walk_nowhere");
    await expect(page.getByRole("alert")).toContainText("does not exist");
    await change(names[1]);
    const asks = page.getByRole("dialog");
    await expect(asks).toContainText("Not used there: the descriptions of");
    await both("80-change-database");
    await asks.getByRole("button", { name: "Change the database" }).click();
    await expect(page.getByRole("tab", { name: "Tables and context" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("status", { name: "Next step" })).toContainText("Connected to dm_walk_clinic.");
    await expect(page.getByRole("status", { name: "Next step" })).toContainText("Select the tables you want to ask about.");
    await expect(page.getByText("0 of 2 selected", { exact: true }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "New question", exact: true }).last()).toBeDisabled();
    await both("81-choose-again");
    await page.getByRole("checkbox", { name: "All tables" }).check();
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByRole("alert")).toHaveCount(0);

    // Refresh: what is new and gone.
    inDatabase(names[1], "create table doctors (id int primary key)", "drop table visits", "alter table patients add city text");
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    const said = page.getByRole("status", { name: "Next step" });
    await expect(said).toContainText("New: public.doctors.");
    await expect(said).toContainText("Gone: public.visits.");
    await expect(said).toContainText("public.patients: new column city.");
    await expect(page.getByText("New", { exact: true })).toHaveCount(1);
    await expect(said).toContainText("visits is no longer in the database.");
    await expect(page.getByRole("alert")).toHaveCount(0); // said once
    await both("82-refresh");
    await said.getByRole("button", { name: "Remove" }).click();
    await expect(page.getByText("1 of 2 selected", { exact: true }).first()).toBeVisible();
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByRole("alert")).toHaveCount(0);

    // The tab in the SQL Editor: its text stays, the rows of the old database do not, and it says where it runs.
    await nav("SQL Editor");
    await expect(page.getByLabel("Query", { exact: true })).toContainText("select amount from orders");
    await expect(page.getByText("111", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Runs in" })).toContainText(names[1]);
    await both("83-editor-after-change");

    await change(names[0]);
    await expect(page.getByRole("tab", { name: "Tables and context" })).toHaveAttribute("aria-selected", "true"); // nothing was written there, so nothing is asked
    await expect(said).toContainText("2 tables and what was written about them came back");
    await expect(page.getByText("2 of 2 selected", { exact: true }).first()).toBeVisible();
    await both("84-back-again");
    await page.getByRole("main").getByRole("button", { name: "More" }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete data source" }).click();
    await expect(page.getByRole("button", { name: /Moving/ })).toHaveCount(0);
    // A new query does not start on the source that is gone.
    await nav("SQL Editor");
    await expect(page.getByText("The data source of this tab was removed.")).toBeVisible();
    await page.getByRole("button", { name: "New query" }).click();
    await expect(page.getByText("The data source of this tab was removed.")).toHaveCount(0);
  } finally { onServer(...drop); }
});

test("changes: confirmed one by one, refused while Read-only is on, and rows edited in the grid", async () => {
  test.skip(!process.env.PG_TEST_URL, "set PG_TEST_URL to run it");
  const results = page.getByLabel("Results", { exact: true });
  const dialog = page.getByRole("dialog");
  await nav("Data sources");
  await page.getByRole("main").getByRole("button", { name: /^Test database/ }).click();
  await page.getByRole("menuitem", { name: "SQL Editor" }).click();
  await write("drop table if exists dm_walk");
  await page.keyboard.press("ControlOrMeta+Enter"); // no switch first: it asks
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await nav("Data sources");
  await page.getByRole("button", { name: /^Settings for .*Test database/ }).click();
  await page.getByRole("tab", { name: "Connection" }).click();
  const readOnly = page.getByRole("checkbox", { name: /^Read-only/ });
  await expect(readOnly).not.toBeChecked();
  await readOnly.click();
  await expect(readOnly).toBeChecked();
  await shot("26-read-only");
  await nav("SQL Editor");
  await page.getByLabel("Query", { exact: true }).click();
  await page.keyboard.press("ControlOrMeta+Enter");
  await expect(results.getByRole("alert")).toContainText("Read-only is on");
  await expect(dialog).toHaveCount(0);
  await shot("26b-read-only-editor");
  await page.getByRole("button", { name: "Read-only", exact: true }).click();
  await dialog.getByRole("button", { name: "Turn off Read-only" }).click();
  await expect(page.getByRole("button", { name: "Read-only", exact: true })).toHaveCount(0);
  await write("drop table if exists dm_walk; create table dm_walk (id int primary key, name text not null, note text); insert into dm_walk values (1, 'one', null), (2, 'two', 'x'), (3, 'three', 'y')");
  await page.keyboard.press("ControlOrMeta+Shift+Enter");
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  const go = dialog.getByRole("button", { name: "Run 3 changes" });
  await expect(go).toBeDisabled();
  await shot("27-confirm-changes");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("Run a query to see its rows.")).toBeVisible();
  await page.getByLabel("Query", { exact: true }).click();
  await page.keyboard.press("ControlOrMeta+Shift+Enter");
  await dialog.getByLabel("Type dm_walk to confirm").fill("dm_walk");
  await go.click();
  await expect(results.getByText(/^3 rows changed/).first()).toBeVisible();

  const table = page.getByRole("button", { name: "dm_walk", exact: true });
  await expect(table).toBeVisible(); // the list of tables was read again
  await table.dblclick();
  await expect(results.getByRole("cell", { name: "three" })).toBeVisible();
  await page.getByRole("button", { name: "Edit rows" }).click();
  await results.getByRole("cell", { name: "one", exact: true }).dblclick();
  await page.getByLabel("Edit name").fill("it's 1");
  await page.keyboard.press("Enter");
  await results.getByRole("cell", { name: "three", exact: true }).click();
  await page.getByRole("button", { name: "Delete rows" }).click();
  await page.getByRole("button", { name: "Add row" }).click();
  await results.locator("tbody tr").nth(3).locator("td").nth(1).dblclick();
  await page.getByLabel("Edit id").fill("4");
  await page.keyboard.press("Enter");
  await results.locator("tbody tr").nth(3).locator("td").nth(2).dblclick();
  await page.getByLabel("Edit name").fill("four");
  await page.keyboard.press("Enter");
  await shot("28-edit-rows");
  await page.getByRole("button", { name: "Review 3 changes" }).click();
  await expect(dialog).toContainText("it''s 1");
  await shot("29-review-rows");
  await dialog.getByRole("button", { name: "Run 3 changes" }).click();
  await expect(page.getByText("3 changes saved")).toBeVisible();
  await expect(results.getByRole("cell", { name: "it's 1" })).toBeVisible();
  await page.getByRole("button", { name: "Done" }).click();
  await expect(results.getByRole("cell", { name: "four" })).toBeVisible();
  await expect(results.getByRole("cell", { name: "three" })).toHaveCount(0);

  await page.getByRole("radio", { name: "History" }).click();
  await expect(page.getByText("changed data").first()).toBeVisible();
  await shot("30-history");
  await page.getByRole("radio", { name: "Tables" }).click();
  await page.getByRole("button", { name: "Indexes" }).click();
  await page.getByRole("button", { name: /^dm_walk_pkey/ }).click();
  await expect(page.getByRole("heading", { name: "CREATE statement" })).toBeVisible();
  await shot("31-structure-postgres");
  await write("drop table dm_walk");
  await page.keyboard.press("ControlOrMeta+Enter");
  await dialog.getByLabel("Type dm_walk to confirm").fill("dm_walk");
  await dialog.getByRole("button", { name: "Run the change" }).click();
  await expect(table).toHaveCount(0);
});

test("other databases and schemas: browse, run there, change data there", async () => {
  test.skip(!process.env.PG_TEST_URL, "set PG_TEST_URL to run it");
  onServer("drop database if exists dm_walk_second with (force)", "create database dm_walk_second");
  second = true;
  onServer("create table city (id int primary key, name text)", "insert into city values (1, 'second city')", "create schema archive", "create schema nothing_here",
    "create table archive.old_city (id int primary key, name text)", "insert into archive.old_city values (1, 'old city')");
  const results = page.getByLabel("Results", { exact: true }), dialog = page.getByRole("dialog");
  const other = page.getByRole("button", { name: "Database dm_walk_second" }), archive = page.getByRole("button", { name: "Schema archive" });
  const runsIn = page.getByRole("button", { name: "Runs in" });
  await page.getByRole("button", { name: "Read the tables again" }).click();
  await expect(other).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("button", { name: "Schema public" })).toHaveAttribute("aria-expanded", "true"); // the source's own place is open
  await expect(page.getByRole("button", { name: "Schema pg_catalog" })).toHaveCount(0);
  await other.click();
  await archive.click();
  await page.getByRole("button", { name: "Schema nothing_here" }).click();
  await expect(page.getByText("No tables.")).toBeVisible();
  await page.getByRole("button", { name: "old_city", exact: true }).dblclick();
  await expect(results.getByRole("cell", { name: "old city" })).toBeVisible();
  await expect(runsIn).toContainText("dm_walk_second / public");
  await expect(page.getByLabel("Ask AI")).toBeDisabled();
  await shot("34-databases");

  await archive.click({ button: "right" });
  await shot("35-schema-menu");
  await page.getByRole("menuitem", { name: "New query here" }).click();
  await expect(runsIn).toContainText("dm_walk_second / archive");
  await page.getByRole("button", { name: "Make dm_walk_second read-only" }).click();
  await expect(page.getByRole("button", { name: "Read-only", exact: true })).toBeVisible();
  await page.getByLabel("Query", { exact: true }).fill("update old_city set name = 'new' where id = 1");
  await page.keyboard.press("ControlOrMeta+Enter");
  await expect(results.getByRole("alert")).toContainText("dm_walk_second");
  await expect(dialog).toHaveCount(0);
  await page.getByRole("button", { name: "Read-only", exact: true }).click();
  await expect(dialog.getByRole("heading")).toHaveText("Turn off Read-only for dm_walk_second?");
  await dialog.getByRole("button", { name: "Turn off Read-only" }).click();
  await expect(page.getByRole("button", { name: "Make dm_walk_second read-only" })).toBeVisible();
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(dialog.getByRole("heading")).toHaveText("Run this change in dm_walk_second?");
  await shot("36-confirm-in-database");
  await dialog.getByRole("button", { name: "Run the change" }).click();
  await expect(results.getByText(/^1 row changed/).first()).toBeVisible();

  await runsIn.click();
  await shot("37-runs-in");
  await page.keyboard.press("Escape");
  await page.getByRole("searchbox", { name: "Filter" }).fill("old_ci");
  await expect(page.getByRole("button", { name: "old_city", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Schema nothing_here" })).toHaveCount(0);
  await page.getByRole("searchbox", { name: "Filter" }).fill("");
  await choose("Tree options", "Show system schemas");
  await expect(page.getByRole("button", { name: "Schema pg_catalog" }).first()).toBeVisible();
  await choose("Tree options", "Show system schemas");
  await page.getByRole("radio", { name: "History" }).click();
  await page.getByRole("button", { name: /update old_city/ }).first().click();
  await expect(runsIn).toContainText("dm_walk_second / archive"); // the history knows where it ran
  await page.getByRole("radio", { name: "Tables" }).click();
  await write("select name from old_city");
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(results.getByRole("cell", { name: "new", exact: true })).toBeVisible();
});

test("dark mode, and everything is still there after a restart", async () => {
  await nav("Settings");
  await page.getByRole("tab", { name: "General" }).click();
  await page.getByRole("radio", { name: "Dark" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await shot("66-dark-about");
  await app.close();
  await open();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.getByRole("complementary").getByRole("button", { name: "Revenue by month", exact: true }).click();
  await expect(page.locator("article")).toHaveCount(3);
  await page.locator("article").first().scrollIntoViewIfNeeded();
  await shot("15-dark-answer");
  await page.getByRole("complementary").getByRole("button", { name: "Which categories sell best?", exact: true }).click();
  await page.locator("article").first().getByText("What is wrong?").first().scrollIntoViewIfNeeded();
  await shot("77-dark-vote-down");
  await nav("Quality");
  await expect(page.getByRole("main").getByText("Revenue by month, voted down")).toBeVisible();
  await shot("78-dark-needs-attention");
  await page.getByRole("tab", { name: /Verified questions/ }).click();
  await page.getByRole("main").getByRole("listitem").filter({ hasText: "Which categories sell best?" }).getByRole("button", { expanded: false }).first().click(); // its last test was kept
  await expect(page.getByRole("heading", { name: /Query of the AI/ })).toBeVisible();
  await shot("79-dark-different-result");
  await nav("SQL Editor");
  await page.getByRole("tab", { name: "Monthly revenue" }).click();
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await expect(page.getByLabel("Results").getByRole("row").nth(3)).toBeVisible();
  await shot("16-dark-editor");
  if (process.env.PG_TEST_URL) {
    await page.getByRole("tab").filter({ hasText: "Query" }).last().click();
    await expect(page.getByRole("button", { name: "Runs in" })).toContainText("dm_walk_second / archive"); // the tab kept its place
    await expect(page.getByRole("button", { name: "old_city", exact: true })).toBeVisible(); // and the tree what was open
    await shot("38-dark-databases");
    await page.getByRole("tab", { name: "dm_walk" }).first().click();
    await write("create table dm_dark (id int); drop table dm_dark; nonsense; select 1");
    await page.keyboard.press("ControlOrMeta+Shift+Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    await shot("32-dark-confirm");
    await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
    await write("select 1 as a; select nope; select 2");
    await page.keyboard.press("ControlOrMeta+Shift+Enter");
    await expect(page.getByRole("tablist", { name: "Statements" })).toBeVisible();
    await shot("33-dark-run-all");
  }
  await page.getByRole("complementary").getByRole("button", { name: /^Terminal/ }).click();
  await expect(page.locator(".xterm-rows")).toContainText(/\S/);
  await page.keyboard.type("ls -la /");
  await page.keyboard.press("Enter");
  await shot("17-dark-terminal");
  await page.getByRole("button", { name: "End this terminal" }).click();
  await nav("Data sources");
  await page.getByRole("button", { name: "Add data source" }).click();
  await shot("18-dark-add-source");
  await nav("Settings");
  await shot("19-dark-settings");
  // The local server is in use: removing it says by what.
  await page.getByRole("listitem").filter({ hasText: "Local or custom server" }).getByRole("button", { name: "Remove" }).click();
  await expect(page.getByRole("dialog")).toContainText("Sample shop");
  await shot("59-dark-remove-local");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  // The walk has no cloud provider, so the engine's question is played here. The engine's part has its own tests.
  await page.route("**/ask", (route) => route.fulfill({ contentType: "application/x-ndjson", headers: { "access-control-allow-origin": "*" }, body: JSON.stringify({ type: "result", result: {
    question: "", status: "model_needed", attempts: [], localOnly: [{ id: "x", name: "Sample shop", model: "the local model llama", gone: true }], localModel: null, cloud: { provider: "anthropic", name: "Anthropic", model: "anthropic/claude-opus-5-6" } } }) + "\n" }));
  await nav("New question");
  await page.getByLabel("Your question").fill("Revenue by month again");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Send to Anthropic in this chat" })).toBeVisible();
  await shot("60-dark-local-gone");
  await page.getByRole("button", { name: "Open AI settings" }).click();
  await expect(page.getByRole("heading", { name: "Providers" })).toBeVisible();
  expect(problems).toEqual([]);
});

test("a damaged app database: say it, try again, use the good copy", async () => {
  const { dataDir } = await page.evaluate(() => (window as unknown as { desktop: { about: () => Promise<{ dataDir: string }> } }).desktop.about());
  await app.close();
  for (const end of ["-wal", "-shm"]) rmSync(path.join(dataDir, `app.db${end}`), { force: true, recursive: true, maxRetries: 10 }); // Windows: until the engine is gone, too
  const file = path.join(dataDir, "app.db");
  const damaged = Buffer.concat([readFileSync(file).subarray(0, 5000), Buffer.alloc(30_000, "x")]);
  writeFileSync(file, damaged);
  problems.length = 0;
  await open();
  for (let i = 0; i < 2; i++) {
    await expect(page.getByRole("alert")).toContainText("is damaged");
    await expect(page.getByRole("alert")).toContainText("There is a good copy from");
    if (!i) await shot("69-damaged");
    await page.getByRole("button", { name: "Try again" }).click(); // it is still damaged, and it is still said
  }
  expect(readFileSync(file).equals(damaged)).toBe(true);
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByRole("button", { name: "Use the good copy" }).click();
  await expect(page.getByRole("heading", { name: /Welcome|What would you like/ })).toBeVisible();
  const aside = readdirSync(dataDir).find((n) => n.startsWith("app-damaged-"))!;
  expect(readFileSync(path.join(dataDir, aside)).equals(damaged)).toBe(true);
  expect(problems).toEqual([]);
});
