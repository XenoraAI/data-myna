"""Which schemas (MongoDB: databases) a question may use: the person chooses them, and the engine holds to it on every way to
the AI. Whole questions on throwaway servers: PG_TEST_URL, MSSQL_TEST_URL and MONGO_TEST_URL."""
import json
import uuid
from urllib.parse import unquote, urlsplit
from urllib.parse import urlparse

import psycopg
import pymongo
import pytds
import pytest
import yaml
from fastapi.testclient import TestClient
from test_agent_service import ToolLLM
from test_cross_sources import Script
from test_editor_places import URLS

import main
from routers.app import agent, editor, queries
from security import sql_guard
from semantic import catalog

TABLES = """create table {a}.customers (id int primary key, name varchar(50));
create table {b}.orders (id int primary key, customer_id int references {a}.customers(id), amount int);
insert into {a}.customers values (1, 'Asha'), (2, 'Ben');
insert into {b}.orders values (1, 1, 10), (2, 1, 20), (3, 2, 5)"""
JOIN = "select c.name, sum(o.amount) as total from dmq_sales.orders o join {c} c on c.id = o.customer_id group by c.name order by 2 desc"


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.fixture
def ai(monkeypatch):
    script = Script()
    monkeypatch.setattr(queries.generator, "llm", script)
    monkeypatch.setattr(editor.generator, "llm", script)
    monkeypatch.setattr(editor, "llm", script)
    return script


def sql_admin(*sqls):
    with psycopg.connect(URLS["postgres"], autocommit=True) as c:
        for s in sqls:
            c.execute(s)


def make(api, connector, connection, tables):
    r = api.post("/datasources", json={"name": f"{connector} {uuid.uuid4().hex[:6]}", "connector": connector, "connection": connection, "tables": tables})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def pg_place(database="dmq_shop"):
    return {"mode": "uri", "uri": URLS["postgres"].rpartition("/")[0] + "/" + database, "sslMode": "prefer"}


TENANTS = ("dmq_a", "dmq_b", "dmq_c")
PG = ["public.customers", "dmq_sales.orders", *(f"{t}.customers" for t in TENANTS)]


@pytest.fixture
def pg(api):
    if not URLS["postgres"]:
        pytest.skip("address not set")
    sql_admin("drop database if exists dmq_shop with (force)", "create database dmq_shop")
    with psycopg.connect(pg_place()["uri"], autocommit=True) as c:
        c.execute("create schema dmq_sales; create schema dmq_hr; create table dmq_hr.pay (id int primary key, salary int)")
        c.execute(TABLES.format(a="public", b="dmq_sales"))
        for t in TENANTS:
            c.execute(f"create schema {t}; create table {t}.customers (id int primary key, name varchar(50)); insert into {t}.customers values (1, 'only {t}')")
    i = make(api, "postgres", pg_place(), PG)
    yield i
    api.delete(f"/datasources/{i}")
    sql_admin("drop database if exists dmq_shop with (force)")


def reply(sql, **more):
    return {"sql": sql, "explanation": "x", "assumptions": [], **more}


def ask(api, ds, schemas=None, **body):
    r = api.post(f"/datasources/{ds}/ask", json={"question": "Total by customer", "runId": uuid.uuid4().hex, **({"schemas": {ds: schemas}} if schemas else {}), **body})
    out = json.loads(r.text.splitlines()[-1])
    return out.get("result") or out


def tell(api, ds, change):
    cat = yaml.safe_load(api.get(f"/datasources/{ds}").json()["semanticYaml"])
    change(cat)
    r = api.patch(f"/datasources/{ds}", json={"semanticYaml": yaml.safe_dump(cat)})
    assert r.status_code == 200, r.text


