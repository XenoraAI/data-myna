"""Loaded files as a full SQL database in the SQL Editor: changes, safety, loading the files again, questions afterwards."""
import csv
import json
import threading
import time
import uuid
from pathlib import Path

import duckdb
import openpyxl
import pytest
import yaml
from fastapi.testclient import TestClient

import main
from adapters.files import LOCKED, FilesAdapter
from common import config
from files import store
from repository import db
from routers.app import queries
from test_ask_only_reads import ai  # noqa: F401  (a fixture: an AI that writes what it is told)


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


class Source:
    """Sales.xlsx with the sheets Orders and Customers, and returns.csv."""
    def __init__(self, api, folder):
        self.api, self.folder = api, folder
        self.excel([[1, 1, 99.5, "paid"], [2, 2, 150, "open"], [3, 1, 20.25, "paid"], [4, 1, 20.25, "paid"]])
        (folder / "returns.csv").write_text("order_id,reason\n2,Damaged\n")
        self.items = [i for f in ("Sales.xlsx", "returns.csv") for i in self.preview(f)]
        r = api.post("/datasources/files", json={"name": f"Sales {uuid.uuid4().hex[:6]}", "items": self.items, "enrich": False, "settings": {}})
        assert r.status_code == 201, r.text
        self.id, self.name = r.json()["id"], r.json()["name"]

    def excel(self, orders, columns=("Order ID", "Customer ID", "Amount", "Status")):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Orders"
        for row in [columns, *orders]:
            sheet.append(row)
        sheet = book.create_sheet("Customers")
        for row in (["Customer ID", "Name"], [1, "Asha"], [2, "Birla"]):
            sheet.append(row)
        book.save(self.folder / "Sales.xlsx")

    def preview(self, name):
        found = self.api.post("/files/preview", json={"path": str(self.folder / name)}).json()
        return [{k: t[k] for k in ("path", "file", "sheet", "delimiter", "encoding", "table")} for t in found]

    def post(self, route, **b):
        return self.api.post(f"/datasources/{self.id}/{route}", json={"runId": uuid.uuid4().hex, **b})

    def get(self): return self.api.get(f"/datasources/{self.id}").json()

    def run(self, sql, agree=True, **b):
        """Agrees to what the engine asks."""
        out = self.post("run", sql=sql, **b).json()
        if agree and out.get("confirm"):
            out = self.post("run", sql=sql, **b, confirm=out["confirm"]["token"], typed=out["confirm"]["typeToConfirm"]).json()
        return out

    def ok(self, sql):
        out = self.run(sql)
        assert [r["status"] for r in out["results"]] == ["ok"] * len(out["results"]), out
        return out["results"][-1]

    def rows(self, sql): return self.ok(sql)["rows"]
    def live(self): return {t["name"]: t for t in self.api.get(f"/datasources/{self.id}/schema").json()["tables"]}

    def grid(self, name="orders"):
        r = self.post("table-rows", schema="main", name=name)
        assert r.status_code == 200, r.text
        return r.json()

    def edit(self, *edits, name="orders", agree=True):
        out = self.post("edits", schema="main", name=name, edits=list(edits))
        if out.status_code != 200 or not agree:
            return out.json()
        return self.post("edits", schema="main", name=name, edits=list(edits), confirm=out.json()["confirm"]["token"], typed="").json()

    def adapter(self) -> FilesAdapter:
        return queries.get_connection("files", queries.get_database("local", self.id).connection)


@pytest.fixture
def s(api, tmp_path):
    made = Source(api, tmp_path)
    yield made
    api.delete(f"/datasources/{made.id}")
    assert not list(config.FILES_DIR.glob(f"{made.id}*"))


def key(grid, row): return {"_row": grid["rows"][row][-1]}


# ── changes ──────────────────────────────────────────────────────────────────────────────────────────────

def test_the_tables_are_there_at_once(s):
    live = s.live()
    assert {n: t["rowCount"] for n, t in live.items()} == {"orders": 4, "customers": 2, "returns": 1}
    assert [c["name"] for c in live["orders"]["columns"]] == ["order_id", "customer_id", "amount", "status"]
    assert s.get()["readOnly"] == []


def test_typed_changes_are_confirmed_and_saved_in_the_copy_only(s):
    before = (s.folder / "Sales.xlsx").read_bytes()
    asked = s.run("update orders set status = 'late' where order_id = 2", agree=False)
    assert asked["results"] == [] and "Your Excel file stays" not in str(asked["results"])
    assert "Changes are saved in DataMyna" in asked["confirm"]["copy"]
    assert s.rows("select status from orders where order_id = 2") == [["open"]]
    r = s.ok("update orders set status = 'late' where order_id = 2")
    assert (r["affected"], r["rows"], r["kind"]) == (1, [], "UPDATE")
    assert s.ok("insert into orders values (5, 2, 10, 'paid'), (6, 2, 11, 'paid')")["affected"] == 2
    assert s.ok("delete from orders where order_id = 1 returning order_id")["rows"] == [[1]]
    assert s.run("delete from orders", agree=False)["confirm"]["typeToConfirm"] == "orders"
    assert s.run("delete from orders where order_id = 1", agree=False)["confirm"]["copy"] == ""  # said once
    assert s.rows("select count(*) from orders") == [[5]]
    assert (s.folder / "Sales.xlsx").read_bytes() == before


