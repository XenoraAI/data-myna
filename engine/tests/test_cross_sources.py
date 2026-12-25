"""One question over several data sources: real files, DuckDB and HTTP, with an AI that says what the test tells it to.
The tests with a server use the addresses of test_editor_places.py."""
import json
import threading
import time
import uuid

import openpyxl
import pytest
import yaml
from fastapi.testclient import TestClient
from pymongo import MongoClient

import main
from adapters.files import FilesAdapter
from adapters.joined import Joined, key
from common import cancel, config
from domain.errors import ConnectionFailed
from domain.models import ConnectionConfig
from llm.client import LlmClient
from routers.app import cross, queries
from service import cross_service
from test_editor_places import URLS


class Script:
    """Plays its replies in order; what the app writes for the answer is not one of them."""
    parse_json = staticmethod(LlmClient.parse_json)

    def __init__(self):
        self.replies, self.seen = [], []

    def complete(self, tenant_id, messages, max_tokens=None, llm_config_id=None):
        self.seen.append(json.dumps(messages))
        if "using ONLY the query result" in messages[-1]["content"]:
            return "**Done**\nNext: And by city?"
        reply = self.replies.pop(0)
        return reply if isinstance(reply, str) else json.dumps(reply)


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.fixture
def ai(monkeypatch):
    script = Script()
    monkeypatch.setattr(cross.generator, "llm", script)
    return script


def files(api, tmp_path, name, csv, **settings):
    path = tmp_path / f"{name.lower()}.csv"
    path.write_text(csv)
    [t] = api.post("/files/preview", json={"path": str(path)}).json()
    item = {k: t[k] for k in ("path", "file", "sheet", "delimiter", "encoding", "table") if k in t}
    r = api.post("/datasources/files", json={"name": f"{name} {uuid.uuid4().hex[:6]}", "items": [item], "enrich": False, "settings": settings})
    assert r.status_code == 201, r.text
    return r.json()["id"]


CRM = "customer_no,city,mail\n1,Oslo,A@x.no\n2,Rome,b@x.it\n3,Paris,c@x.fr\n4,Bonn,d@x.de\n"
SHOP = 'client,amount,buyer\n"1 ",10,a@x.no\n"2",20,B@x.it \n"2",5,b@x.it\n"9",99,z@x.z\n'


@pytest.fixture
def two(api, tmp_path):
    a, b = files(api, tmp_path, "Crm", CRM), files(api, tmp_path, "Shop", SHOP)
    yield a, b
    for i in (a, b):
        api.delete(f"/datasources/{i}")


def names(ids):
    taken = set()
    return [cross._source("local", i, taken).table for i in ids]


def plan(ids, left="crm.customer_no", right="shop.client", **change):
    a, b = names(ids)
    lk, rk = left.split(".")[1], right.split(".")[1]
    return {"queries": {a: f"select {lk}, city from crm", b: f"select {rk}, sum(amount) as total from shop group by 1"},
            "matches": [{"left": a, "left_column": left, "left_key": lk, "right": b, "right_column": right, "right_key": rk}],
            "sql": f"select c.city, s.total from {a} c join {b} s on c.match_1 = s.match_1 order by 2 desc", "explanation": "x", "assumptions": [], **change}


def ask(api, ids, **body):
    r = api.post(f"/datasources/{ids[0]}/ask", json={"question": "Sales by city", "others": list(ids[1:]), "runId": uuid.uuid4().hex, **body})
    return json.loads(r.text.splitlines()[-1])


def confirm(api, ids, left="crm.customer_no", right="shop.client"):
    r = api.post("/matches", json={"left": {"source": ids[0], "column": left}, "right": {"source": ids[1], "column": right}})
    assert r.status_code == 204, r.text


