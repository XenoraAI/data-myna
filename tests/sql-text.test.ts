import assert from "node:assert/strict";
import { test } from "node:test";
import { copyRows, firstRows, quoteName, tableName, template } from "../src/editor/sql-text.ts";

test("names are quoted only when the database needs it", () => {
  assert.equal(quoteName("orders", "postgres"), "orders");
  assert.equal(quoteName("Orders", "postgres"), '"Orders"');
  assert.equal(quoteName("Orders", "duckdb"), "Orders");
  assert.equal(quoteName("order", "mysql"), "`order`");
  assert.equal(quoteName("a]b", "tsql"), "[a]]b]");
  assert.equal(quoteName('say "hi"', "duckdb"), '"say ""hi"""');
});

test("the default schema is left out", () => {
  const s = { dialect: "postgres", defaultSchema: "public" } as const;
  assert.equal(tableName({ schema: "public", name: "users" }, s), "users");
  assert.equal(tableName({ schema: "Sales", name: "user" }, s), '"Sales"."user"');
});

test("first rows in each kind of database", () => {
  const t = { schema: "x", name: "orders" };
  assert.equal(firstRows(t, { dialect: "tsql", defaultSchema: "x" }), "select top 100 *\nfrom orders");
  assert.deepEqual(JSON.parse(firstRows(t, { dialect: "mongodb", defaultSchema: "x" })), { collection: "orders", pipeline: [{ $limit: 100 }] });
});

test("templates only become a statement when a person fills them in", () => {
  const s = { dialect: "postgres", defaultSchema: "public" } as const;
  const col = (name: string, isPrimaryKey = false) => ({ name, nativeType: "INT", dataType: "integer", isPrimaryKey, foreignKey: null });
  const t = { schema: "public", name: "order", columns: [col("id", true), col("Total")] };
  assert.equal(template("select", t, s), 'select id,\n       "Total"\nfrom "order"');
  assert.equal(template("insert", t, s), 'insert into "order" (id, "Total")\nvalues (/* int */, /* int */)');
  assert.equal(template("update", t, s), 'update "order"\nset "Total" = /* int */\nwhere id = /* int */');
  assert.equal(template("delete", t, s), 'delete from "order"\nwhere id = /* int */');
  assert.equal(template("count", t, s), 'select count(*)\nfrom "order"');
});

test("rows for the clipboard", () => {
  const cols = ["a", "b"], rows = [[1, "it's \\ x"], [null, 'two\nlines "q"']];
  assert.equal(copyRows("text", cols, rows, "postgres"), '1\tit\'s \\ x\n\t"two\nlines ""q"""');
  assert.equal(copyRows("headings", cols, [[1, true]], "postgres"), "a\tb\n1\ttrue");
  assert.equal(copyRows("text", ["a"], [['say "x"']], "postgres"), 'say "x"');
  assert.equal(copyRows("insert", cols, rows.slice(0, 1), "mysql", "t"), "INSERT INTO t (a, b) VALUES (1, 'it''s \\\\ x');");
  assert.equal(copyRows("insert", cols, [[null, true]], "tsql"), "INSERT INTO table_name (a, b) VALUES (NULL, 1);");
  assert.deepEqual(JSON.parse(copyRows("json", ["a", "a"], [[1, 2]], "postgres")), [{ a: 1, a_2: 2 }]);
});