def test_a_run_is_saved_as_a_whole_or_not_at_all(s):
    out = s.run("update orders set status = 'x'; create table t2 as select * from orders; select count(*) from orders; insert into orders values ('no', 1, 1, 'x')")
    assert [r["status"] for r in out["results"]] == ["undone", "undone", "ok", "error"], out
    assert "t2" not in s.live() and s.rows("select count(*) from orders where status = 'x'") == [[0]]
    assert s.get()["changedTables"] == []


def test_tables_and_views_of_their_own(s):
    s.ok("create table by_customer as select customer_id, sum(amount) as total from orders group by 1")
    s.ok("create view paid as select * from orders where status = 'paid'")
    s.ok('create table "My Notes" (id integer primary key, "Note Text" varchar check (length("Note Text") > 1))')
    live = s.live()
    assert (live["paid"]["kind"], live["paid"]["rowCount"], live["by_customer"]["rowCount"]) == ("view", None, 2)
    assert [c["name"] for c in live["paid"]["columns"]] == ["order_id", "customer_id", "amount", "status"]
    d = s.get()
    assert "main.by_customer" not in d["tables"] and d["status"] == "Connected"  # the person chooses what questions may use
    st = s.api.get(f"/datasources/{s.id}/structure", params={"schema": "main", "name": "My Notes"}).json()
    assert st["primaryKey"] == ["id"] and len(st["checks"]) == 1
    assert "create view" in s.api.get(f"/datasources/{s.id}/structure", params={"schema": "main", "name": "paid"}).json()["create"].lower()
    s.ok("alter table by_customer add column note varchar default 'a'")
    s.ok("drop view paid; drop table by_customer")
    assert set(s.live()) == {"orders", "customers", "returns", "My Notes"}


def test_a_view_whose_table_is_gone_breaks_nothing(s):
    s.ok("create view r2 as select * from returns")
    s.ok("drop table returns")
    assert "r2" in s.live() and "returns" not in s.live()


def test_plan_show_export_history(s, tmp_path):
    s.ok("update orders set status = 'late' where order_id = 2")
    assert s.post("plan", sql="select * from orders").json()["rows"]
    assert [r[0] for r in s.rows("show tables")] == ["customers", "orders", "returns"]
    r = s.post("export", path=str(tmp_path / "o.csv"), sql="select * from orders")
    assert '"error"' not in r.text and "late" in (tmp_path / "o.csv").read_text()
    h = s.api.get(f"/datasources/{s.id}/history").json()
    assert any(x["status"] == "changed" and x["rowCount"] == 1 for x in h)


# ── rows in the grid ─────────────────────────────────────────────────────────────────────────────────────

def test_edit_rows_without_a_primary_key(s):
    g = s.grid()
    assert g["reason"] is None and g["columns"][-1]["hidden"] and g["columns"][-1]["key"]
    assert g["rows"][2][:-1] == ["3", "1", "20.25", "paid"]
    out = s.edit({"type": "update", "key": key(g, 2), "set": {"amount": "21.50", "status": None}, "was": {"amount": "20.25", "status": "paid"}},
                 {"type": "delete", "key": key(g, 3)}, {"type": "insert", "set": {"order_id": "9", "status": "it's %s 100%"}})
    assert [(r["status"], r["affected"]) for r in out["results"]] == [("ok", 1)] * 3, out
    assert s.rows("select * from orders order by 1") == [[1, 1, 99.5, "paid"], [2, 2, 150.0, "open"], [3, 1, 21.5, None], [9, None, None, "it's %s 100%"]]
    asked = s.edit({"type": "delete", "key": key(s.grid(), 0)}, agree=False)
    assert "rowid" in asked["confirm"]["statements"][0]["sql"]


def test_of_two_equal_rows_exactly_one_changes(s):
    s.ok("insert into customers values (7, 'Twin'), (7, 'Twin'), (7, 'Twin')")
    g = s.grid("customers")
    twin = [i for i, r in enumerate(g["rows"]) if r[1] == "Twin"]
    out = s.edit({"type": "update", "key": key(g, twin[1]), "set": {"name": "One"}, "was": {"name": "Twin"}}, name="customers")
    assert out["results"][0]["affected"] == 1, out
    assert s.rows("select name, count(*) from customers where customer_id = 7 group by 1 order by 1") == [["One", 1], ["Twin", 2]]