def test_a_new_match_is_confirmed_once_then_remembered(api, ai, two):
    ai.replies = [plan(two)]
    before = len(api.get(f"/datasources/{two[0]}/history").json())
    out = ask(api, two)["result"]
    assert out["status"] == "match_needed" and "rows" not in out
    assert len(api.get(f"/datasources/{two[0]}/history").json()) == before  # nothing was read
    [m] = out["matches"]
    assert (m["left"]["column"], m["right"]["column"]) == ("crm.customer_no", "shop.client") and "crm.mail" in out["columnsOf"][two[0]]
    assert api.post("/matches", json={"left": m["left"], "right": {**m["right"], "column": "shop.nope"}}).status_code == 400
    assert api.post("/matches", json={"left": m["left"], "right": m["left"]}).status_code == 400
    confirm(api, two)
    ai.replies = [plan(two)]
    out = ask(api, two)["result"]
    assert out["status"] == "ok" and out["rows"] == [["Rome", 25], ["Oslo", 10]], out
    assert out["answer"] == "**Done**" and out["followUps"] == ["And by city?"]
    [m] = out["matched"]
    side = {m[s]["source"]: (m[s]["columns"], m[s]["total"]) for s in ("left", "right")}
    assert m["found"] == 2 and side == {two[0]: (["crm.customer_no"], 4), two[1]: (["shop.client"], 3)}
    assert [(p["id"], p["rowCount"], p["cut"]) for p in out["sources"]] == [(two[0], 4, False), (two[1], 3, False)]
    # Each query is in the history of its own source, and can be run again there.
    for p in out["sources"]:
        assert api.get(f"/datasources/{p['id']}/history").json()[0]["sql"] == p["sql"]
        assert api.post(f"/datasources/{p['id']}/run", json={"sql": p["sql"], "runId": "r"}).json()["results"][0]["rowCount"] == p["rowCount"]
    # It shows for both sources, can be removed from either side, and is asked for again.
    [seen] = api.get(f"/datasources/{two[1]}/matches").json()
    assert seen["left"]["source"] == two[1] and seen["right"]["column"] == "crm.customer_no"
    assert api.post("/matches/remove", json=seen).status_code == 204 and api.get(f"/datasources/{two[0]}/matches").json() == []
    ai.replies = [plan(two)]
    assert ask(api, two)["result"]["status"] == "match_needed"


def test_a_removed_source_takes_its_matches_along(api, ai, tmp_path, two):
    other = files(api, tmp_path, "Old", SHOP)
    confirm(api, (two[0], other), right="old.client")
    api.delete(f"/datasources/{other}")
    assert api.get(f"/datasources/{two[0]}/matches").json() == []
    assert ask(api, (two[0], other))["code"] == "SOURCE_GONE"


@pytest.mark.parametrize("change, why", [
    ({"q": "delete from shop where client = '1'"}, "SELECT"),
    ({"q": "select client, amount as total from shop; drop table shop"}, "one SQL statement"),
    ({"q": "select client, 1 as total from read_csv('/etc/passwd')"}, "disallowed table"),
    ({"q": "select client, 1 as total from crm"}, "disallowed table"),
    ({"sql": "insert into {a} select * from {a} where match_1 = ''"}, "SELECT"),
    ({"sql": "select match_1 from read_text('/etc/passwd')"}, "disallowed table"),
    ({"sql": "select match_1 from '/etc/passwd'"}, "disallowed table"),
    ({"sql": "select match_1 from information_schema.tables"}, "disallowed table"),
    ({"sql": "select match_1 from duckdb_settings()"}, "disallowed table"),
    ({"sql": "select * from {a}, {b}"}, "match_1"),
    ({"sql": 5}, "as text"),
    ({"queries": {"nobody": "select 1"}}, "query for one or more"),
    ({"queries": "x"}, "query for one or more"),
    ({"matches": [{"left": "x"}]}, "Every match needs"),
])
def test_a_plan_that_breaks_the_rules_never_runs(api, ai, two, monkeypatch, change, why):
    confirm(api, two)
    ran = []
    real = FilesAdapter.run_readonly
    monkeypatch.setattr(FilesAdapter, "run_readonly", lambda self, q, *a, **k: ran.append(q) or real(self, q, *a, **k))
    a, b = names(two)
    bad = plan(two)
    if "q" in change:
        bad["queries"][b] = change["q"]
    else:
        bad |= {k: v.format(a=a, b=b) if k == "sql" and isinstance(v, str) else v for k, v in change.items()}
    ai.replies = [bad] * config.SQL_MAX_ATTEMPTS
    out = ask(api, two)["result"]
    assert out["status"] == "failed" and why.lower() in out["error"].lower() and ran == [], out


