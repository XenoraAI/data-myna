"""The SQL Editor against real, throwaway servers. Each part runs when its address is set:
PG_TEST_URL, MYSQL_TEST_URL, MARIADB_TEST_URL, MSSQL_TEST_URL. The tests drop and create tables whose names start with dm_."""
import json
import os
import socket
import threading
import time
import uuid
from urllib.parse import urlsplit

import fake_ai
import pytest
from fastapi.testclient import TestClient

import main
from adapters.changes import Changes
from domain.models import ConnectionConfig
from routers.app import editor, queries

URLS = {k: os.getenv(v) for k, v in {"postgres": "PG_TEST_URL", "mysql": "MYSQL_TEST_URL", "mariadb": "MARIADB_TEST_URL", "sqlserver": "MSSQL_TEST_URL"}.items()}
pytestmark = pytest.mark.skipif(not any(URLS.values()), reason="no test database set")
MY = ("mysql", "mariadb")


class Db:
    def __init__(self, api, kind):
        self.api, self.kind = api, kind
        self.schema = {"postgres": "public", "sqlserver": "dbo"}.get(kind, "")
        self.conn = {"mode": "uri", "uri": URLS[kind], "sslMode": "prefer"}
        if not self.schema:
            self.schema = URLS[kind].rsplit("/", 1)[1].split("?")[0]
        self.reset()
        r = api.post("/datasources", json={"name": f"T {kind}", "connector": kind, "connection": self.conn, "tables": [f"{self.schema}.dm_item"],
                                           "settings": {"readOnly": [""]}})
        assert r.status_code == 201, r.text
        self.id = r.json()["id"]
        assert r.json()["readOnly"] == []  # it has its own switch

    def raw(self, *sqls):
        """Straight to the server, past the app."""
        a = queries.get_connection(self.kind, ConnectionConfig.model_validate(self.conn))
        for s in sqls:
            c = a.open(readonly=False)
            try:
                cur = a.user_cursor(c)
                cur.execute(s)
                rows = [list(r.values()) if isinstance(r, dict) else list(r) for r in cur.fetchall()] if cur.description else []
                c.commit()
            finally:
                c.close()
        return rows

    def reset(self):
        big = {"postgres": "bigint", "sqlserver": "bigint"}.get(self.kind, "bigint")
        auto = {"postgres": "int generated always as identity", "sqlserver": "int identity"}.get(self.kind, "int auto_increment")
        stamp = {"sqlserver": "datetime2(3)"}.get(self.kind, "timestamp(3)" if self.kind == "postgres" else "datetime(3)")
        self.raw("drop view if exists dm_view", "drop table if exists dm_child", "drop table if exists dm_item", "drop table if exists dm_new",
                 "drop table if exists dm_nokey", "drop table if exists dm_auto",
                 f"create table dm_item (id {big} primary key, name varchar(20) not null, price decimal(12,3), at {stamp} null, ratio float default 0.1)",
                 f"create table dm_auto (id {auto} primary key, note varchar(10) default 'x', twice "
                 + ("int generated always as (7) stored)" if self.kind == "postgres" else "as (7))" if self.kind == "sqlserver" else "int as (7) stored)"),
                 "create table dm_nokey (a int)",
                 "create table dm_child (a int, b int, item bigint, primary key (a, b), constraint dm_fk foreign key (item) references dm_item (id), "
                 "constraint dm_ck check (b > 0))", "create index dm_idx on dm_child (item, a)",
                 "create view dm_view as select id, name from dm_item",
                 *(f"insert into dm_item values ({i}, 'n{i}', {i}.125, '2026-01-0{i} 10:20:30.123', 0.1)" for i in (1, 2, 3)),
                 "insert into dm_item values (9007199254740993, 'big', null, null, 1e-7)")

    def read_only(self, on):
        r = self.api.post(f"/datasources/{self.id}/read-only", json={"on": on})
        assert r.json()["readOnly"] == ([""] if on else [])
        return r

    def post(self, sql, **kw):
        return self.api.post(f"/datasources/{self.id}/run", json={"sql": sql, "runId": uuid.uuid4().hex, **kw}).json()

    def run(self, sql, **kw):
        """Like a person: agrees to the summary."""
        first = self.post(sql, **kw)
        c = first.get("confirm")
        return self.post(sql, **kw, confirm=c["token"], typed=c["typeToConfirm"]) if c else first

    def names(self):
        return [r[0] for r in self.raw("select name from dm_item order by id")]

    def count(self, table):
        return self.raw(f"select count(*) from {table}")[0][0]


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.fixture(scope="module", params=list(URLS))
def shared(api, request):
    if not URLS[request.param]:
        pytest.skip("address not set")
    db = Db(api, request.param)
    yield db
    db.raw("drop view if exists dm_view", *(f"drop table if exists {t}" for t in ("dm_child", "dm_item", "dm_new", "dm_nokey", "dm_auto")))
    api.delete(f"/datasources/{db.id}")