def test_a_row_that_changed_or_moved_meanwhile_is_not_touched(s):
    g = s.grid()
    s.ok("update orders set status = 'late' where order_id = 1")
    out = s.edit({"type": "delete", "key": key(g, 0)})
    assert out["results"][0]["error"]["code"] == "ROW_CHANGED"
    s.ok("create table big as select range as id, 'n' || range as name from range(300000)")
    g = s.grid("big")
    s.ok("delete from big where id < 250000 and id <> 5")  # DuckDB may number the rows that are left anew
    s.adapter().introspect()
    out = s.edit({"type": "update", "key": key(g, 5), "set": {"name": "x"}, "was": {"name": "n5"}}, name="big")
    assert s.rows("select count(*) from big where name = 'x' and id <> 5") == [[0]]
    assert out["results"][0]["status"] in ("ok", "error") and s.rows("select count(*) from big") == [[50001]]


@pytest.mark.parametrize("bad", [{}, {"_row": "1"}, {"_row": "0:x' or 1=1"}, {"_row": None}, {"order_id": "1"}])
def test_a_row_must_be_named_exactly(s, bad):
    assert s.edit({"type": "delete", "key": bad})["detail"]["code"] == "NOT_EDITABLE"


def test_what_the_grid_cannot_edit(s):
    s.ok("create view v as select * from orders")
    assert "view" in s.grid("v")["reason"]
    s.ok("create table n as select 1 as id, [1, 2] as list, {'a': 1} as part, 'x'::blob as bin, date '2026-01-02' as day, true as yes")
    assert {c["name"]: c["editable"] for c in s.grid("n")["columns"]} == {"id": True, "list": False, "part": False, "bin": False, "day": True, "yes": True, "_row": False}
    g = s.grid("n")
    out = s.edit({"type": "update", "key": key(g, 0), "set": {"day": "2026-02-03", "yes": "false"}, "was": {"day": "2026-01-02", "yes": "true"}}, name="n")
    assert out["results"][0]["affected"] == 1
    s.ok("create table own as select 1 as rowid")
    assert "rowid" in s.grid("own")["reason"]


# ── Read-only and safety ─────────────────────────────────────────────────────────────────────────────────

def test_read_only(s):
    assert s.post("read-only", on=True).json()["readOnly"] == [""]
    for sql in ("delete from orders where order_id = 1", "create table x (a int)", "drop table orders"):
        [r] = s.run(sql)["results"]
        assert r["status"] == "error" and f"Read-only is on for the database {s.name}" in r["error"]["hint"]
    assert s.edit({"type": "insert"})["detail"]["code"] == "READ_ONLY" and "Read-only" in s.grid()["reason"]
    assert s.rows("select count(*) from orders") == [[4]]
    s.post("read-only", on=False)
    s.ok("delete from orders where order_id = 1")


def test_nothing_outside_its_own_database_can_be_reached(s, api, tmp_path):
    other = Source(api, Path(tmp_path / "o").resolve() if (tmp_path / "o").mkdir() else tmp_path / "o")
    theirs, app, leak = store.db_path(other.id), config.APP_DB, tmp_path / "leak"
    secret = tmp_path / "secret.csv"
    secret.write_text("a\nTOPSECRET\n")
    never = [f"attach '{theirs}' as o", "attach ':memory:' as m", "detach x", f"copy orders to '{leak}'", f"copy orders from '{secret}'", f"export database '{leak}'",
             f"import database '{leak}'", "install httpfs", "load httpfs", "load json", "set enable_external_access = true", "reset lock_configuration", "pragma database_list",
             "pragma enable_external_access", "use memory", "checkpoint", "force checkpoint", "vacuum", "call pragma_version()", "prepare p as delete from orders", "execute p",
             "create secret s (type http)", "create persistent secret s (type http)", "create schema x", "create macro f() as 1", "create function f() as 1",
             "create sequence q", "create type t as enum ('a')", "create temp table t (a int)", "create table temp.t (a int)", "drop schema main cascade", "begin", "commit; select 1"]
    for sql in never:
        out = s.run(sql)
        assert out["results"] and any(r["status"] == "error" for r in out["results"]) and out["confirm"] is None, (sql, out)
    reads = [f"read_csv('{secret}')", f"'{secret}'", f"read_text('{secret}')", f"read_blob('{app}')", f"read_json('{secret}')", f"read_parquet('{secret}')", f"glob('{tmp_path}/*')",
             f"'{theirs}'", f"sniff_csv('{secret}')", "read_csv('https://example.com/a.csv')", f"sqlite_scan('{app}', 'providers')"]
    for source in reads:
        for sql in (f"select * from {source}", f"create table stolen as select * from {source}", f"create view stolen as select * from {source}",
                    f"insert into returns select * from {source}", f"update returns set reason = (select max(x) from {source} t(x))",
                    f"delete from returns where reason in (select 'Damaged' from {source})"):
            out = s.run(sql)
            assert out["results"][-1]["status"] == "error" and "TOPSECRET" not in str(out), (sql, out)
    assert not leak.exists() and set(s.live()) == {"orders", "customers", "returns"} and s.rows("select count(*) from returns") == [[1]]
    assert other.rows("select count(*) from orders") == [[4]]
    api.delete(f"/datasources/{other.id}")