def test_nothing_goes_to_the_ai_before_the_person_chose(api, ai, pg, monkeypatch):
    tools = ToolLLM([])
    monkeypatch.setattr(agent, "llm", tools)
    for body in ({}, {"mode": "agent"}, {"question": "Predict orders for the next 3 months"}):
        out = ask(api, pg, **body)
        assert out["code"] == "CHOOSE_SCHEMAS" and "Nothing was sent" in out["hint"], out
    for path, body in (("suggestions", {}), ("assist", {"action": "write", "prompt": "x"}), ("assist", {"action": "fix", "sql": "select 1 from nope.x"}),
                       ("assist", {"action": "fix", "sql": "select ((("})):
        r = api.post(f"/datasources/{pg}/{path}", json={"runId": "r", **body})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "CHOOSE_SCHEMAS", r.text
    assert ai.seen == [] and tools.calls == []
    assert {s["name"]: s["tables"] for s in api.get(f"/datasources/{pg}").json()["schemas"]} == {"public": 1, "dmq_sales": 1, **dict.fromkeys(TENANTS, 1)}


def test_one_question_joins_two_schemas(api, ai, pg):
    ai.replies = [reply(JOIN.format(c="customers"))]
    out = ask(api, pg, ["public", "dmq_sales"])
    assert out["status"] == "ok" and out["rows"] == [["Asha", 30], ["Ben", 5]] and out["used"] == ["dmq_sales", "public"]
    assert "JOIN customers.id" in ai.seen[0] and "dmq_a" not in ai.seen[0]  # the link across them, and nothing of the others


def test_a_table_of_a_schema_that_was_not_chosen_is_refused(api, ai, pg):
    ai.replies = [reply(JOIN.format(c="customers")), reply("select sum(amount) as total from dmq_sales.orders")]
    out = ask(api, pg, ["dmq_sales"])
    assert out["rows"] == [[35]] and out["used"] == ["dmq_sales"]
    assert "disallowed table: customers" in out["attempts"][0]["error"] and "JOIN customers" not in ai.seen[0] and "Asha" not in "".join(ai.seen)


def test_the_same_table_in_three_schemas(api, ai, pg):
    ai.replies = [reply("select name from dmq_b.customers"), reply(" union all ".join(f"select name from {t}.customers" for t in TENANTS) + " order by 1")]
    assert ask(api, pg, ["dmq_b"])["rows"] == [["only dmq_b"]]
    out = ask(api, pg, list(TENANTS))
    assert len(out["rows"]) == 3 and out["used"] == list(TENANTS)


def test_a_choice_changed_in_the_middle_of_a_chat(api, ai, pg):
    history = [{"question": "Who?", "sql": "select name from customers"}]
    ai.replies = [reply("select sum(amount) from dmq_sales.orders"), reply("select name from customers order by 1")]
    ask(api, pg, ["dmq_sales"], history=history)
    assert "select name from customers" not in ai.seen[0]  # that query would mislead now
    out = ask(api, pg, ["public"], question="And who?", history=history)
    assert out["used"] == ["public"] and "select name from customers" in ai.seen[2]


def test_measures_rules_and_verified_questions_follow_the_choice(api, ai, pg):
    def change(cat):
        cat["metrics"] = {"sold": {"sql": "sum(amount)", "tables": ["dmq_sales.orders"]}, "people": {"sql": "count(*)", "tables": ["customers"]}}
        cat["rules"] = ["Orders count when paid", "A customer_id never changes", "Always round"]
        cat["verified_queries"] = [{"question": "All sold?", "sql": "select sum(amount) from dmq_sales.orders"}, {"question": "All people?", "sql": "select count(*) from customers"}]
    tell(api, pg, change)
    ai.replies = [reply("select count(*) from customers")]
    ask(api, pg, ["public"])
    seen = ai.seen[0]
    assert "metric people" in seen and "metric sold" not in seen and "Always round" in seen and "Orders count when paid" not in seen
    assert "All people?" in seen and "All sold?" not in seen
    starters = lambda **p: json.dumps(api.get(f"/datasources/{pg}/suggestions", params=p).json())  # noqa: E731
    assert "All sold?" in starters() and "All sold?" not in starters(schemas=["public"]) and "All people?" in starters(schemas=["public"])
    ai.replies = [{"topics": [{"name": "People", "questions": ["Who is new?"]}]}]
    out = api.post(f"/datasources/{pg}/suggestions", json={"runId": "s", "schemas": ["public"]})
    assert "Who is new?" in out.text and "dmq_sales" not in ai.seen[-1]
    assert "Who is new?" not in starters(schemas=["dmq_sales"])