@pytest.fixture
def db(shared):
    shared.reset()
    shared.read_only(False)
    return shared


def states(out):
    return [r["status"] for r in out["results"]]


def test_reads_run_without_asking_and_errors_have_a_place(db):
    out = db.post("select id from dm_item where id = 1;\nselect 'a;b' as x; -- ;\nselect nmae from dm_item; select 1")
    assert states(out) == ["ok", "ok", "error", "skipped"] and out["confirm"] is None
    assert out["results"][1]["rows"] == [["a;b"]]
    bad = out["results"][2]
    assert "nmae" in bad["error"]["message"]
    text = "select id from dm_item where id = 1;\nselect 'a;b' as x; -- ;\nselect nmae from dm_item; select 1"
    assert text[bad["position"]:].startswith("nmae")
    assert states(db.post("select 1 as a; select 2 as b", at=16)) == ["ok"]


def test_a_change_needs_its_own_confirmation(db):
    sql = "update dm_item set name = 'new' where id = 1"
    first = db.post(sql)
    assert first["results"] == [] and first["confirm"]["statements"][0]["kind"] == "UPDATE" and first["confirm"]["typeToConfirm"] == ""
    assert db.names()[0] == "n1"
    token = first["confirm"]["token"]
    for body in ({"sql": "update dm_item set name = 'new' where id = 2", "confirm": token}, {"sql": sql, "confirm": token},  # used up by the first
                 {"sql": sql, "confirm": "guess"}):
        assert db.post(**body)["detail"]["code"] == "CONFIRM_AGAIN"
    assert db.names() == ["n1", "n2", "n3", "big"]
    out = db.post(sql, confirm=db.post(sql)["confirm"]["token"])
    assert states(out) == ["ok"] and out["results"][0]["affected"] == 1 and db.names()[0] == "new"
    history = db.api.get(f"/datasources/{db.id}/history").json()
    assert history[0]["status"] == "changed" and history[0]["rowCount"] == 1


def test_a_confirmation_ends(db, monkeypatch):
    sql = "delete from dm_item where id = 1"
    token = db.post(sql)["confirm"]["token"]
    monkeypatch.setattr(time, "monotonic", lambda t=time.monotonic: t() + 301)
    assert db.post(sql, confirm=token)["detail"]["code"] == "CONFIRM_AGAIN" and len(db.names()) == 4


def test_the_setting_is_checked_when_it_runs(db):
    sql = "delete from dm_item where id = 1"
    token = db.post(sql)["confirm"]["token"]
    db.read_only(True)
    out = db.post(f"select 1; {sql}", confirm=token)
    assert states(out) == ["skipped", "error"] and "Connection tab" in out["results"][1]["error"]["hint"]
    assert states(db.post(sql, confirm=token)) == ["error"]
    assert "Read-only" in rows_of(db)["reason"] and "detail" in edit(db, [{"type": "delete", "key": {"id": "1"}}], agree=False)[0]
    for general in ({"readOnly": []}, {"allowChanges": True}, {}):  # the general way in does not turn it off
        db.api.patch(f"/datasources/{db.id}", json={"settings": general})
        assert states(db.post(sql)) == ["error"] and len(db.names()) == 4