def test_the_connections_themselves_are_locked(s):
    """Without the check of the text, DuckDB itself refuses."""
    a = s.adapter()
    for sql in ("delete from orders", "drop table orders", "commit; delete from orders", "select 1; select 2", "pragma database_list", "attach ':memory:' as m",
                "with x as (delete from orders returning *) select * from x", "explain analyze delete from orders"):
        with pytest.raises(Exception):
            a.run_readonly(sql, 5)
    writer = a.open(readonly=False)
    try:
        for sql in ("attach ':memory:' as m", "set threads = 1", "load json", "delete from orders; select 1", "checkpoint", "copy orders to '/tmp/dm_no.csv'", "commit"):
            with pytest.raises(Exception):
                writer.execute(sql)
        for sql in ("delete from orders", "with x as (delete from orders returning *) select * from x", "commit; delete from orders", "explain analyze delete from orders"):
            with pytest.raises(Exception):  # also while somebody else is changing data
                a.run_readonly(sql, 5)
        assert dict(writer.conn.execute("select name, value from duckdb_settings() where name in ('enable_external_access', 'lock_configuration')").fetchall()) \
            == {k: v for k, v in LOCKED.items() if k in ("enable_external_access", "lock_configuration")}
    finally:
        writer.close()
    assert s.rows("select count(*) from orders") == [[4]]


# ── several at once, Stop ────────────────────────────────────────────────────────────────────────────────

def test_reading_goes_on_while_one_writer_works(s):
    a, seen = s.adapter(), []
    writer = a.open(readonly=False)
    writer.execute("delete from orders")
    try:
        started = time.time()
        assert a.run_readonly("select count(*) from orders", 5)["rows"] == [[4]]  # as it was before
        assert time.time() - started < 2
        second = threading.Thread(target=lambda: seen.append(s.ok("insert into orders values (8, 1, 1, 'x')")["affected"]))
        second.start()
        time.sleep(.5)
        assert not seen  # waits for its turn
    finally:
        writer.rollback()
        writer.close()
    second.join(10)
    assert seen == [1] and s.rows("select count(*) from orders") == [[5]]


def test_a_writer_waits_for_long_reads_and_can_be_stopped(s):
    rows = s.adapter().stream("select range as n from range(2000000)")
    next(rows)
    next(rows)
    asked = s.post("run", sql="delete from orders where order_id = 1").json()["confirm"]
    out = []
    t = threading.Thread(target=lambda: out.append(s.api.post(f"/datasources/{s.id}/run", json={"sql": "delete from orders where order_id = 1", "runId": "w1", "confirm": asked["token"]}).json()))
    t.start()
    time.sleep(.5)
    assert not out and s.api.post("/cancel/w1").json()["cancelled"]
    t.join(10)
    rows.close()
    assert out[0]["results"][0]["error"]["code"] == "CANCELLED" and s.rows("select count(*) from orders") == [[4]]


def test_stop_undoes_a_long_change(s):
    sql = "create table big as select a.range + b.range as n from range(1000000) a, range(100000) b where (a.range * b.range) % 7 = 3"
    asked = s.post("run", sql=sql).json()["confirm"]
    out = []
    t = threading.Thread(target=lambda: out.append(s.api.post(f"/datasources/{s.id}/run", json={"sql": sql, "runId": "w2", "confirm": asked["token"]}).json()))
    t.start()
    time.sleep(1)
    began = time.time()
    s.api.post("/cancel/w2")
    t.join(20)
    assert time.time() - began < 5 and out[0]["results"][0]["error"]["code"] == "CANCELLED" and "big" not in s.live()


# ── business context and questions ───────────────────────────────────────────────────────────────────────

