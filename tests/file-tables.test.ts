import assert from "node:assert/strict";
import { test } from "node:test";
import { answer, differs, filesReady, groupsOf, question, targetsOf, toItems, twice, type Picked, type There } from "../src/sources/file-tables.ts";

const file = (name: string, columns: string[], more: Partial<Picked> = {}): Picked => ({ path: `/x/${name}.csv`, file: `${name}.csv`, sheet: null, delimiter: ",", encoding: null, table: name,
  key: [...columns].sort().join(), hash: name, rows: [], columns: columns.map((c) => ({ source: c, name: c, type: "text" })), ...more });
const orders: There = { name: "orders", columns: ["ID", "amount"], changed: false, from: [file("jan", ["amount", "id"])] };
const modes = (items: Picked[], there: There[] = []) => toItems(items, there).map((i) => `${i.file} ${i.mode} ${i.table}`);

test("nothing is joined unasked, and files that do not match are never asked about", () => {
  const items = [file("a", ["id", "amount"]), file("b", ["amount", "id"]), file("c", ["id"]), file("d", ["x"], { key: null }), file("e", ["x"], { key: null })];
  const groups = groupsOf(items, []);
  assert.deepEqual(groups.map((g) => g.files.map((f) => f.table)), [["a", "b"]]);
  assert.equal(question(groups[0]), "a.csv and b.csv have the same columns. Put them in one table?");
  assert.deepEqual(modes(items), ["a.csv new a", "b.csv new b", "c.csv new c", "d.csv new d", "e.csv new e"]);
});

test("one table: the first file makes it, unticked and later files stay on their own", () => {
  let items = [file("a", ["id"]), file("b", ["id"]), file("c", ["id"])];
  items = answer(items, groupsOf(items, [])[0], [], "one").map((i) => (i.table === "a" ? { ...i, joins: false } : { ...i, one: "all" }));
  items.push(file("d", ["id"]));
  assert.deepEqual(modes(items), ["a.csv new a", "b.csv new all", "d.csv new d", "c.csv add all"]);
  assert.ok(filesReady(items));
  assert.equal(filesReady(items.map((i) => ({ ...i, one: "d" }))), false); // d.csv makes that one
  assert.deepEqual(modes(items.slice(0, 1)), ["a.csv new a"]); // the others were left out: no question any more
});

test("a table that is there: rows are added, a taken name is refused, replacing has to be ticked", () => {
  const items = [file("feb", ["id", "amount"]), file("jan", ["id", "amount"])], [g] = groupsOf(items, [orders]);
  assert.deepEqual(g.tables, ["orders"]);
  const chosen = answer(items, g, [orders], "+orders");
  assert.deepEqual(modes(chosen, [orders]), ["jan.csv new jan", "feb.csv add orders"]); // jan is in it already
  assert.equal(twice(chosen[1], { ...g, pick: "+orders" }, [orders]), "orders");
  assert.equal([...targetsOf([file("orders", ["q"])], [orders]).values()][0].problem, "There is already a table called orders.");
  assert.deepEqual(modes([file("orders", ["q"], { replace: true })], [orders]), ["orders.csv  orders"]);
  // Replaced first, then the rows of the other file.
  assert.deepEqual(modes([{ ...chosen[0] }, { ...items[1], replace: true, joins: false, pick: "+orders" }], [orders]), ["jan.csv  orders", "feb.csv add orders"]);
  assert.deepEqual(groupsOf([file("m", ["id", "amount"])], [{ ...orders, columns: ["id", "amount", "status"], changed: true }]), []);
  assert.equal(differs(file("m", ["id", "city"]), [], [orders]), "Compared with orders: without amount, and with city.");
});