def test_statements_that_only_show_something_run_without_asking(db):
    mysql = ["show tables", "SHOW CREATE TABLE dm_item", "describe dm_item", "desc `dm_item` name", "explain dm_item", "explain select * from dm_item",
             "explain format=json select * from dm_item", "show columns from dm_item where field = 'name'"]
    shows = {"postgres": ["show search_path", "show all", "explain select * from dm_item", "explain (analyze, format json) with x as (select 1) select * from x",
                          "explain analyze select * from dm_item"],
             "sqlserver": ["sp_help", "exec sp_help 'dm_item'", "execute sys.sp_columns @table_name = N'dm_item'", "exec sp_helpindex dm_item", "sp_tables"]}.get(db.kind, mysql)
    asks = {"postgres": ["explain analyze delete from dm_item", "explain (analyze) update dm_item set name = 'x'", "explain delete from dm_item",
                         "explain analyze with x as (delete from dm_item returning *) select * from x", "explain analyze create table dm_new as select 1 as a"],
            "sqlserver": ["exec sp_rename 'dm_item', 'dm_new'", "exec sp_help 'dm_item' delete from dm_item", "sp_help dm_item delete from dm_item",
                          "exec sp_spaceused 'dm_item', 'true'", "exec dbo.sp_help"],
            }.get(db.kind, ["explain delete from dm_item", "analyze table dm_item", "explain analyze delete from dm_item"])
    for on in (False, True):
        db.read_only(on)
        for sql in shows:
            out = db.post(sql)
            assert out["confirm"] is None and states(out) == ["ok"] and out["results"][0]["rows"], (sql, out)
        for sql in asks:
            out = db.post(sql)
            assert (states(out) == ["error"]) if on else out["confirm"], (sql, out)
    assert len(db.names()) == 4


def test_a_misspelled_read_is_an_error_not_a_change(db):
    for sql in ("select * form dm_item", "select id from dm_item whre id = 1", "with x as (select 1 as a) select * form x"):
        out = db.post(sql)
        assert out["confirm"] is None and states(out) == ["error"] and out["results"][0]["position"], sql
    assert db.post("with x as (select 1 as a) delete form dm_item")["confirm"]  # not surely a read, so the person is asked


def test_read_only_stays_when_the_address_changes(db):
    db.read_only(True)
    host = urlsplit(URLS[db.kind]).hostname
    other = URLS[db.kind].replace(f"@{host}", f"@{socket.gethostbyname(host)}")  # the same server under another name
    assert db.api.patch(f"/datasources/{db.id}", json={"connection": {"uri": other}}).json()["readOnly"] == [""]
    assert db.api.patch(f"/datasources/{db.id}", json={"connection": {"uri": URLS[db.kind]}, "settings": {"readOnly": []}}).json()["readOnly"] == [""]


def test_a_dangerous_change_asks_for_the_name(db):
    c = db.post("delete from dm_item")["confirm"]
    assert c["typeToConfirm"] == "dm_item" and c["statements"][0]["strong"]
    assert db.post("delete from dm_item", confirm=c["token"], typed="dm_itm")["detail"]["code"] == "CONFIRM_AGAIN" and len(db.names()) == 4
    assert db.post("drop table dm_nokey; delete from dm_item")["confirm"]["typeToConfirm"] == f"T {db.kind}"
    out = db.run("delete from dm_child; delete from dm_item")
    assert states(out) == ["ok", "ok"] and db.names() == []


def test_several_changes_are_one_transaction(db):
    out = db.run("insert into dm_item (id, name) values (4, 'n4'); update dm_item set name = 'x' where id = 1; insert into dm_item (id, name) values (4, 'n4'); select 1")
    assert states(out) == ["undone", "undone", "error", "skipped"] and db.names() == ["n1", "n2", "n3", "big"]
    out = db.run("insert into dm_item (id, name) values (4, 'n4'); update dm_item set name = 'x' where id = 1; select count(*) from dm_item")
    assert states(out) == ["ok"] * 3 and out["results"][2]["rows"] == [[5]] and db.names()[0] == "x"