def test_the_business_context_follows_new_names(s):
    text = yaml.safe_load(s.get()["semanticYaml"])
    text["tables"]["orders"]["description"] = "Every order"
    text["tables"]["orders"]["columns"]["amount"]["description"] = "In rupees"
    del text["tables"]["orders"]["columns"]["status"]  # hidden from the AI on purpose
    text["metrics"] = {"revenue": {"description": "", "sql": "sum(amount)", "tables": ["orders"]}}
    assert s.api.patch(f"/datasources/{s.id}", json={"semanticYaml": yaml.safe_dump(text)}).status_code == 200
    s.ok("alter table orders rename to sales; alter table sales rename column amount to value; alter table sales add column region varchar")
    d = s.get()
    cat = yaml.safe_load(d["semanticYaml"])
    assert "orders" not in cat["tables"] and cat["tables"]["sales"]["description"] == "Every order"
    cols = cat["tables"]["sales"]["columns"]
    assert cols["value"]["description"] == "In rupees" and "region" in cols and "status" not in cols and "amount" not in cols
    assert cat["metrics"]["revenue"]["tables"] == ["sales"] and "main.sales" in d["tables"]
    assert d["status"] == "Connected", d["statusMessage"]
    assert [i["table"] for i in d["connection"]["sources"]] == ["sales", "customers", "returns"] and d["changedTables"] == ["sales"]


def test_it_says_what_needs_attention(s):
    assert s.post("verified", question="How many returns?", sql="select count(*) as n from returns").status_code == 204
    s.ok("alter table returns rename column reason to why")
    assert s.get()["status"] == "Connected"
    s.ok("drop table returns")
    d = s.get()
    assert d["status"] == "Needs attention" and "How many returns?" in d["statusMessage"] and "main.returns" not in d["tables"]
    s.ok("create table returns as select 1 as order_id")
    s.api.patch(f"/datasources/{s.id}", json={"tables": [*d["tables"], "main.returns"]})
    s.ok("alter table returns add column a int")
    assert s.get()["status"] == "Connected"


def test_no_chosen_table_left(s):
    s.ok("drop table orders; drop table customers; drop table returns")
    d = s.get()
    assert d["status"] == "Needs attention" and "Select tables" in d["statusMessage"] and d["tables"] == []


def test_questions_use_the_changed_data(s, ai):  # noqa: F811
    # The stand-in AI forbids changes, so the data is changed past it.
    with duckdb.connect(str(store.db_path(s.id))) as c:
        c.execute("update orders set amount = 1000 where order_id = 1")
        c.execute('create table "Big Ones" as select * from orders where amount > 500')
    s.api.get(f"/datasources/{s.id}/schema", params={"refresh": True})

    def ask(sql):
        ai.sql = sql
        return json.loads(s.post("ask", question="How much?", mode="quick").text.splitlines()[-1])["result"]
    assert ask("select max(amount) as m from orders")["rows"] == [[1000.0]]
    assert ask('select count(*) as n from "Big Ones"')["status"] == "failed"  # not chosen
    d = s.get()
    assert s.api.patch(f"/datasources/{s.id}", json={"tables": [*d["tables"], "main.Big Ones"]}).status_code == 200
    assert ask('select count(*) as n from "Big Ones"')["rows"] == [[1]]
    assert ask('select count(*) as n from "big ones"')["rows"] == [[1]]
    for sql in ('drop table "Big Ones"', "delete from orders", "create view v as select 1"):
        assert ask(sql)["status"] == "failed"
    assert "Big Ones" in s.live() and "v" not in s.live()


# ── loading the files again ──────────────────────────────────────────────────────────────────────────────

def test_loading_again_never_loses_changes_unasked(s):
    s.ok("update orders set status = 'mine'")
    s.ok("create table notes as select 'keep me' as note; create view paid as select * from orders")
    assert s.get()["changedTables"] == ["orders"]
    s.excel([[1, 1, 5, "new"]])
    r = s.api.post(f"/datasources/{s.id}/refresh", json={})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "WOULD_LOSE" and r.json()["detail"]["tables"] == ["orders"]
    assert s.rows("select distinct status from orders") == [["mine"]]
    assert s.api.post(f"/datasources/{s.id}/refresh", json={"lose": ["customers"]}).status_code == 400
    r = s.api.post(f"/datasources/{s.id}/refresh", json={"lose": ["orders"]})
    assert r.status_code == 200 and r.json()["changedTables"] == [] and r.json()["canUndoLoad"]
    assert s.rows("select * from orders") == [[1, 1, 5, "new"]] and s.rows("select note from notes") == [["keep me"]] and s.rows("select count(*) from paid") == [[1]]
    assert "main.notes" not in r.json()["tables"]
    # One step back.
    r = s.api.post(f"/datasources/{s.id}/undo-load")
    assert r.status_code == 200 and r.json()["changedTables"] == ["orders"] and not r.json()["canUndoLoad"]
    assert s.rows("select distinct status from orders") == [["mine"]] and s.rows("select count(*) from orders") == [[4]]
    assert s.api.post(f"/datasources/{s.id}/undo-load").status_code == 400