def test_a_broken_plan_is_repaired_and_rows_are_not_read_twice(api, ai, two, monkeypatch):
    confirm(api, two)
    reads = []
    real = FilesAdapter.run_readonly
    monkeypatch.setattr(FilesAdapter, "run_readonly", lambda self, q, *a, **k: (type(self) is FilesAdapter and reads.append(q)) or real(self, q, *a, **k))
    ai.replies = [plan(two, sql=plan(two)["sql"].replace("s.total", "cast(c.city as integer)")), plan(two)]
    out = ask(api, two)["result"]
    assert out["status"] == "ok" and len(out["attempts"]) == 2 and len(reads) == 2
    assert not any(city in ai.seen[1] for city in ("Oslo", "Rome", "Paris", "Bonn"))  # the error does not carry a value to the AI


def test_nothing_reaches_past_the_memory_database():
    j = Joined()
    try:
        j.load("t", ["a"], [[1]], {})
        for sql in ("select * from read_csv('/etc/passwd', columns={'a': 'varchar'})", "select * from read_text('/etc/hosts')", "copy t to '/tmp/dm_leak.csv'",
                    "attach '/tmp/dm_leak.db'", "install httpfs", "load httpfs", "set enable_external_access = true", "set memory_limit = '90GB'",
                    "set temp_directory = '/tmp'", "select * from 'https://example.com/a.csv'"):
            with pytest.raises(Exception):
                j.conn.execute(sql).fetchall()
        with pytest.raises(Exception):  # FilesAdapter reads in a read-only transaction here too
            j.run_readonly("insert into t values (2)", 5)
        assert j.run_readonly("select count(*) as n from t", 5)["rows"] == [[1]]
    finally:
        j.close()


def test_keys_match_whatever_their_type():
    same = [["7", 7, 7.0, " 7 ", "7.00"], ["2026-11-03", "2026-11-03 00:00:00", "2026-11-03T00:00:00Z", "2026-11-03 00:00:00+00:00"],
            ["12.5", 12.5, "12.50"], ["Straße", "STRASSE "], ["{6F9619FF-8B86-D011-B42D-00C04FC964FF}", "6f9619ff-8b86-d011-b42d-00c04fc964ff"],
            ["65A1b2c3d4e5f60718293a4b", "65a1b2c3d4e5f60718293a4b"]]
    for group in same:
        assert len({key(v) for v in group}) == 1, group
    assert len({key(v) for v in ("007", "7", "70", "2026-11-03 10:00:00", "2026-11-03", True)}) == 6
    assert key(None) is key("") is key("  ") is None and key(None, True) is key(" ", True) is None
    assert key("A@x.no", True) == key("a@X.no ", True) != key("a@x.no")


def test_a_personal_match_column_never_reaches_the_final_query(api, ai, two):
    text = api.get(f"/datasources/{two[0]}").json()["semanticYaml"]
    context = yaml.safe_load(text)
    context["tables"]["crm"]["columns"]["mail"] = {"pii": "mask"}
    assert api.patch(f"/datasources/{two[0]}", json={"semanticYaml": yaml.safe_dump(context)}).status_code == 200
    confirm(api, two, "crm.mail", "shop.buyer")
    p = plan(two, "crm.mail", "shop.buyer")
    ai.replies = [{**p, "sql": p["sql"].replace("c.city", "c.mail")}, p]
    out = ask(api, two)["result"]
    assert out["status"] == "ok" and out["matched"][0]["found"] == 2 and len(out["attempts"]) == 2
    a = names(two)[0]
    ai.replies = [{**p, "sql": p["sql"].replace("c.city", "c.match_1")}]
    assert "@" not in json.dumps(ask(api, two)["result"]["rows"]) and a


def many(two):
    a, b = names(two)
    p = plan(two)
    return {**p, "queries": {a: "select customer_no, city from crm union all select customer_no, city from crm", b: "select client, amount as total from shop"}}


def test_rows_counted_twice_are_repaired_or_warned_about(api, ai, two):
    confirm(api, two)
    ai.replies = [many(two), plan(two)]
    out = ask(api, two)["result"]
    assert out["warnings"] == [] and "more than once" in out["attempts"][0]["error"]
    ai.replies = [many(two), many(two)]
    out = ask(api, two)["result"]
    assert out["status"] == "ok" and "more than once" in out["warnings"][0] and "Tell the reader" in ai.seen[-1]