def test_table_changes(db):
    sql = "insert into dm_item (id, name) values (4, 'n4'); create table dm_new (a int); insert into dm_new values (1); insert into dm_missing values (1)"
    asked = db.post(sql)["confirm"]
    out = db.post(sql, confirm=asked["token"], typed=asked["typeToConfirm"])
    if db.kind in MY:  # saved at once, and said so before
        assert any("at once" in n for n in asked["notes"]) and not asked["together"]
        assert states(out) == ["ok", "ok", "undone", "error"] and len(db.names()) == 5 and db.count("dm_new") == 0
    else:
        assert not asked["notes"] and asked["together"] and states(out) == ["undone", "undone", "undone", "error"] and len(db.names()) == 4
        with pytest.raises(Exception):
            db.count("dm_new")
    assert out["structureChanged"]
    db.run("drop table dm_new") if db.kind in MY else None
    assert db.run("create table dm_new (a int)")["structureChanged"]
    assert "dm_new" in [t["name"] for t in db.api.get(f"/datasources/{db.id}/schema").json()["tables"]]
    assert states(db.run("insert into dm_new values (1), (2); truncate table dm_new; drop table dm_new")) == ["ok"] * 3


def test_a_failed_table_change_undoes_the_rest_where_it_can(db):
    out = db.run("insert into dm_item (id, name) values (4, 'n4'); create table dm_item (a int)")
    assert states(out)[1] == "error" and states(out)[0] == ("ok" if len(db.names()) == 5 else "undone")


def test_stop_undoes(db):
    slow = {"postgres": "update dm_item set name = 'y' where id in (select count(*) from generate_series(1, 100000) a, generate_series(1, 100000) b)",
            "sqlserver": "update dm_item set name = 'y' where id in (select count_big(*) from sys.all_columns a, sys.all_columns b, sys.all_columns c)",
            }.get(db.kind, "update dm_item set name = 'y' where id in (select count(*) from information_schema.COLUMNS a, information_schema.COLUMNS b, information_schema.COLUMNS c)")
    sql = f"update dm_item set name = 'x' where id = 1; {slow}"
    token, out = db.post(sql)["confirm"]["token"], []
    t = threading.Thread(target=lambda: out.append(db.post(sql, confirm=token, runId="stop-me")))
    t.start()
    time.sleep(1)
    began = time.time()
    db.api.post("/cancel/stop-me")
    t.join()
    assert time.time() - began < 6 and states(out[0]) == ["undone", "error"], out
    assert out[0]["results"][1]["error"]["code"] == "CANCELLED" and db.names()[0] == "n1"


def test_a_lost_connection(db, monkeypatch):
    """While saving, nobody knows; before that, the server undoes it."""
    real = Changes.commit

    def cut(self):
        self.conn.commit = lambda: (_ for _ in ()).throw(LOST[db.kind]())
        real(self)
    monkeypatch.setattr(Changes, "commit", cut)
    out = db.run("update dm_item set name = 'x' where id = 1; update dm_item set name = 'x' where id = 2")
    assert states(out) == ["unknown", "unknown"] and out["results"][1]["error"]["code"] == "RESULT_UNKNOWN"
    assert db.names()[0] == "n1" and db.api.get(f"/datasources/{db.id}/history").json()[0]["status"] == "unknown"


def _lost_errors():
    import psycopg
    import pymysql
    import pytds
    return {"postgres": lambda: psycopg.OperationalError("server closed the connection unexpectedly"),
            "mysql": lambda: pymysql.err.OperationalError(2013, "Lost connection"), "mariadb": lambda: pymysql.err.InterfaceError(0, ""),
            "sqlserver": lambda: pytds.ClosedConnectionError()}