def test_a_table_of_their_own_is_not_replaced_unasked(s):
    s.ok("create table stock as select 1 as mine")
    (s.folder / "stock.csv").write_text("sku\nA\n")
    items = s.preview("stock.csv")
    r = s.api.post(f"/datasources/{s.id}/files", json={"items": items})
    assert r.json()["detail"]["code"] == "WOULD_LOSE" and s.rows("select mine from stock") == [[1]]
    r = s.api.post(f"/datasources/{s.id}/files", json={"items": items, "lose": ["stock"]})
    assert r.status_code == 200 and s.rows("select sku from stock") == [["A"]] and "main.stock" in r.json()["tables"]


def test_a_dropped_or_renamed_table_and_loading_again(s):
    s.ok("drop table returns; alter table customers rename to clients; alter table orders drop column status")
    d = s.get()
    assert d["changedTables"] == ["clients", "orders", "returns"]
    r = s.api.post(f"/datasources/{s.id}/refresh", json={"lose": d["changedTables"]})
    assert r.status_code == 200, r.text
    assert set(s.live()) == {"clients", "orders", "returns"} and "status" in [c["name"] for c in s.live()["orders"]["columns"]]
    assert set(r.json()["tables"]) == {"main.clients", "main.orders", "main.returns"} and r.json()["status"] == "Connected"


def test_a_name_that_files_cannot_have(s):
    s.ok('alter table orders rename to "Orders 2026"')
    d = s.get()
    assert "main.Orders 2026" in d["tables"] and d["changedTables"] == ["orders"]
    r = s.api.post(f"/datasources/{s.id}/refresh", json={"lose": ["orders"]})
    assert r.status_code == 200 and {"orders", "Orders 2026"} <= set(s.live())


def test_a_failed_load_changes_nothing(s):
    s.ok("update orders set status = 'mine'")
    (s.folder / "Sales.xlsx").write_bytes(b"not a workbook")
    assert s.api.post(f"/datasources/{s.id}/refresh", json={"lose": ["orders"]}).status_code == 400
    assert s.rows("select distinct status from orders") == [["mine"]] and s.get()["changedTables"] == ["orders"] and not s.get()["canUndoLoad"]
    (s.folder / "Sales.xlsx").unlink()
    assert s.api.post(f"/datasources/{s.id}/refresh", json={"lose": ["orders"]}).json()["detail"]["code"] == "FILES_MOVED"


def test_taking_a_file_away_can_be_undone(s):
    r = s.api.post(f"/datasources/{s.id}/files", json={"remove": ["returns"]})
    assert r.status_code == 200 and "returns" not in s.live()
    s.api.post(f"/datasources/{s.id}/undo-load")
    assert s.rows("select count(*) from returns") == [[1]] and len(s.get()["connection"]["sources"]) == 3


# ── a source of an earlier version ───────────────────────────────────────────────────────────────────────

def test_a_source_of_an_earlier_version_opens_and_can_be_changed(api, tmp_path):
    """Made as version 0.1 made it: tables in the file, and only `sources` in its configuration."""
    ds_id = "ds_" + uuid.uuid4().hex[:16]
    config.FILES_DIR.mkdir(parents=True, exist_ok=True)
    (tmp_path / "old.csv").write_text("id,city\n1,Oslo\n")
    with duckdb.connect(str(store.db_path(ds_id)), config={"storage_compatibility_version": "v1.0.0"}) as c:
        c.execute("create table old (id bigint, city varchar)")
        c.execute("insert into old values (1, 'Oslo')")
        c.execute("comment on table old is 'Loaded from old.csv'")
    item = {"path": str(tmp_path / "old.csv"), "file": "old.csv", "sheet": None, "delimiter": None, "encoding": None, "table": "old"}
    db.execute("insert into datasources (id, tenant_id, name, connector, config, tables, semantic_yaml, settings, stats, status, created_at, updated_at) "
               "values (?, 'local', ?, 'files', ?, '[\"main.old\"]', ?, '{}', '{}', 'Connected', ?, ?)", ds_id, f"Old {ds_id}", json.dumps({"sources": [item]}),
               "database: main\ntables:\n  old:\n    description: Cities\n    columns:\n      id: {}\n      city: {}\n", db.now(), db.now())
    s = Source.__new__(Source)
    s.api, s.id, s.folder = api, ds_id, tmp_path
    d = s.get()
    assert (d["readOnly"], d["changedTables"], d["canUndoLoad"], d["status"]) == ([], [], False, "Connected")
    assert s.rows("select city from old") == [["Oslo"]]
    s.ok("insert into old values (2, 'Rome')")
    assert s.get()["changedTables"] == ["old"] and yaml.safe_load(s.get()["semanticYaml"])["tables"]["old"]["description"] == "Cities"
    api.delete(f"/datasources/{ds_id}")