def test_sources_without_a_match(api, ai, two):
    a, b = names(two)
    cross_join = plan(two, matches=[], sql=f"select c.city, s.total from {a} c, {b} s")
    ai.replies = [cross_join, cross_join]
    assert "without a match" in ask(api, two)["result"]["warnings"][0]
    ai.replies = [plan(two, matches=[], sql=f"select 'a' as part, count(*) as n from {a} union all select 'b', count(*) from {b}")]
    out = ask(api, two)["result"]
    assert out["rows"] == [["a", 4], ["b", 3]] and out["warnings"] == [] and out["matched"] == []
    ai.replies = [plan(two, matches=[], queries={a: "select city from crm"}, sql=f"select count(*) as n from {a}")]  # one source is enough
    out = ask(api, two)["result"]
    assert out["rows"] == [[4]] and [p["id"] for p in out["sources"]] == [two[0]]


def test_no_match_and_few_matches(api, ai, two):
    confirm(api, two)
    b = names(two)[1]
    none = plan(two)
    none["queries"][b] = "select 'k' || client as client, sum(amount) as total from shop group by 1"
    ai.replies = [none, plan(two)]
    out = ask(api, two)["result"]
    assert "No match" in out["attempts"][0]["error"] and out["warnings"] == [] and out["rows"]
    few = plan(two)
    few["queries"][b] = "select case when client = '2' then '2' else 'k' || client end as client, sum(amount) as total from shop group by 1"
    ai.replies = [few]
    out = ask(api, two)["result"]
    assert "Few values matched: 1 of " in out["warnings"][0] and len(out["attempts"]) == 1


def test_a_source_that_is_too_large_is_cut_openly(api, ai, two, monkeypatch):
    confirm(api, two)
    monkeypatch.setattr(cross_service, "row_cap", lambda: 2)
    ai.replies = [plan(two), plan(two)]
    out = ask(api, two)["result"]
    assert "was cut" in out["attempts"][0]["error"] and len(out["warnings"]) >= 2
    assert all("totals may be incomplete" in w for w in out["warnings"][:2]) and [p["cut"] for p in out["sources"]] == [True, True]
    monkeypatch.setattr(cross_service, "row_cap", lambda: 1000)
    monkeypatch.setattr(cross_service, "MAX_CHARS", 10)
    ai.replies = [plan(two)] * 3
    out = ask(api, two)["result"]
    assert out["status"] == "failed" and "too large" in out["error"]


def test_the_row_limit_is_a_setting(api):
    assert api.get("/settings").json()["sourceRows"] == 100_000
    assert api.put("/settings/source-rows", json={"rows": 5}).status_code == 422
    assert api.put("/settings/source-rows", json={"rows": 25_000}).json()["sourceRows"] == 25_000 == cross_service.row_cap()
    api.put("/settings/source-rows", json={"rows": 100_000})


def test_many_rows_are_quick(monkeypatch):
    j = Joined()
    rows = [[i, f"name {i}", i / 7, None if i % 3 else True] for i in range(100_000)]
    t = time.perf_counter()
    for name in ("a", "b"):
        j.load(name, ["id", "name", "v", "ok"], rows, {"match_1": ("id", False)})
    m = j.matched("a", "b", ["match_1"])
    j.close()
    assert m == {"found": 100_000, "left": 100_000, "right": 100_000, "repeated": False} and time.perf_counter() - t < 15


def test_an_unreachable_source_is_named_and_nothing_is_answered(api, ai, two, monkeypatch):
    confirm(api, two)
    real = FilesAdapter.run_readonly

    def down(self, query, *a, **k):
        if "shop" in query and type(self) is FilesAdapter:
            raise ConnectionFailed("NETWORK_UNREACHABLE", "Could not reach the server.", "Check it.")
        return real(self, query, *a, **k)
    monkeypatch.setattr(FilesAdapter, "run_readonly", down)
    ai.replies = [plan(two)]
    out = ask(api, two)
    assert out["type"] == "error" and out["message"].startswith("Shop ") and "no answer" in out["hint"] and ai.replies == []