def test_investigate_and_predict_hold_to_the_choice(api, pg, monkeypatch):
    def play(schemas, question, turns):
        llm = ToolLLM(turns)
        monkeypatch.setattr(agent, "llm", llm)
        return ask(api, pg, schemas, question=question, mode="agent"), json.dumps(llm.calls, default=str)
    find, bad, good = ("find_values", {"text": "Asha"}), ("run_sql", {"sql": "select name from customers", "purpose": "x"}), "select sum(amount) as total from dmq_sales.orders"
    end = ("final_answer", {"answer": "35", "sql": good, "assumptions": []})
    out, seen = play(["public", "dmq_sales"], "Why?", [[find], [("run_sql", {"sql": good, "purpose": "x"})], [end]])
    assert out["steps"][0]["summary"].startswith("customers.name") and out["used"] == ["dmq_sales"]
    # what it had looked up for the other choice is not used here
    out, seen = play(["dmq_sales"], "Why?", [[find], [bad], [("run_sql", {"sql": good, "purpose": "x"})], [end]])
    assert out["steps"][0]["summary"] == "no matches" and "disallowed" in out["steps"][1]["error"] and out["used"] == ["dmq_sales"] and "dmq_a" not in seen
    series = "select to_char(date '2026-01-01' + (n || ' month')::interval, 'YYYY-MM') as period, n + (select count(*) from {}) as v from generate_series(0, 9) n"
    call = lambda t: ("forecast", {"sql": series.format(t), "horizon": 2, "measure": "v", "kind": "total"})  # noqa: E731
    out, _ = play(["dmq_sales"], "Predict orders for next month", [[call("customers")], [("ask_user", {"question": "?"})]])
    assert "disallowed" in out["steps"][0]["error"]


def test_schemas_that_went_and_came(api, ai, pg):
    with psycopg.connect(pg_place()["uri"], autocommit=True) as c:
        c.execute("drop schema dmq_c cascade")
    assert api.post(f"/datasources/{pg}/refresh").status_code == 200
    assert "dmq_c" not in [s["name"] for s in api.get(f"/datasources/{pg}").json()["schemas"]]
    out = ask(api, pg, ["dmq_a", "dmq_c"])
    assert out["code"] == "CHOOSE_SCHEMAS" and out["message"] == "dmq_c has no selected tables any more." and ai.seen == []

    def swap(cat):
        del cat["tables"]["dmq_c.customers"]
        cat["tables"]["dmq_hr.pay"] = {"columns": {"id": {}, "salary": {}}}
    tell(api, pg, swap)
    assert "dmq_hr" in [s["name"] for s in api.get(f"/datasources/{pg}").json()["schemas"]]
    ai.replies = [reply("select salary from dmq_hr.pay"), reply("select 1 as one from customers")]
    out = ask(api, pg, ["public", "dmq_sales", "dmq_a", "dmq_b"])  # all there were
    assert "disallowed table: dmq_hr.pay" in out["attempts"][0]["error"] and "salary" not in ai.seen[0]
    tell(api, pg, lambda cat: cat.update(tables={"customers": cat["tables"]["customers"]}))
    ai.replies = [reply("select name from customers")]
    out = ask(api, pg)  # one schema: nothing to choose, nothing to say
    assert out["status"] == "ok" and "used" not in out