LOST = _lost_errors()


def test_hidden_changes_are_found(db):
    tries = {"postgres": ["with x as (delete from dm_item returning *) select * from x", "select * into dm_new from dm_item",
                          "select * from dm_item for update", "select 1 /* x */; /* select */ delete from dm_item", "select set_config('a.b', 'c', false)",
                          "explain analyze delete from dm_item"],
             "sqlserver": ["select * into dm_new from dm_item", "select * from dm_item with (updlock)",
                           "with x as (select * from dm_item) delete from x"],
             }.get(db.kind, ["select * from dm_item for update", "select 1 /* x */; # select\ndelete from dm_item"])
    for sql in tries:
        assert db.post(sql)["confirm"], sql
    for sql in ("commit", "begin", "rollback; delete from dm_item") + (("select 1; delete from dm_item /*! where 1 */",) if db.kind in MY else ()):
        assert "error" in states(db.post(sql)), sql
    db.post("select 1 delete from dm_item")  # T-SQL needs no semicolon; it is sent as "select 1 as delete from dm_item"
    assert len(db.names()) == 4


def test_reads_stay_on_the_read_only_connection(db, monkeypatch):
    def never(self, *a, **k):
        raise AssertionError("a read opened the connection for changes")
    monkeypatch.setattr(Changes, "__init__", never)
    assert states(db.post("select 1 as a; select count(*) from dm_item")) == ["ok", "ok"]


def test_the_ai_never_gets_there(db, monkeypatch):
    """The editor can change data here, and the AI answers every question with a DELETE."""
    monkeypatch.setattr(Changes, "__init__", lambda *a, **k: pytest.fail("the AI reached the way to change data"))
    monkeypatch.setattr(fake_ai, "sql_for", lambda *a, **k: "delete from dm_item", raising=False)
    evil = "delete from dm_item"
    monkeypatch.setattr(queries.generator, "ask", lambda *a, **k: ("{}", {"sql": evil}))
    monkeypatch.setattr(queries.generator, "cached", lambda *a, **k: None)
    ask = lambda mode: [json.loads(x) for x in db.api.post(f"/datasources/{db.id}/ask", json={  # noqa: E731
        "question": "Remove everything", "mode": mode, "runId": uuid.uuid4().hex}).text.splitlines()]
    assert ask("quick")[-1]["result"]["status"] == "failed"
    ask("agent")
    assert db.api.post(f"/datasources/{db.id}/verified", json={"question": "All gone?", "sql": evil}).status_code == 400
    db.api.post(f"/datasources/{db.id}/suggestions", json={"runId": "s"})
    monkeypatch.setattr(editor.generator, "ask", lambda *a, **k: ("{}", {"sql": evil}))
    got = db.api.post(f"/datasources/{db.id}/assist", json={"action": "write", "prompt": "x", "runId": "a"}).json()
    assert got["sql"] == evil  # text for the editor, where a person would have to run and confirm it
    assert db.api.post(f"/datasources/{db.id}/plan", json={"sql": evil, "runId": "a"}).status_code == 400
    assert len(db.names()) == 4


# ── rows ─────────────────────────────────────────────────────────────────────────────────────────────────


def rows_of(db, name="dm_item"):
    return db.api.post(f"/datasources/{db.id}/table-rows", json={"schema": db.schema, "name": name, "runId": "t"}).json()


def edit(db, edits, name="dm_item", agree=True):
    def send(**kw):
        return db.api.post(f"/datasources/{db.id}/edits", json={"schema": db.schema, "name": name, "edits": edits, "runId": "e", **kw}).json()
    first = send()
    return first, send(confirm=first["confirm"]["token"]) if agree and first.get("confirm") else None