def test_stop_and_clean_up(api, ai, two, monkeypatch):
    confirm(api, two)
    made = []

    class Watched(Joined):
        def __init__(self):
            super().__init__()
            made.append(self)
    monkeypatch.setattr(cross_service, "Joined", Watched)
    a, _ = names(two)
    p = plan(two)
    ai.replies = [{**p, "sql": p["sql"].replace("select c.city, s.total", "select (select count(*) from range(1)) as n, c.city")}] * 3
    ask(api, two)  # fails or not, it must close
    slow = f"with recursive n(i) as (select 1 union all select i + 1 from n where i < 2000000000) select max(i) as m from n, {a} where match_1 is not null"
    ai.replies = [{**p, "sql": slow}] * 3
    run_id, box = uuid.uuid4().hex, {}
    t = threading.Thread(target=lambda: box.update(out=ask(api, two, runId=run_id)))
    t.start()
    while run_id not in cancel._runs or not cancel._runs[run_id].stop or not made:
        time.sleep(0.02)
    time.sleep(0.5)
    started = time.perf_counter()
    assert api.post(f"/cancel/{run_id}").json()["cancelled"]
    t.join(20)
    assert box["out"].get("code") == "CANCELLED" and time.perf_counter() - started < 10, box
    for j in made:
        with pytest.raises(Exception):
            j.conn.execute("select 1")


def test_what_cannot_be_asked(api, ai, two, monkeypatch):
    assert ask(api, two, mode="agent")["code"] == "UNSUPPORTED"
    assert ask(api, (two[0], two[0]))["code"] == "BAD_SOURCES"
    ai.replies = [{"clarification": "Which year?"}]
    assert ask(api, two)["result"]["status"] == "clarification_needed"


def test_the_ai_sees_descriptions_and_the_final_rows_only(api, ai, two):
    confirm(api, two)
    ai.replies = [plan(two)]
    ask(api, two)
    assert "Bonn" not in "".join(ai.seen) or "values:" in ai.seen[0]  # Bonn was fetched, but is not in the result
    assert "99" not in ai.seen[-1].split("Rows: ")[1]


def test_different_currencies_are_said(api, ai, tmp_path):
    ids = files(api, tmp_path, "Crm", CRM, currency="INR"), files(api, tmp_path, "Shop", SHOP, currency="USD")
    confirm(api, ids)
    ai.replies = [plan(ids)]
    out = ask(api, ids)["result"]
    assert out["currency"] is None and "different currencies" in out["warnings"][0]
    for i in ids:
        api.delete(f"/datasources/{i}")


def test_three_sources(api, ai, tmp_path, two):
    third = files(api, tmp_path, "Plan", "town,target\nROME,30\noslo,8\n")
    ids = (*two, third)
    confirm(api, two)
    confirm(api, (two[0], third), "crm.city", "plan.town")
    a, b, c = names(ids)
    p = plan(two)
    ai.replies = [{**p, "queries": {**p["queries"], c: "select town, target from plan"},
                   "matches": [*p["matches"], {"left": c, "left_column": "plan.town", "left_key": "town", "right": a, "right_column": "crm.city", "right_key": "city"}],
                   "sql": f"select c.city, s.total, p.target from {a} c join {b} s on c.match_1 = s.match_1 join {c} p on p.match_2 = c.match_2 order by 1"}]
    out = ask(api, ids)["result"]
    assert out["status"] == "ok" and out["rows"] == [["Oslo", 10, 8], ["Rome", 25, 30]] and len(out["matched"]) == 2 and out["warnings"] == [], out
    api.delete(f"/datasources/{third}")


def test_a_chat_keeps_its_sources_and_an_old_one_opens(api, two):
    old = [{"id": "1", "role": "user", "text": "Hello there"}]
    new = [{"id": "1", "role": "user", "text": "Sales by city", "others": [two[1]]}]
    for cid, messages in (("old", old), ("new", new)):
        assert api.put(f"/conversations/{cid}-x", json={"source": two[0], "title": "t", "messages": messages}).status_code == 200
        assert api.get(f"/conversations/{cid}-x").json()["messages"] == messages


# ── real servers ──────────────────────────────────────────────────────────

ORDERS = [(1, "Oslo", 100.5, "2026-10-03"), (2, "Rome", 50, "2026-10-09"), (2, "Rome", 25, "2026-11-02"), (3, "Paris", 7, "2026-11-30")]


