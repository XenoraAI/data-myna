import assert from "node:assert/strict";
import test from "node:test";
import type { Schema } from "../src/lib/api.ts";
import { exampleTerm, inOrder, problems, progress, same, startBranches, toContext, toDraft, withoutGone, type Context } from "../src/sources/context.ts";

const column = (name: string) => ({ name, nativeType: "text", dataType: "text", isPrimaryKey: false, foreignKey: null });
const table = { id: "public.orders", schema: "public", name: "orders", kind: "table" as const, rowCount: 1, comment: "", columns: [column("state"), column("mail")] };
const schema: Schema = { dialect: "postgres", defaultSchema: "public", schemas: [], tables: [table] };
const context: Context = {
  tables: { orders: { description: "Orders", columns: { state: { description: "How far", values: { "1": "paid" } }, mail: { pii: "exclude" } } } },
  metrics: { revenue: null }, rules: [{ revenue: "without returns" }], aliases: null, verified_queries: [{ question: "a", sql: "b" }],
};

test("a form that nobody touched changes nothing", () => assert.ok(same(toContext(toDraft({ text: "", context })), { ...context, metrics: { revenue: {} } })));

test("a column kept from the AI needs no description", () => {
  assert.deepEqual(progress(table, context.tables.orders, false), { needs: false, label: "Described" });
  assert.equal(progress(table, {}, true).label, "Not described yet");
});

test("what the database no longer has is named, and removed in one step", () => {
  const d = toDraft({ text: "", context: { tables: { gone: {}, orders: { columns: { old: {}, state: { description: "x", joins: "gone.id" } } } } } });
  assert.equal(problems(d, schema).length, 3);
  const after = withoutGone(d, schema);
  assert.deepEqual(problems(after, schema), []);
  assert.deepEqual(after.context.tables, { orders: { columns: { state: { description: "x" } } } });
});

test("two terms with one name are not merged unseen", () => {
  const d = { ...toDraft({ text: "", context }), metrics: [["a", { sql: "1" }], ["a ", { sql: "2" }]] as [string, object][] };
  assert.match(problems(d, schema)[0].text, /two terms/);
});

test("a term needs a meaning or a calculation, not both", () => {
  const said = (m: object) => problems({ ...toDraft({ text: "", context: { tables: {} } }), metrics: [["Active", m]] }, schema).map((p) => p.text);
  assert.deepEqual(said({ description: "Has no leaving date" }), []);
  assert.deepEqual(said({ sql: "left_on is null" }), []);
  assert.deepEqual(said({ description: " " }), ["Say what Active means."]);
});

test("the example fits the selected tables, else it is a general one", () => {
  const of = (name: string, columns: string[], spec: Context["tables"][string] = {}) => exampleTerm({ ...schema, tables: [{ ...table, id: `public.${name}`, name, columns: columns.map(column) }] }, { tables: { [name]: spec } });
  assert.equal(of("employees", ["name", "leaving_date"]), "Active employee = no leaving date");
  assert.equal(of("staffMembers", ["leftOn"]), "Active staff member = “left on” is empty");
  assert.equal(of("invoices", ["paid_at"]), "Unpaid invoice = “paid at” is empty");
  assert.equal(of("deliveries", ["state"], { columns: { state: { values: { open: "", cancelled: "" } } } }), "Valid delivery = state is not cancelled");
  assert.equal(of("things", ["remaining", "status"]), "Active employee = no leaving date");
  assert.equal(exampleTerm({ ...schema, tables: [{ ...table, columns: [column("left_on")] }] }, { tables: {} }), "Active employee = no leaving date");
});

test("schemas: with selected tables first and open, else a few small ones open and many closed", () => {
  const list = (...names: string[]) => names.map((s) => ({ ...table, id: `${s}.t`, schema: s }));
  const three = list("b", "c", "a"), picked = startBranches(three, (t) => t.schema === "c");
  assert.deepEqual(inOrder(["b", "c", "a"], picked), ["c", "a", "b"]);
  assert.deepEqual([...picked.open], ["c"]);
  assert.equal(startBranches(three, () => false).open.size, 3);
  assert.equal(startBranches(list("a", "b", "c", "d"), () => false).open.size, 0);
  assert.equal(startBranches([...three, ...Array(30).fill(three[0])], () => false).open.size, 0);
  assert.equal(startBranches(Array(400).fill(table), () => false).open.size, 1); // the only one
});
