"""Business terms: a word and what it means, with or without a calculation. What reaches the AI, what an answer says about
them, and that a suggestion works before anybody sees it. Servers: PG_TEST_URL, MYSQL_TEST_URL, MSSQL_TEST_URL, MONGO_TEST_URL."""
import json
from contextlib import contextmanager
from urllib.parse import unquote, urlparse

import pymongo
import pytest
import yaml
from test_agent_service import ToolLLM
from test_cross_sources import Script, api, files  # noqa: F401  (fixtures)
from test_editor_places import URLS
from test_question_schemas import PG, make, pg, pg_place  # noqa: F401

from adapters import get_adapter
from domain.models import ConnectionConfig
from routers.app import agent, cross, editor, queries, sources
from semantic import catalog, editing, terms

STAFF = "name,left_on,pay,status\nAsha,,10,open\nBen,2025-01-02,20,closed\nCara,,30,open\n"
OLD = """# mine
tables:
  staff: {description: People, columns: {name: {}, left_on: {}, pay: {}, status: {values: {open: '', closed: ''}}}}
metrics:
  payroll: {description: All pay, sql: sum(pay), tables: [staff], owner: Ann}   # asked Ann
rules: [Weeks start on Monday]
"""


@pytest.fixture
def ai(monkeypatch):
    script = Script()
    for x in (queries.generator, editor.generator, cross.generator, sources.enricher):
        monkeypatch.setattr(x, "llm", script)
    return script


@pytest.fixture
def staff(api, tmp_path):  # noqa: F811
    i = files(api, tmp_path, "Staff", STAFF)
    assert api.patch(f"/datasources/{i}", json={"semanticYaml": OLD}).status_code == 200
    yield i
    api.delete(f"/datasources/{i}")


def text(api, i):  # noqa: F811
    return api.get(f"/datasources/{i}").json()["semanticYaml"]


def put(api, i, **b):  # noqa: F811
    return api.put(f"/datasources/{i}/terms", json={"name": "Active employee", "description": "has no leaving date", **b})


def ask(api, i, question="How many?", **more):  # noqa: F811
    r = api.post(f"/datasources/{i}/ask", json={"question": question, "history": [], "others": [], "schemas": {}, "mode": "quick", "runId": "t", **more})
    return json.loads(r.text.splitlines()[-1])["result"]


def suggest(api, i, schemas=()):  # noqa: F811
    return api.post(f"/datasources/{i}/terms/suggest", json={"runId": "t", "schemas": list(schemas)})


def term(name, calculation="", tables=("staff",), unsure="", meaning="Something"):
    return {"name": name, "meaning": meaning, "calculation": calculation, "tables": list(tables), "unsure": unsure}


# ── the text ──


def test_what_the_ai_reads_of_old_texts_is_as_before():
    cat = yaml.safe_load(OLD)
    assert catalog.glossary(cat) == "- Weeks start on Monday\n- metric payroll: All pay = sum(pay)\n"


def test_a_term_needs_no_calculation(api, staff):  # noqa: F811
    assert put(api, staff).status_code == 204
    now = text(api, staff)
    assert yaml.safe_load(now)["metrics"] == {**yaml.safe_load(OLD)["metrics"], "Active employee": {"description": "has no leaving date"}}
    assert "# mine" in now and "# asked Ann" in now
    assert '- "Active employee" means: has no leaving date' in catalog.glossary(yaml.safe_load(now))
    assert put(api, staff, description=" ").json()["detail"]["message"].endswith("term Active employee needs a description or sql")


def test_a_term_is_changed_in_its_place(api, staff):  # noqa: F811
    assert put(api, staff, name="Payroll", description="Pay without bonus", tables=["staff", "nope"]).status_code == 204
    assert yaml.safe_load(text(api, staff))["metrics"] == {"Payroll": {"owner": "Ann", "description": "Pay without bonus", "tables": ["staff"]}}
    assert put(api, staff, name="Wages", replaces="payroll").status_code == 204
    assert list(yaml.safe_load(text(api, staff))["metrics"]) == ["Wages"]


def test_a_plain_term_goes_with_its_table_like_a_rule():
    cat = {"tables": {"orders": {"columns": {"amount": {}}}, "staff": {"columns": {"name": {}}}},
           "metrics": {"a": {"description": "staff who stay"}, "b": {"description": "orders by staff"}, "c": {"description": "anything"}, "d": {"description": "x", "tables": ["staff"]}}}
    assert list(catalog.within(cat, {"orders"})["metrics"]) == ["b", "c"]
    assert list(catalog.within(cat, {"orders", "staff"})["metrics"]) == ["a", "b", "c", "d"]