def orders_on(api, kind):
    """A database with a table of orders on the throwaway server, as a data source. (id of the source, what removes it all)"""
    if not URLS[kind]:
        pytest.skip("address not set")
    a = queries.get_connection(kind, ConnectionConfig(mode="uri", uri=URLS[kind], ssl_mode="prefer"))

    def admin(sql, database=""):
        a.database = database
        conn = a.open(readonly=False)
        conn.rollback()
        if kind in ("mysql", "mariadb"):
            conn.autocommit(True)
        else:
            conn.autocommit = True
        a.user_cursor(conn).execute(sql)
        conn.close()
    admin("drop database if exists dm_cross")
    admin("create database dm_cross")
    admin("create table orders (client_id int, city varchar(20), amount decimal(10, 2), placed date)", "dm_cross")
    admin("insert into orders values " + ", ".join(map(str, ORDERS)), "dm_cross")
    c = {"mode": "uri", "uri": URLS[kind], "chosenDatabase": "dm_cross", "sslMode": "prefer"}
    schema = {"postgres": "public", "sqlserver": "dbo"}.get(kind, "dm_cross")
    r = api.post("/datasources", json={"name": f"Orders {kind}", "connector": kind, "connection": c, "tables": [f"{schema}.orders"]})
    assert r.status_code == 201, r.text

    def remove():
        api.delete(f"/datasources/{r.json()['id']}")
        if kind == "sqlserver":
            admin("alter database dm_cross set single_user with rollback immediate")
        admin("drop database dm_cross" + (" with (force)" if kind == "postgres" else ""))
    return r.json()["id"], remove


@pytest.mark.parametrize("kind, month", [("postgres", "to_char(placed, 'YYYY-MM')"), ("sqlserver", "format(placed, 'yyyy-MM')"), ("mysql", "date_format(placed, '%Y-%m')"), ("mariadb", "date_format(placed, '%Y-%m')")])
def test_a_server_with_an_excel_file(api, ai, tmp_path, kind, month):
    db_id, remove = orders_on(api, kind)
    try:
        wb = openpyxl.Workbook()
        for row in (["month", "town", "target"], ["2026-10", "OSLO", 90], ["2026-10", "Rome", 60], ["2026-11", "Rome ", 60], ["2026-11", "Bonn", 5]):
            wb.active.append(row)
        wb.save(tmp_path / "targets.xlsx")
        [t] = api.post("/files/preview", json={"path": str(tmp_path / "targets.xlsx")}).json()
        item = {k: t[k] for k in ("path", "file", "sheet", "delimiter", "encoding", "table") if k in t}
        xl = api.post("/datasources/files", json={"name": f"Targets {kind}", "items": [item], "enrich": False, "settings": {}}).json()["id"]
        ids = (db_id, xl)
        confirm(api, ids, "orders.placed", f"{t['table']}.month")
        confirm(api, ids, "orders.city", f"{t['table']}.town")
        a, b = names(ids)
        good = {"queries": {a: f"select {month} as month, city, sum(amount) as sales from orders group by {month}, city", b: f"select month, town, target from {t['table']}"},
                "matches": [{"left": a, "left_column": "orders.placed", "left_key": "month", "right": b, "right_column": f"{t['table']}.month", "right_key": "month"},
                            {"left": a, "left_column": "orders.city", "left_key": "city", "right": b, "right_column": f"{t['table']}.town", "right_key": "town"}],
                "sql": f"select t.month, trim(t.town) as town, coalesce(o.sales, 0) as sales, t.target from {b} t left join {a} o on o.match_1 = t.match_1 and o.match_2 = t.match_2 order by 1, 2"}
        for write in ("delete from orders where placed is null or city = ''", "select placed, city into copied from orders"):
            ai.replies = [{**good, "queries": {**good["queries"], a: write}}, good]
            out = ask(api, ids)["result"]
            assert out["status"] == "ok" and len(out["attempts"]) == 2, out
        assert out["rows"] == [["2026-10", "OSLO", 100.5, 90], ["2026-10", "Rome", 50, 60], ["2026-11", "Bonn", 0, 5], ["2026-11", "Rome", 25, 60]]
        [m] = out["matched"]
        assert m["found"] == 3 and {m["left"]["total"], m["right"]["total"]} == {4} and out["warnings"] == []
        assert api.post(f"/datasources/{db_id}/run", json={"sql": "select count(*) as n from orders", "runId": "n"}).json()["results"][0]["rows"] == [[4]]
        api.delete(f"/datasources/{xl}")
    finally:
        remove()