def test_facts_for_the_note(api, pg):
    def facts():
        f = api.get(f"/datasources/{pg}/schema-facts").json()
        return {t["schema"] + "." + t["name"]: t["described"] for t in f["tables"]}, f["links"]
    assert facts() == (dict.fromkeys(PG, False), [["dmq_sales", "public"]])

    def change(cat):
        t = cat["tables"]["customers"]
        t["description"] = "x"
        for c in t["columns"].values():
            c["description"] = "x"
        del cat["tables"]["dmq_sales.orders"]["columns"]["customer_id"]["joins"]
    tell(api, pg, change)
    tables, links = facts()
    assert tables["public.customers"] and not tables["dmq_sales.orders"] and links == []


def test_the_editor_uses_what_its_tab_confirmed(api, ai, pg):
    at = f"/datasources/{pg}/assist"
    ai.replies = [reply("select 1")]
    assert api.post(at, json={"action": "write", "prompt": "x", "runId": "a", "schemas": ["public"]}).json()["sql"] == "select 1"
    assert "dmq_sales" not in ai.seen[-1]
    # a fix: the schemas in the query count as chosen
    ai.replies = [reply("select amount from dmq_sales.orders")]
    assert api.post(at, json={"action": "fix", "sql": "select amout from dmq_sales.orders", "error": "no amout", "runId": "b"}).status_code == 200
    assert "dmq_sales.orders" in ai.seen[-1] and "dmq_a" not in ai.seen[-1]
    # an explanation sends the query alone
    ai.replies = ["It adds up."]
    assert api.post(at, json={"action": "explain", "sql": "select amount from dmq_sales.orders", "runId": "c"}).json()["text"] == "It adds up."
    assert "customer_id" not in ai.seen[-1]


def test_a_verified_question_is_tested_with_the_schemas_of_its_query(api, ai, pg):
    sql = "select sum(amount) as total from dmq_sales.orders"
    assert api.post(f"/datasources/{pg}/verified", json={"question": "All sold?", "sql": sql}).status_code == 204
    ai.replies = [reply(sql)]
    out = api.post(f"/datasources/{pg}/verified/test", json={"question": "All sold?", "runId": "v"}).json()
    assert out["status"] == "passed" and "dmq_sales.orders" in ai.seen[0] and "dmq_a" not in ai.seen[0], out


def test_together_with_another_source_each_has_its_own_choice(api, ai, pg):
    other = make(api, "postgres", pg_place(), ["public.customers"])
    try:
        assert ask(api, pg, others=[other])["code"] == "CHOOSE_SCHEMAS" and ai.seen == []
        a, b = (f"{api.get(f'/datasources/{i}').json()['name'].replace(' ', '_')}_rows" for i in (pg, other))
        ai.replies = [{"queries": {a: "select sum(amount) as total from dmq_sales.orders"}, "matches": [], "sql": f"select total from {a}", "explanation": "", "assumptions": []}]
        out = ask(api, pg, ["dmq_sales"], others=[other])
        assert out["rows"] == [[35]] and out["sources"][0]["used"] == ["dmq_sales"] and "dmq_a" not in ai.seen[0] and b in ai.seen[0]
    finally:
        api.delete(f"/datasources/{other}")


def test_old_chats_show_what_can_be_known(api, pg):
    results = [{"sql": JOIN.format(c="customers")}, {"sql": "select 1 from gone.t"}, {"sql": "select ((("}, {"sql": "select 1", "used": ["x"]}]
    messages = [{"id": str(i), "role": "assistant", "result": r} for i, r in enumerate(results)]
    assert api.put("/conversations/dmq-old", json={"source": pg, "title": "t", "messages": messages}).status_code == 200
    got = [m["result"].get("used") for m in api.get("/conversations/dmq-old").json()["messages"]]
    assert got == [["dmq_sales", "public"], None, None, ["x"]]


# ── the other databases ───────────────────────────────────────────────────

def test_schemas_of_a_query():
    of = sql_guard.schemas_of
    assert of("with orders as (select * from orders) select * from orders o join s.t on true", "public", "postgres") == {"public", "s"}
    assert of("with orders as (select * from hr.x) select * from orders", "public", "postgres") == {"hr"}