def test_editing_keeps_a_plain_term():
    cat = yaml.safe_load(OLD)
    now = editing.edited(OLD, catalog.with_term(cat, "x", {"description": "y"}))
    assert yaml.safe_load(now)["metrics"]["x"] == {"description": "y"} and "# mine" in now


# ── every way to the AI ──


def test_the_ai_gets_a_plain_term_everywhere(api, ai, staff, monkeypatch, tmp_path):  # noqa: F811
    put(api, staff)
    said = "means: has no leaving date"
    count = {"sql": "select count(*) as employees from staff where left_on is null", "explanation": "", "assumptions": [], "terms": ["active employee", "made up"]}
    ai.replies = [count, {"sql": "select 1 as x from staff"}]
    r = ask(api, staff, "How many active employees?")
    assert said in ai.seen[0] and r["terms"] == ["Active employee"]
    api.post(f"/datasources/{staff}/assist", json={"action": "write", "prompt": "x", "runId": "t"})
    assert said in ai.seen[-1]
    llm = ToolLLM([[("run_sql", {"sql": count["sql"], "purpose": ""})], [("final_answer", {"answer": "2", "sql": count["sql"], "assumptions": [], "terms": ["Active employee"]})]])
    monkeypatch.setattr(agent, "llm", llm)
    seen = []
    real = llm.chat_tools
    monkeypatch.setattr(llm, "chat_tools", lambda t, m, *a, **k: (seen.append(json.dumps(m)), real(t, m, *a, **k))[1])
    r = ask(api, staff, "Why active employees?", mode="agent")
    assert said in seen[0] and r["terms"] == ["Active employee"] and r["calculation"]["sql"]
    other = files(api, tmp_path, "Other", "a,b\n1,2\n")
    ai.replies = [{"clarification": "?"}]
    ask(api, staff, "Both", others=[other])
    assert said in ai.seen[-1]
    api.delete(f"/datasources/{other}")


def test_a_source_without_terms_is_asked_as_before(api, ai, tmp_path):  # noqa: F811
    i = files(api, tmp_path, "Plain", STAFF)
    ai.replies = [{"sql": "select name from plain"}]
    r = ask(api, i, "Names")
    assert '"terms\\\\\\"' not in ai.seen[0] and r["terms"] == [] and r["calculation"] is None
    api.delete(f"/datasources/{i}")


# ── what an answer calculated ──

KNOWN = {"tables": {"orders": {}, "sales.orders": {}, "customers": {}}}


@pytest.mark.parametrize("sql, question, want", [
    ("select sum(o.amount) as net_revenue from orders o where o.status <> 'cancelled' and o.day >= '2026-01-01' and o.city = 'Pune'", "Net revenue in Pune this year",
     ("Net revenue", "SUM(orders.amount) WHERE orders.status <> 'cancelled'", ["orders"])),
    ("select date_trunc('month', o.day) as m, count(*) as orders, sum(o.amount) as revenue from orders o group by 1", "Orders by month", ("Orders", "COUNT(*)", ["orders"])),
    ("select c.name from customers c where c.left_on is null limit 100", "Which active customers are there?", ("Active customer", "customers.left_on IS NULL", ["customers"])),
    ("select sum(o.amount) as total from sales.orders o", "Sold", ("Total", "SUM(sales.orders.amount)", ["sales.orders"])),
    ("with x as (select customer_id, sum(amount) as spent from orders group by 1) select * from x order by spent desc", "Best customers", ("Spent", "SUM(amount)", ["orders"])),
    ("select name from customers where city = 'Pune'", "Customers in Pune", None),
    ("select name, city from customers limit 10", "List the customers", None),
    ("select * from orders where day >= '2026-01-01'", "Orders this year", None),
    ("not sql (", "x", None),
])
def test_what_an_answer_calculated(sql, question, want):
    got = terms.calculation(sql, question, KNOWN, "public", "postgres")
    if want:
        want = {"name": want[0], "sql": want[1], "tables": want[2]}
    assert got == want