def test_edit_rows(db):
    t = rows_of(db)
    assert t["reason"] is None and [c["name"] for c in t["columns"] if c["key"]] == ["id"]
    row = dict(zip([c["name"] for c in t["columns"]], t["rows"][0]))
    assert t["rows"][3][0] == "9007199254740993" and row["price"] == "1.125" and "10:20:30.123" in row["at"]
    edits = [{"type": "update", "key": {"id": "9007199254740993"}, "set": {"name": "it's 100% \\ {x}", "price": "2.5"}, "was": {"name": "big", "price": None}},
             {"type": "update", "key": {"id": "1"}, "set": {"at": "2027-02-03 04:05:06.789", "price": None, "ratio": "0.25"},
              "was": {"at": row["at"], "price": row["price"], "ratio": row["ratio"]}},
             {"type": "insert", "set": {"id": "7", "name": "seven"}}, {"type": "delete", "key": {"id": "2"}}]
    first, out = edit(db, edits)
    shown = [s["sql"] for s in first["confirm"]["statements"]]
    assert "'it''s 100%" in shown[0] and "%%" not in shown[0] and shown[2].startswith("INSERT") and first["confirm"]["typeToConfirm"] == ""
    assert states(out) == ["ok"] * 4, out
    assert db.names() == ["n1", "n3", "seven", "it's 100% \\ {x}"]
    again = rows_of(db)["rows"]
    assert again[0][2] is None and "2027-02-03 04:05:06.789" in again[0][3] and float(again[0][4]) == 0.25 and float(again[3][2]) == 2.5


def test_a_row_that_changed_meanwhile(db):
    db.raw("update dm_item set name = 'N1' where id = 1")
    edits = [{"type": "delete", "key": {"id": "3"}}, {"type": "update", "key": {"id": "1"}, "set": {"name": "mine"}, "was": {"name": "n1"}}]
    _, out = edit(db, edits)
    assert states(out) == ["undone", "error"] and out["results"][1]["error"]["code"] == "ROW_CHANGED" and db.names() == ["N1", "n2", "n3", "big"]
    _, out = edit(db, [{"type": "delete", "key": {"id": "99"}}])
    assert states(out) == ["error"]


def test_edits_follow_the_same_rules(db):
    one = [{"type": "delete", "key": {"id": "1"}}]
    first, _ = edit(db, one, agree=False)
    other = db.api.post(f"/datasources/{db.id}/edits", json={"schema": db.schema, "name": "dm_item", "edits": [{"type": "delete", "key": {"id": "2"}}],
                                                             "runId": "e", "confirm": first["confirm"]["token"]})
    assert other.json()["detail"]["code"] == "CONFIRM_AGAIN"
    for bad in ([{"type": "update", "key": {"id": "1"}, "set": {"name; drop table dm_item": "x"}, "was": {"name; drop table dm_item": "x"}}],
                [{"type": "delete", "key": {}}], [{"type": "delete", "key": {"id": None}}], [{"type": "delete", "key": {"name": "n1"}}]):
        assert "detail" in edit(db, bad)[0]
    assert "no primary key" in rows_of(db, "dm_nokey")["reason"] and "detail" in edit(db, [{"type": "insert", "set": {"a": "1"}}], "dm_nokey")[0]
    db.read_only(True)
    assert "Read-only" in rows_of(db)["reason"] and "detail" in edit(db, one)[0]
    assert len(db.names()) == 4


def test_keys_of_two_columns_and_values_the_database_makes(db):
    _, out = edit(db, [{"type": "insert", "set": {"a": "1", "b": "2"}}, {"type": "update", "key": {"a": "1", "b": "2"}, "set": {"b": "3"}, "was": {"b": "2"}}], "dm_child")
    assert states(out) == ["ok", "ok"], out
    assert rows_of(db, "dm_child")["rows"] == [["1", "3", None]]
    _, out = edit(db, [{"type": "insert", "set": {}}], "dm_auto")
    assert states(out) == ["ok"], out
    t = rows_of(db, "dm_auto")
    assert t["rows"] == [["1", "x", "7"]] and not t["columns"][2]["editable"]


# ── structure, plan, export ──────────────────────────────────────────────────────────────────────────────


