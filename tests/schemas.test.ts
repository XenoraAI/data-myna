import assert from "node:assert/strict";
import { test } from "node:test";
import { label, look, noteFor, sameUse, scopesOf, type Facts } from "../src/ask/scope.ts";
import type { Schema } from "../src/lib/api.ts";
import type { Message } from "../src/lib/nlsql/types.ts";
import { likelyLinks } from "../src/sources/context.ts";

const source = (names: string[], connector = "postgres") => ({ connector, schemas: names.map((name) => ({ name, tables: 1 })) }) as Parameters<typeof look>[0];
const facts = (tables: Record<string, boolean>, links: [string, string][] = []): Facts => ({ tables: Object.entries(tables).map(([k, described]) => { const [schema, name] = k.split("."); return { schema, name, described }; }), links });

test("what became of a choice", () => {
  const s = source(["hr", "public", "sales"]);
  assert.equal(look(s).need, true);
  assert.equal(look(source(["public"])).need, false);
  const all = { use: ["public", "sales"], of: ["public", "sales"] };
  assert.deepEqual(look(s, all), { names: ["hr", "public", "sales"], gone: [], added: ["hr"], need: false });
  assert.deepEqual(look(source(["hr", "public"]), all).gone, ["sales"]);
  assert.equal(look(source(["hr", "public"]), all).need, true);
  assert.equal(label(s, ["hr", "public", "sales"]), "All schemas");
  assert.equal(label(s, ["public", "sales"]), "public, sales");
  assert.equal(label(source(["a", "b", "c", "d"], "mongodb"), ["a", "b", "c"]), "3 of 4 databases");
});

test("a chat has the last choice", () => {
  const user = (id: string, use: string[]) => ({ id, role: "user", text: "", schemas: { s: { use, of: ["a", "b"] } } }) as Message;
  const now = scopesOf([user("1", ["a"]), { id: "2", role: "user", text: "" }, user("3", ["b", "a"])]);
  assert.deepEqual(now.s.use, ["b", "a"]);
  assert.ok(sameUse(now.s, { use: ["a", "b"], of: [] }));
});

test("the note", () => {
  const two = source(["public", "sales"]), three = source(["hr", "public", "sales"]);
  const say = (s: typeof two, f: Facts, use = s.schemas.map((x) => x.name)) => noteFor(s, f, use);
  assert.deepEqual(say(two, facts({ "public.a": true, "sales.b": false })), { ready: false, missing: true,
    text: "This question can use 2 schemas. For clean answers, describe the tables and link the columns that belong together. 1 of 2 tables is not fully described, and nothing links public and sales." });
  assert.equal(say(two, facts({ "public.a": true, "sales.b": true }, [["public", "sales"]])).ready, true);
  assert.match(say(three, facts({ "hr.p": true, "public.a": true, "sales.b": true }, [["public", "sales"]])).text, /together\. Nothing links hr to the others\.$/);
  assert.match(say(three, facts({ "hr.p": true, "public.a": true, "sales.b": true })).text, /Nothing links them\.$/);
  assert.match(say(three, facts({ "hr.c": true, "public.c": true, "sales.c": true })).text, /together\. c exists in 3 schemas: choose one, or say in your question which you mean\.$/);
  assert.match(say(source(["crm", "shop"], "mongodb"), facts({ "crm.a": true, "shop.b": true })).text, /^One question reads one database, so choosing one gives clearer answers\.$/);
});

test("links to suggest", () => {
  const table = (schema: string, name: string, columns: string, key = "id") => ({ id: `${schema}.${name}`, schema, name, kind: "table", rowCount: 1, comment: "",
    columns: columns.split(" ").map((c) => ({ name: c, nativeType: "int", dataType: c === "note_id" ? "text" : "integer", isPrimaryKey: c === key, foreignKey: null })) }) as Schema["tables"][number];
  const run = (tables: Schema["tables"], context = {}) => likelyLinks({ dialect: "postgres", defaultSchema: "public", schemas: [], tables }, { tables: { ...Object.fromEntries(tables.map((t) => [t.schema === "public" ? t.name : t.id, {}])), ...context } }, () => true);
  const customers = table("public", "customers", "id name"), orders = table("sales", "orders", "id customer_id note_id");
  assert.deepEqual(run([customers, orders]), [{ table: "sales.orders", column: "customer_id", to: "customers", toColumn: "id" }]);
  assert.deepEqual(run([customers, orders], { "sales.orders": { columns: { customer_id: { joins: "customers.id" } } } }), []);
  assert.deepEqual(run([customers, orders, table("sales", "customers", "id")]), []); // two fit
  assert.deepEqual(run([table("public", "people", "person_id name", "person_id"), table("hr", "pay", "id person_id")]), [{ table: "hr.pay", column: "person_id", to: "people", toColumn: "person_id" }]);
  assert.deepEqual(run([table("a", "customers", "id name"), table("b", "customers", "id name")]), []);
  assert.deepEqual(run([customers, table("sales", "notes", "id note_id"), table("hr", "note", "id")]), []); // another type
});