@pytest.mark.parametrize("pipeline, question, want", [
    ([{"$match": {"status": {"$ne": "cancelled"}, "day": {"$gte": {"$date": "2026-01-01T00:00:00Z"}}}}, {"$group": {"_id": "$city", "revenue": {"$sum": "$amount"}}}, {"$sort": {"revenue": -1}}], "Revenue by city",
     ("Revenue", [{"$match": {"status": {"$ne": "cancelled"}}}, {"$group": {"_id": None, "revenue": {"$sum": "$amount"}}}])),
    ([{"$match": {"paid_on": None}}, {"$limit": 5}], "Open orders", ("Open order", [{"$match": {"paid_on": None}}])),
    ([{"$count": "orders"}], "How many orders?", ("Orders", [{"$group": {"_id": None, "orders": {"$sum": 1}}}])),
    ([{"$match": {"city": "Pune"}}, {"$project": {"name": 1}}], "In Pune", None),
])
def test_what_a_pipeline_calculated(pipeline, question, want):
    got = terms.calculation(json.dumps({"collection": "orders", "pipeline": pipeline}), question, KNOWN, "shop", "")
    assert (got and (got["name"], json.loads(got["sql"]))) == want


def test_a_term_whose_calculation_is_in_the_query_is_named():
    cat = {"metrics": {"Net": {"sql": "sum(amount - discount)"}, "Rows": {"sql": "count(*)"}, "None": None}}
    assert terms.used(cat, None, 'SELECT SUM(o."amount" - o."discount") AS x, COUNT(*) FROM orders AS o') == ["Net"]
    assert terms.used(cat, ["rows", 5, "x"]) == ["Rows"]


# ── suggestions ──


@contextmanager
def server(api, kind):  # noqa: F811
    u = urlparse(URLS[kind])
    where = {"host": u.hostname, "port": str(u.port), "username": unquote(u.username), "password": unquote(u.password), "database": u.path.strip("/"), "sslMode": "prefer"}
    adapter = get_adapter(kind, ConnectionConfig(**where))

    def run(sql):
        conn = adapter.connect(readonly=False)
        try:
            conn.cursor().execute(sql)
            conn.commit()
        finally:
            conn.close()
    run("create table dm_terms (id int primary key, amount int, paid_on date)")
    try:
        i = make(api, kind, where, [f"{adapter.default_schema()}.dm_terms"])
        yield i
        api.delete(f"/datasources/{i}")
    finally:
        run("drop table dm_terms")


SQL = [
    term("Active employee", "staff.left_on is null"), term("Open pay", "sum(staff.pay) WHERE staff.status = 'open'"),
    term("Late", "sum(staff.pay) where staff.status = 'overdue'", unsure="A status called overdue"), term("In words"),
    # not shown
    term("payroll", "sum(staff.pay)"), term("No column", "sum(staff.bonus)"), term("Other table", "count(secret.x)", ["secret"]), term("Inner", "(select max(x) from secret)"),
    term("Two", "sum(staff.pay), 1"), term("Write", "sum(staff.pay); drop table staff"), term("From", "1 from staff"), term("", "count(*)"), "text", term("open PAY", "count(*)"),
]


def test_only_what_works_is_suggested_and_nothing_is_saved(api, ai, staff):  # noqa: F811
    before = text(api, staff)
    ai.replies = [{"terms": SQL}]
    r = suggest(api, staff).json()
    assert [(t["name"], bool(t["check"])) for t in r["terms"]] == [("Active employee", False), ("Open pay", False), ("Late", True), ("In words", True)]
    assert "overdue" in r["terms"][2]["check"] and r["dropped"] == 6
    assert text(api, staff) == before
    assert len(ai.seen) == 1 and "Weeks start on Monday" in ai.seen[0]
    for value in ("Asha", "2025-01-02"):  # rows are not sent
        assert value not in ai.seen[0]


def test_an_excluded_column_is_neither_sent_nor_used(api, ai, staff):  # noqa: F811
    api.patch(f"/datasources/{staff}", json={"semanticYaml": OLD.replace("pay: {}", "pay: {pii: exclude}")})
    ai.replies = [{"terms": [term("Pay", "sum(staff.pay)"), term("People", "count(staff.name)")]}]
    r = suggest(api, staff).json()
    assert [t["name"] for t in r["terms"]] == ["People"] and '\\"pay\\\\\\"' not in ai.seen[0]


def test_at_most_eight_and_an_unreadable_reply(api, ai, staff):  # noqa: F811
    ai.replies = [{"terms": [term(f"T{n}", "count(*)") for n in range(12)]}, "no JSON", {"terms": "x"}]
    assert len(suggest(api, staff).json()["terms"]) == 8
    assert suggest(api, staff).json()["detail"]["message"] == "The AI's reply could not be read."
    assert suggest(api, staff).json() == {"terms": [], "dropped": 0}