def test_postgres_with_mongodb(api, ai):
    if not URLS["mongodb"]:
        pytest.skip("address not set")
    db_id, remove = orders_on(api, "postgres")
    with MongoClient(URLS["mongodb"]) as client:
        try:
            client.dm_cross.tickets.insert_many([{"client": "2", "state": "open"}, {"client": "2", "state": "open"}, {"client": 3, "state": "open"}, {"client": 1, "state": "done"}])
            c = {"mode": "uri", "uri": URLS["mongodb"], "chosenDatabase": "dm_cross", "sslMode": "disable"}
            r = api.post("/datasources", json={"name": "Tickets", "connector": "mongodb", "connection": c, "tables": ["dm_cross.tickets"]})
            assert r.status_code == 201, r.text
            ids = (db_id, r.json()["id"])
            confirm(api, ids, "orders.client_id", "tickets.client")
            a, b = names(ids)
            pipeline = [{"$match": {"state": "open"}}, {"$group": {"_id": "$client", "n": {"$sum": 1}}}, {"$project": {"_id": 0, "client": "$_id", "n": 1}}]
            good = {"queries": {a: "select client_id, city, sum(amount) as sales from orders group by 1, 2", b: {"collection": "tickets", "pipeline": pipeline}},
                    "matches": [{"left": a, "left_column": "orders.client_id", "left_key": "client_id", "right": b, "right_column": "tickets.client", "right_key": "client"}],
                    "sql": f"select o.city, t.n, o.sales from {a} o join {b} t on o.match_1 = t.match_1 order by 1"}
            for q in ({"collection": "tickets", "pipeline": [{"$project": {"client": 1}}, {"$out": "stolen"}]}, {"collection": "client", "pipeline": []}):
                ai.replies = [{**good, "queries": {**good["queries"], b: q}}, good]
                out = ask(api, ids)["result"]
                assert out["status"] == "ok" and len(out["attempts"]) == 2, out
            assert out["rows"] == [["Paris", 1, 7], ["Rome", 2, 75]] and client.dm_cross.list_collection_names() == ["tickets"]
            assert out["matched"][0]["found"] == 2 and json.loads(out["sources"][1]["sql"])["collection"] == "tickets"
            api.delete(f"/datasources/{ids[1]}")
        finally:
            client.drop_database("dm_cross")
            remove()


# ── personal data (security/personal.py) ──────────────────────────────────

@pytest.mark.parametrize("level", [None, "mask", "exclude"])
def test_personal_columns_in_a_combined_question(api, ai, tmp_path, level):
    """Matched by a masked e-mail address, with every way to bring it into the answer."""
    ids = files(api, tmp_path, "Crm", CRM), files(api, tmp_path, "Shop", SHOP)
    try:
        for i, table, column in ((ids[0], "crm", "mail"), (ids[1], "shop", "buyer")):
            cat = yaml.safe_load(api.get(f"/datasources/{i}").json()["semanticYaml"])
            cat["tables"][table]["columns"][column] = {"pii": level} if level else {}
            assert api.patch(f"/datasources/{i}", json={"semanticYaml": yaml.safe_dump(cat)}).status_code == 200
        a, b = names(ids)
        queries = {a: "select mail, city, upper(mail) as up from crm", b: "select buyer, sum(amount) as total from shop group by 1"}
        if level != "exclude":
            confirm(api, ids, "crm.mail", "shop.buyer")
        finals = [f"select c.city, s.total from {a} c join {b} s on c.match_1 = s.match_1 order by 2 desc", f"select c.*, s.* from {a} c join {b} s on c.match_1 = s.match_1",
                  f"select c.up as city, s.match_1 as m from {a} c join {b} s on c.match_1 = s.match_1", f"select to_json(c) as j from {a} c", f"select string_agg(mail, ',') as x from {a}"]
        for sql in finals:
            ai.seen.clear()
            ai.replies = [{**plan(ids, "crm.mail", "shop.buyer"), "queries": queries, "sql": sql}] * 3
            out = ask(api, ids)
            told = json.dumps([out, ai.seen, api.get(f"/datasources/{ids[0]}/history").json()]).lower()
            if not level:  # like any other column
                assert " join " not in sql or out["result"]["status"] == "ok" and "***" not in told and (sql == finals[0] or "a@x.no" in told), out
                continue
            assert not any(v in told for v in ("a@x.no", "b@x.it", "c@x.fr", "d@x.de", "z@x.z")), sql
            if level == "exclude":
                assert "mail" not in ai.seen[0].split("Sales by city")[0].lower().replace("e-mail", "") and out.get("result", {}).get("status") != "ok"
            elif sql == finals[0]:  # the match works on the real values
                assert out["result"]["rows"] == [["Rome", 20], ["Oslo", 10], ["Rome", 5]], out
    finally:
        for i in ids:
            api.delete(f"/datasources/{i}")
