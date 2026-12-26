import assert from "node:assert/strict";
import test from "node:test";
import type { Schema } from "../src/lib/api.ts";
import { problems, progress, same, toContext, toDraft, withoutGone, type Context } from "../src/sources/context.ts";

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

test("two measures with one name are not merged unseen", () => {
  const d = { ...toDraft({ text: "", context }), metrics: [["a", { sql: "1" }], ["a ", { sql: "2" }]] as [string, object][] };
  assert.match(problems(d, schema)[0].text, /two measures/);
});