def test_a_stopped_suggestion(api, ai, staff, monkeypatch):  # noqa: F811
    ai.replies = [{"terms": SQL}]
    real = ai.complete
    monkeypatch.setattr(ai, "complete", lambda *a, **k: (api.post("/cancel/t"), real(*a, **k))[1])
    assert suggest(api, staff).json()["detail"]["code"] == "CANCELLED"


def test_suggestions_use_the_chosen_schemas(api, ai, pg):  # noqa: F811
    r = suggest(api, pg)
    assert r.json()["detail"]["code"] == "CHOOSE_SCHEMAS" and not ai.seen
    ai.replies = [{"terms": [term("Sold", "sum(dmq_sales.orders.amount)", ["dmq_sales.orders"]), term("Sold too", "sum(orders.amount)", ["dmq_sales.orders"]),
                             term("Buyers", "count(distinct customers.id)", ["customers"]), term("Pay", "sum(pay.salary)", ["dmq_hr.pay"])]}]
    assert [t["name"] for t in suggest(api, pg, ["dmq_sales"]).json()["terms"]] == ["Sold", "Sold too"]
    assert "dmq_a" not in ai.seen[0] and "dmq_b" not in ai.seen[0]
    ai.replies = [{"terms": [term("Per buyer", "sum(orders.amount) / count(distinct customers.id) WHERE customers.name is not null", ["dmq_sales.orders", "customers"])]}]
    assert [t["name"] for t in suggest(api, pg, ["dmq_sales", "public"]).json()["terms"]] == ["Per buyer"]


@pytest.mark.parametrize("kind", ["mysql", "sqlserver"])
def test_on_other_servers(api, ai, kind):  # noqa: F811
    if not URLS[kind]:
        pytest.skip("address not set")
    with server(api, kind) as i:
        ai.replies = [{"terms": [term("Total", "sum(dm_terms.amount)", ["dm_terms"]), term("Unpaid", "dm_terms.paid_on is null", ["dm_terms"]),
                                 term("Open", "sum(dm_terms.amount) WHERE dm_terms.paid_on is null", ["dm_terms"]), term("Bad", "sum(dm_terms.nope)", ["dm_terms"])]}]
        assert [t["name"] for t in suggest(api, i).json()["terms"]] == ["Total", "Unpaid", "Open"]


def test_on_mongodb(api, ai):  # noqa: F811
    if not URLS["mongodb"]:
        pytest.skip("address not set")
    with pymongo.MongoClient(URLS["mongodb"]) as c:
        try:
            for db in ("dmt_shop", "dmt_crm"):
                c.drop_database(db)
                c[db].orders.insert_many([{"amount": 5, "paid_on": None, "status": s, "lines": [{"qty": 2}], "to": {"city": "Bonn"}} for s in ("open", "done")])
            uri = URLS["mongodb"]
            i = make(api, "mongodb", {"mode": "uri", "uri": uri, "sslMode": "disable", "database": "dmt_shop"} if "?" not in uri else {"mode": "uri", "uri": uri.replace("/?", "/dmt_shop?"), "sslMode": "disable"}, ["dmt_shop.orders"])
            stages = lambda *s: json.dumps(list(s))  # noqa: E731
            ai.replies = [{"terms": [
                term("Total", '{"$sum": "$amount"}', ["orders"]), term("Unpaid", '{"paid_on": null}', ["orders"]), term("Pieces", stages({"$unwind": "$lines"}, {"$group": {"_id": None, "n": {"$sum": "$lines.qty"}}}), ["orders"]),
                {**term("As JSON", "", ["orders"]), "calculation": [{"$match": {"to.city": "Bonn"}}]},
                term("Bad", '{"$sum": "$nope"}', ["orders"]), term("Bad too", '{"nope": null}', ["orders"]), term("Write", stages({"$out": "x"}), ["orders"]), term("Wrong", '{"$summ": "$amount"}', ["orders"])]}]
            r = suggest(api, i).json()
            assert [t["name"] for t in r["terms"]] == ["Total", "Unpaid", "Pieces", "As JSON"] and r["dropped"] == 4
            put(api, i)
            ai.replies = [{"sql": {"collection": "orders", "pipeline": [{"$match": {"paid_on": None}}, {"$count": "orders"}]}, "terms": ["Active employee"]}]
            r = ask(api, i)
            assert r["terms"] == ["Active employee"] and r["calculation"]["name"] == "Orders" and "has no leaving date" in ai.seen[-2]
            api.delete(f"/datasources/{i}")
        finally:
            for db in ("dmt_shop", "dmt_crm"):
                c.drop_database(db)