def test_what_stays_without_the_other_tables():
    cat = {"database": "d", "tables": {"a": {"columns": {"status": {"joins": "s.states.id"}}}, "s.states": {"columns": {"id": None}}, "b": None},
           "rules": ["status 1 means paid", "States are never deleted", {"b": "is old"}]}
    out = catalog.within(cat, {"a", "b"})
    assert out == {"database": "d", "tables": {"a": {"columns": {"status": {}}}, "b": {"columns": {}}}, "rules": ["status 1 means paid", {"b": "is old"}]}


def test_sql_server(api, ai):
    if not URLS["sqlserver"]:
        pytest.skip("address not set")
    u = urlsplit(URLS["sqlserver"])

    def admin(database, *sqls):
        with pytds.connect(u.hostname, database, u.username, unquote(u.password), port=u.port, autocommit=True) as c, c.cursor() as cur:
            for s in sqls:
                cur.execute(s)
    admin("master", "drop database if exists dmq_shop", "create database dmq_shop")
    admin("dmq_shop", "create schema dmq_sales", *TABLES.format(a="dbo", b="dmq_sales").split(";"))
    ds = make(api, "sqlserver", {"mode": "uri", "uri": URLS["sqlserver"].rpartition("/")[0] + "/dmq_shop", "sslMode": "prefer"}, ["dbo.customers", "dmq_sales.orders"])
    try:
        assert ask(api, ds)["code"] == "CHOOSE_SCHEMAS" and ai.seen == []
        ai.replies = [reply(JOIN.format(c="customers")), reply(JOIN.format(c="customers")), reply("select sum(amount) as total from DMQ_SALES.orders")]
        out = ask(api, ds, ["dbo", "dmq_sales"])
        assert out["rows"] == [["Asha", 30], ["Ben", 5]] and out["used"] == ["dbo", "dmq_sales"], out
        out = ask(api, ds, ["dmq_sales"])
        assert out["rows"] == [[35]] and out["used"] == ["dmq_sales"] and "disallowed" in out["attempts"][0]["error"]
    finally:
        api.delete(f"/datasources/{ds}")
        admin("master", "alter database dmq_shop set single_user with rollback immediate", "drop database dmq_shop")


def test_mongodb_databases(api, ai):
    if not URLS["mongodb"]:
        pytest.skip("address not set")
    base = urlparse(URLS["mongodb"])._replace(path="", query="").geturl()
    with pymongo.MongoClient(URLS["mongodb"]) as c:
        try:
            c.dmq_shop.orders.insert_many([{"amount": 10}, {"amount": 25}])
            c.dmq_crm.people.insert_many([{"name": "Asha"}])
            ds = make(api, "mongodb", {"mode": "uri", "uri": f"{base}/?authSource=admin", "sslMode": "disable"}, ["dmq_shop.orders", "dmq_crm.people"])
            out = ask(api, ds)
            assert out["code"] == "CHOOSE_SCHEMAS" and "databases" in out["message"] and ai.seen == []
            total = {"database": "dmq_shop", "collection": "orders", "pipeline": [{"$group": {"_id": None, "n": {"$sum": "$amount"}}}, {"$project": {"_id": 0}}]}
            people = {"database": "dmq_crm", "collection": "people", "pipeline": []}
            ai.replies = [reply(total)]
            out = ask(api, ds, ["dmq_shop", "dmq_crm"])
            assert out["rows"] == [[35]] and out["used"] == ["dmq_shop"]
            ai.replies = [reply(people), reply(total)]
            out = ask(api, ds, ["dmq_shop"])
            assert out["used"] == ["dmq_shop"] and "not allowed" in out["attempts"][0]["error"] and "dmq_crm" not in ai.seen[-3]
            api.delete(f"/datasources/{ds}")
        finally:
            c.drop_database("dmq_shop")
            c.drop_database("dmq_crm")