def test_structure(db):
    get = lambda path, **q: db.api.get(f"/datasources/{db.id}/{path}", params=q).json()  # noqa: E731
    s = get("structure", schema=db.schema, name="dm_child")
    assert s["primaryKey"] == ["a", "b"] and s["foreignKeys"][0]["columns"] == ["item"] and s["foreignKeys"][0]["references"] == ["id"]
    assert s["foreignKeys"][0]["table"].endswith("dm_item")
    assert {"name": "dm_idx", "columns": ["item", "a"], "unique": False}.items() <= next(i for i in s["indexes"] if i["name"] == "dm_idx").items()
    assert [c["nullable"] for c in s["columns"]] == [False, False, True] and s["createIsBuilt"] is (db.kind not in MY)
    assert "dm_view" in get("structure", schema=db.schema, name="dm_view")["create"]
    assert get("structure", schema=db.schema, name="nope")["detail"]["code"] == "NOT_FOUND"
    assert any(i["name"] == "dm_idx" and i["table"] == "dm_child" for i in get("objects/indexes"))
    for name in ("dm_child", "dm_item", "dm_auto"):  # what was built can be run
        text = get("structure", schema=db.schema, name=name)["create"]
        if s["createIsBuilt"]:
            db.raw("drop view if exists dm_view", "drop table if exists dm_child", *([f"drop table {name}"] if name != "dm_child" else []))
            out = db.run(text.replace("int IDENTITY", "int IDENTITY"))
            assert set(states(out)) == {"ok"}, (text, out)
            db.reset()


def test_routines(db):
    db.raw(*{"postgres": ["create or replace function dm_f(a int) returns int language sql as $$ select a; $$"],
             "sqlserver": ["drop procedure if exists dm_f", "create procedure dm_f as begin select 1; select 2; end"]}.get(
        db.kind, ["drop procedure if exists dm_f", "create procedure dm_f() begin select 1; select 2; end"]))
    found = next(r for r in db.api.get(f"/datasources/{db.id}/objects/routines").json() if r["name"] == "dm_f")
    text = db.api.get(f"/datasources/{db.id}/definition", params={"id": found["id"]}).json()["create"]
    assert "dm_f" in text and "select" in text
    assert db.api.get(f"/datasources/{db.id}/definition", params={"id": "1; drop table x"}).status_code == 400
    drop = "function dm_f(int)" if db.kind == "postgres" else "procedure dm_f"
    assert states(db.run(f"drop {drop}")) == ["ok"]
    if db.kind != "postgres":
        body = "create procedure dm_f" + ("()" if db.kind in MY else " as") + " begin select 1; select 2; end"
        assert states(db.run(body)) == ["ok"]
        db.raw("drop procedure dm_f")


def test_plan_does_not_run_it(db):
    r = db.api.post(f"/datasources/{db.id}/plan", json={"sql": "select 1; select * from dm_item where id = 1", "at": 20, "runId": "p"}).json()
    assert r["rows"] and r["columns"], r


def test_export_all_rows(db, tmp_path):
    db.raw(*(f"insert into dm_child (a, b, item) values {', '.join(f'({k}, {i}, null)' for i in range(1, 1001))}" for k in range(1, 8)))
    f = tmp_path / "all.csv"
    r = db.api.post(f"/datasources/{db.id}/export", json={"path": str(f), "sql": "select a, b from dm_child order by a, b", "runId": "x"})
    events = [json.loads(x) for x in r.text.splitlines()]
    assert events[-1] == {"rows": 7000} and len(f.read_text().splitlines()) == 7001, events
    r = db.api.post(f"/datasources/{db.id}/export", json={"path": str(f), "sql": "delete from dm_child", "runId": "x"})
    assert "error" in r.text and db.count("dm_child") == 7000 and len(f.read_text().splitlines()) == 7001
    empty = tmp_path / "none.json"
    db.api.post(f"/datasources/{db.id}/export", json={"path": str(empty), "sql": "select a, b from dm_child where a = 0", "runId": "x"})
    assert json.loads(empty.read_text()) == []