def test_loading_a_larger_file(api, tmp_path):
    with open(tmp_path / "big.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "v"])
        w.writerows([i, f"v{i}"] for i in range(30000))
    s = Source(api, tmp_path)
    r = api.post(f"/datasources/{s.id}/files", json={"items": s.preview("big.csv")})
    assert r.status_code == 200 and s.live()["big"]["rowCount"] == 30000
    g = s.post("table-rows", schema="main", name="big", maxRows=10).json()
    assert g["truncated"] and s.edit({"type": "delete", "key": key(g, 3)}, name="big")["results"][0]["affected"] == 1
    assert s.rows("select count(*) from big") == [[29999]]
    api.delete(f"/datasources/{s.id}")


# ── several files in one table ───────────────────────────────────────────────────────────────────────────

class Shop:
    """A source made of CSV files, each {name: text}."""
    def __init__(self, api, folder):
        self.api, self.folder, self.id = api, folder, None

    def item(self, name, text, table=None, mode="new"):
        path = self.folder / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, "utf-8")
        found = self.api.post("/files/preview", json={"path": str(path)}).json()
        return {**found[0], "table": table or found[0]["table"], "mode": mode}

    def make(self, *items):
        r = self.api.post("/datasources/files", json={"name": f"Shop {uuid.uuid4().hex[:6]}", "items": items})
        if r.status_code == 201:
            self.id = r.json()["id"]
        return r

    def load(self, *items, **b):
        return self.api.post(f"/datasources/{self.id}/files", json={"items": items, **b})

    def rows(self, sql): return Source.rows(self, sql)
    ok, run, post, get, live = Source.ok, Source.run, Source.post, Source.get, Source.live

    def types(self, name): return {c["name"]: c["nativeType"] for c in self.live()[name]["columns"]}


@pytest.fixture
def shop(api, tmp_path):
    made = Shop(api, tmp_path)
    yield made
    if made.id:
        api.delete(f"/datasources/{made.id}")


def test_files_with_the_same_columns_fill_one_table(shop):
    jan = shop.item("jan.csv", "Order ID,Amount\n1,5\n2,6\n", "orders")
    feb = shop.item("feb.csv", " amount ,ORDER id\n7,3\n", "orders", "add")  # another order, case and spaces
    staff = shop.item("staff.csv", "id,name\n1,Asha\n")
    assert jan["key"] == feb["key"] != staff["key"]
    assert shop.make(jan, feb, staff).status_code == 201
    assert shop.rows("select order_id, amount from orders order by 1") == [[1, 5], [2, 6], [3, 7]] and shop.rows("select count(*) from staff") == [[1]]
    # Later, twice, with what was written about the table.
    shop.api.patch(f"/datasources/{shop.id}", json={"semanticYaml": shop.get()["semanticYaml"].replace("Loaded from jan.csv; feb.csv", "Every order")})
    for n in (4, 5):
        r = shop.load(shop.item(f"m{n}.csv", f"Order ID,Amount\n{n},1\n", "orders", "add"))
        assert r.status_code == 200, r.text
    d = shop.get()
    assert [f["file"] for f in d["connection"]["sources"] if f["table"] == "orders"] == ["jan.csv", "feb.csv", "m4.csv", "m5.csv"]
    assert yaml.safe_load(d["semanticYaml"])["tables"]["orders"]["description"] == "Every order" and d["changedTables"] == [] and d["status"] == "Connected"
    # Loading the files again makes the table from all of them, once.
    (shop.folder / "jan.csv").write_text("Order ID,Amount\n1,50\n")
    assert shop.api.post(f"/datasources/{shop.id}/refresh", json={}).status_code == 200
    assert shop.rows("select order_id, amount from orders order by 1") == [[1, 50], [3, 7], [4, 1], [5, 1]]
    # Under a new name they stay together; removing the table removes all of it, and that can be undone.
    shop.ok("alter table orders rename to sales")
    assert {f["table"] for f in shop.get()["connection"]["sources"]} == {"sales", "staff"}
    assert shop.load(remove=["sales"], lose=["sales"]).status_code == 200 and [f["table"] for f in shop.get()["connection"]["sources"]] == ["staff"]
    shop.api.post(f"/datasources/{shop.id}/undo-load")
    assert shop.rows("select count(*) from sales") == [[4]]


def test_adding_rows_keeps_changes_from_the_sql_editor(shop):
    shop.make(shop.item("a.csv", "id,v\n1,x\n", "t"))
    shop.ok("update t set v = 'mine'; create table own as select 9 as id, 'o' as v")
    assert shop.load(shop.item("b.csv", "id,v\n2,y\n", "t", "add")).status_code == 200
    assert shop.rows("select v from t order by id") == [["mine"], ["y"]] and shop.get()["changedTables"] == ["t"]
    # Also into a table of their own: loading its file again would lose the rest, so that asks.
    assert shop.load(shop.item("c.csv", "id,v\n3,z\n", "own", "add")).status_code == 200
    assert shop.rows("select id from own order by 1") == [[3], [9]] and shop.get()["changedTables"] == ["own", "t"]
    assert shop.api.post(f"/datasources/{shop.id}/refresh", json={"lose": ["t"]}).json()["detail"]["code"] == "WOULD_LOSE"


@pytest.mark.parametrize("text", ["id\n2\n", "id,v,more\n2,y,z\n", "id,w\n2,y\n"])
def test_other_columns_never_go_into_a_table(shop, text):
    shop.make(shop.item("a.csv", "id,v\n1,x\n", "t"))
    r = shop.load(shop.item("good.csv", "id,v\n5,g\n", "t", "add"), shop.item("b.csv", text, "t", "add"))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "OTHER_COLUMNS"
    assert shop.rows("select id from t") == [[1]] and len(shop.get()["connection"]["sources"]) == 1  # all or nothing


def test_a_new_table_never_takes_the_place_of_another(shop):
    a = shop.item("a.csv", "id,v\n1,x\n", "t")
    r = shop.make(a, shop.item("b.csv", "q\n1\n", "t"))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "SAME_NAME"
    shop.make(a)
    r = shop.load(shop.item("b.csv", "q\n1\n", "t"))
    assert r.status_code == 400 and "already a table called t" in r.json()["detail"]["message"] and shop.rows("select v from t") == [["x"]]
    assert shop.load(shop.item("b.csv", "q\n1\n", "t", "")).status_code == 200 and shop.rows("select q from t") == [[1]]  # asked for


@pytest.mark.parametrize("header, same", [
    ("1,2026-01-02,x", False), ("id,id", False), ("id,", False), ("名前,年齢", False), ("Größe,Grüße", False), ("Amount ($),id", True)])
def test_names_that_say_nothing_never_match(shop, header, same):
    assert bool(shop.item("a.csv", f"{header}\n{','.join('3' for _ in header.split(','))}\n")["key"]) == same


def test_an_amount_in_another_unit_is_another_column():
    assert store.columns_key(["Amount ($)", "id"]) != store.columns_key(["Amount (%)", "id"]) and store.columns_key(["Order_ID"]) == store.columns_key([" order id "])


@pytest.mark.parametrize("first, then, type_, rows", [
    ("5", "2.50", "DECIMAL(21,2)", ["5.00", "2.50"]),  # whole numbers become decimals
    ("1.5", "2.125", "DECIMAL(20,3)", ["1.500", "2.125"]),
    ("1.5", "7", "DECIMAL(18,1)", ["1.5", "7.0"]),
    ("9007199254740993", "1e300", None, "need a kind of number"),  # would change what is there
    ("5", "n/a", None, '"n/a" in v, row 1 of b.csv, is not a whole number'),
    ("2026-01-02", "2026-01-03 10:00", "TIMESTAMP", ["2026-01-02 00:00:00", "2026-01-03 10:00:00"]),
    ("2026-01-02", "02/01/2026", None, "is not a date"),
    ("true", "maybe", None, "is not yes or no"),
    ("abc", "5", "VARCHAR", ["abc", "5"]),
    ("", "5", "BIGINT", [None, "5"]),  # had no value until now
    ("5", "", "BIGINT", ["5", None]),
])
def test_values_of_another_type_are_never_changed(shop, first, then, type_, rows):
    shop.make(shop.item("a.csv", f"id,v\n1,{first}\n", "t"))
    r = shop.load(shop.item("b.csv", f"id,v\n2,{then}\n", "t", "add"))
    if type_:
        assert r.status_code == 200, r.text
        assert shop.types("t")["v"] == type_ and shop.rows("select v::varchar from t order by id") == [[x] for x in rows]
    else:
        assert r.status_code == 400 and r.json()["detail"]["code"] == "OTHER_TYPES" and rows in r.json()["detail"]["message"]
        assert shop.rows("select count(*) from t") == [[1]] and "Nothing was loaded" in r.json()["detail"]["hint"]


def test_every_excel_sheet_can_go_into_the_same_table(s):
    book = openpyxl.Workbook()
    for n, name in enumerate(("North", "South"), 1):
        sheet = book.create_sheet(name)
        for row in (["Customer ID", "Name"], [n * 10, name]):
            sheet.append(row)
    book.save(s.folder / "more.xlsx")
    items = [{**i, "table": "customers", "mode": "add"} for i in s.preview("more.xlsx") if i["sheet"] in ("North", "South")]
    assert s.api.post(f"/datasources/{s.id}/files", json={"items": items}).status_code == 200
    assert s.rows("select name from customers order by customer_id") == [["Asha"], ["Birla"], ["North"], ["South"]]
