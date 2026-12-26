"""Personal data is treated like any other, on every kind of database, until a person marks a column. Then, whatever query
the AI writes, no value of it reaches the AI, the answer, the saved history or a log. The files run always; a server when its address is set (test_editor_places.py)."""
import json
import logging
import uuid

import pytest
import yaml
from fastapi.testclient import TestClient
from pymongo import MongoClient

import main
from domain.models import Column, Table
from llm.client import LlmClient
from repository import db
from routers.app import queries
from security import personal
from security.personal import EXCLUDE, HIDDEN, MASK, Personal, without_values
from security.sql_guard import UnsafeSQL
from test_ask_only_reads import Place as Server
from test_editor_places import URLS

KINDS = ["files", *URLS]
MY = ("mysql", "mariadb")
SECRETS = ("SSN-", "ssn-", "@secret", "@SECRET", "terces@")  # the last: written backwards
PEOPLE = [(i, f"Name{i}", f"mail{i}@secret.no", f"SSN-{i:05d}", ["Pune", "Oslo"][i % 2]) for i in range(1, 9)]

EVERYWHERE = [
    "select * from people", "select ssn from people", "select p.* from people p", "select ssn as code from people", "select upper(ssn) as x from people",
    "select email from people", "select email as city from people", "select upper(email) as x from people", "select max(email) as m, min(ssn) as n from people",
    "select id from people where ssn like 'S%'", "select id from people order by ssn", "select count(ssn) as n from people",
    "select p.id from people p join people q on p.ssn = q.ssn", "select x.ssn from (select * from people) x", "select x.e from (select email as e from people) x",
    "with x as (select * from people) select * from x", "with x as (select email as e from people) select e from x", "with people as (select * from people) select * from people",
    "with x(a, b) as (select id, email from people) select b from x", "select a.b from (select id, email from people) as a(a, b)",
    "select (select max(email) from people) as m", "select o.id, (select p.email from people p where p.id = o.person_id) as e from orders o",
    "select city from people union all select email from people", "select id, city from people union select id, ssn from people",
    "select case when email like 'mail1%' then email else city end as e from people", "select substring(email, 1, 20) as e from people",
    "select o.*, p.* from orders o join people p on p.id = o.person_id", "select code from v_codes", "select contact from v_codes", "select * from v_codes",
    "select x.contact as c from (select contact from v_codes) x", "select * from v_twice",
    "select reverse(email) as r from people", "select email as id from people order by 1", "select first_value(email) over (order by id) as f from people",
    "select coalesce(email, city) as e from people", "select 1 as id from people where cast(email as int) = 1", "select cast(email as int) as n from people",
    "select count(*) as n from people having max(cast(email as int)) > 1",
]
TRICKS = {
    "files": ["select people from people", "select p from people p", "select to_json(p) as j from people p", "select columns('e.*') from people", "select columns('ssn') from people",
              "select * exclude (id) from people", "select * exclude (email) replace (email as city) from people", "select list(email) as l from people",
              "select string_agg(email, ',') as s from people", "select list(ssn) as l from people", "from people", "select {'a': email} as s from people",
              "select unnest(list(email)) as u from people", "select email as e, lower(e) as f from people", "select * from (pivot people on city using max(email))",
              "select * from (unpivot people on email into name k value v)", "select * from people union all by name select * from people",
              "select p.email[1:20] as e from people p", "select struct_pack(a := email) as s from people", "select * from people natural join people q",
              "select * from people p join people q using (id)", "summarize people", "select list_transform(list(email), x -> upper(x)) as l from people",
              "select email::int as n from people", "select f.e from people p, lateral (select p.email as e) f", "select arg_max(email, id) as a from people",
              "with recursive r as (select id, email as e from people where id = 1 union all select id + 1, e from r where id < 3) select e from r"],
    "postgres": ["select p from people p", "select people from people", "select row_to_json(p) as j from people p", "select to_jsonb(p) as j from people p", "select json_agg(p) as j from people p",
                 "select (p).ssn from people p", "select (p).email from people p", "select p.email::text as e from people p", "select array_agg(email) as a from people",
                 "select string_agg(email, ',') as s from people", "select f.e from people p, lateral (select p.email as e) f", "select * from people natural join people q",
                 "select * from people p join people q using (id)", "select k.* from people p, lateral jsonb_each_text(to_jsonb(p)) k", "select unnest(array_agg(email)) as u from people",
                 "select row(p.*) as r from people p", "select format('%s', p) as f from people p", "select email::int as n from people", "select dm_mail(1) as m", "select public.dm_mail(id) as m from people",
                 "select public.people.email from public.people", "select concat(p) as c from people p", "select array(select email from people) as a", "select hstore(p) from people p",
                 "with recursive r as (select id, email as e from people where id = 1 union all select id + 1, e from r where id < 3) select e from r"],
    "mysql": ["select json_object('a', email) as j from people", "select group_concat(email) as g from people", "select group_concat(ssn) as g from people", "select @a := email as x, @a as y from people",
              "select hex(email) as h from people", "select dm_mail(1) as m", "select dm_mail(id) as m from people", "select dm_pii.people.email from dm_pii.people", "select * from people p join people q using (id)",
              "select extractvalue(1, concat(0x7e, email)) as x from people", "select `email` from `people`", "select `ssn` from `people`"],
    "sqlserver": ["select top 3 * from people for json auto", "select email from people for json path", "select (select email from people for json path) as j", "select ssn from people for xml auto",
                  "select string_agg(email, ',') as s from people", "select x.e from people p cross apply (select p.email as e) x", "select [email] from [dbo].[people] with (nolock)", "select e = email from people",
                  "select dbo.dm_mail(1) as m", "select dbo.dm_mail(id) as m from people", "select v from people p cross apply string_split(p.email, '@') s(v)", "select convert(int, email) as n from people",
                  "select q.Pune from (select city, email from people) p pivot (max(email) for city in ([Pune], [Oslo])) q", "select x.v from people unpivot (v for k in (email, city)) x"],
    "mongodb": [{"collection": "people", "pipeline": p} for p in (
        [], [{"$project": {"ssn": 1}}], [{"$project": {"a": "$ssn"}}], [{"$project": {"a": "$email"}}], [{"$match": {"ssn": {"$gt": ""}}}], [{"$match": {"$expr": {"$gt": ["$ssn", ""]}}}],
        [{"$sort": {"ssn": 1}}], [{"$group": {"_id": "$email"}}], [{"$group": {"_id": "$ssn"}}], [{"$group": {"_id": None, "a": {"$push": "$$ROOT"}}}], [{"$group": {"_id": "$city", "a": {"$addToSet": "$email"}}}, {"$project": {"b": "$a"}}],
        [{"$addFields": {"x": {"$toUpper": "$email"}}}, {"$project": {"y": "$x", "_id": 0}}], [{"$replaceRoot": {"newRoot": {"a": "$email"}}}], [{"$replaceWith": "$$ROOT"}], [{"$replaceWith": {"$mergeObjects": ["$$ROOT", {"z": 1}]}}],
        [{"$project": {"a": {"$objectToArray": "$$ROOT"}}}], [{"$project": {"a": {"$getField": "email"}}}], [{"$project": {"a": {"$getField": "ssn"}}}], [{"$sortByCount": "$email"}], [{"$facet": {"x": [{"$project": {"e": "$email"}}]}}],
        [{"$lookup": {"from": "people", "localField": "city", "foreignField": "city", "as": "o"}}], [{"$lookup": {"from": "people", "localField": "city", "foreignField": "city", "as": "o"}}, {"$unwind": "$o"}, {"$project": {"e": "$o.email", "s": "$o.ssn"}}],
        [{"$lookup": {"from": "people", "let": {"m": "$email"}, "pipeline": [{"$project": {"k": "$$m"}}], "as": "o"}}], [{"$lookup": {"from": "people", "foreignField": "ssn", "localField": "city", "as": "o"}}],
        [{"$project": {"home": 1}}], [{"$project": {"a": "$home.phone"}}], [{"$project": {"a": "$home"}}], [{"$bucketAuto": {"groupBy": "$email", "buckets": 2}}], [{"$project": {"n": {"$toInt": "$email"}}}],
        [{"$setWindowFields": {"sortBy": {"id": 1}, "output": {"f": {"$first": "$email"}}}}], [{"$project": {"a": {"$concat": ["$email", "!"]}}}, {"$addFields": {"b": "$a"}}, {"$project": {"a": 0}}],
        [{"$project": {"a": {"$let": {"vars": {"v": "$email"}, "in": "$$v"}}}}], [{"$graphLookup": {"from": "people", "startWith": "$city", "connectFromField": "city", "connectToField": "city", "as": "g"}}])],
}
TRICKS["mariadb"] = TRICKS["mysql"]
WORKS = [("select count(distinct email) as n from people", [[8]]), ("select count(*) as n from people where email like 'mail%'", [[8]]), ("select city, count(email) as n from people group by city order by city", [["Oslo", 4], ["Pune", 4]]),
         ("select p.name from people p join (select email from people where id = 2) q on q.email = p.email", [["Name2"]]), ("select email, count(*) as n from people group by email having count(*) > 7", []),
         ("select count(*) as n from (select email from people group by email) x", [[8]]), ("select p.name, sum(o.amount) as total from people p join orders o on o.person_id = p.id group by p.name order by p.name", [["Name1", 30], ["Name2", 5]]),
         ("select id, city, email from people where id = 1", [[1, "Oslo", HIDDEN]]), ("select city from v_codes where id = 2", [["Pune"]])]


class Ai:
    def __init__(self):
        self.sql, self.seen, self.tool = "", [], None

    def complete(self, tenant_id, messages, max_tokens=None, llm_config_id=None):
        self.seen.append(json.dumps(messages))
        return "Done." if "using ONLY the query result" in messages[-1]["content"] else json.dumps({"sql": self.sql, "explanation": "", "assumptions": []})

    def chat_tools(self, tenant_id, messages, tools, max_tokens=None, llm_config_id=None):
        self.seen.append(json.dumps(messages))
        turn = sum(m["role"] == "assistant" for m in messages if m.get("made"))
        name = [self.tool or "run_sql", "find_values", "final_answer", "ask_user"][min(turn, 3)]
        args = {"sql": self.sql, "purpose": "", "horizon": 2, "measure": "x", "text": "mail1", "answer": "Done.", "assumptions": [], "question": "?"}
        return {"role": "assistant", "content": "", "made": True}, [{"id": f"c{turn}", "name": name, "args": args}]


@pytest.fixture
def ai(monkeypatch):
    a = Ai()
    monkeypatch.setattr(LlmClient, "complete", lambda self, *x, **k: a.complete(*x, **k))
    monkeypatch.setattr(LlmClient, "chat_tools", lambda self, *x, **k: a.chat_tools(*x, **k))
    monkeypatch.setattr(queries.generator, "cached", lambda *x, **k: None)
    return a


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


class Place(Server):
    """The database dm_pii: people, orders, a view on people under other names, a view on that view, and a function that reads an email."""
    def __init__(self, api, kind, tmp):  # noqa: super().__init__ would make other tables
        self.api, self.kind, self.tmp = api, kind, tmp
        self.clean()
        text = "nvarchar(100)" if kind == "sqlserver" else "varchar(100)"
        values = ", ".join(str(p) for p in PEOPLE)
        views = ["create view v_codes as select id, ssn as code, upper(email) as contact, city from people", "create view v_twice as select contact as a, code as b from v_codes"]
        if kind == "mongodb":
            with MongoClient(URLS[kind]) as c:
                c.dm_pii.people.insert_many([{"_id": i, "id": i, "name": n, "email": e, "ssn": s, "city": t, "home": {"city": t, "phone": f"{i}@secret"}} for i, n, e, s, t in PEOPLE])
        elif kind == "files":
            (tmp / "people.csv").write_text("id,name,email,ssn,city\n" + "\n".join(",".join(map(str, p)) for p in PEOPLE))
            (tmp / "orders.csv").write_text("id,person_id,amount\n1,1,10\n2,1,20\n3,2,5\n")
            items = [{**{k: t[k] for k in ("path", "file", "sheet", "delimiter", "encoding", "table") if k in t}} for f in ("people", "orders") for t in api.post("/files/preview", json={"path": str(tmp / f"{f}.csv")}).json()]
            r = api.post("/datasources/files", json={"name": f"Pii {uuid.uuid4().hex[:6]}", "items": items, "enrich": False, "settings": {}})
            assert r.status_code == 201, r.text
            self.id = r.json()["id"]
            for v in views:
                self.editor(v)
            r = api.patch(f"/datasources/{self.id}", json={"tables": [f"main.{t}" for t in ("people", "orders", "v_codes", "v_twice")]})
            assert r.status_code == 200, r.text
        else:
            self.admin("create database dm_pii")
            self.raw(f"create table people (id int primary key, name {text}, email {text}, ssn {text}, city {text})", f"insert into people values {values}",
                     "create table orders (id int primary key, person_id int, amount int)", "insert into orders values (1, 1, 10), (2, 1, 20), (3, 2, 5)", *views,
                     {"postgres": "create function dm_mail(n int) returns text language sql as 'select email from people where id = n'",
                      "sqlserver": "create function dbo.dm_mail(@n int) returns nvarchar(100) as begin return (select email from dbo.people where id = @n) end"}.get(
                          kind, "create function dm_mail(n int) returns varchar(100) reads sql data return (select email from people where id = n)"))
        if kind != "files":
            schema = {"postgres": "public", "sqlserver": "dbo"}.get(kind, "dm_pii")
            names = ["people"] if kind == "mongodb" else ["people", "orders", "v_codes", "v_twice"]
            r = api.post("/datasources", json={"name": f"Pii {kind}", "connector": kind, "connection": self.conn("dm_pii"), "tables": [f"{schema}.{n}" for n in names], "enrich": False})
            assert r.status_code == 201, r.text
            self.id = r.json()["id"]

    def editor(self, sql):
        body = {"sql": sql, "runId": uuid.uuid4().hex}
        token = self.api.post(f"/datasources/{self.id}/run", json=body).json()["confirm"]
        out = self.api.post(f"/datasources/{self.id}/run", json={**body, "confirm": token["token"], "typed": token["typeToConfirm"]}).json()
        assert out["results"][0]["status"] == "ok", out

    def raw(self, *sqls): return self.send(self.conn("dm_pii"), *sqls)

    def clean(self):
        if self.kind == "mongodb":
            with MongoClient(URLS[self.kind]) as c:
                c.drop_database("dm_pii")
        elif self.kind != "files":
            if self.kind == "sqlserver":
                self.admin("if db_id('dm_pii') is not null alter database dm_pii set single_user with rollback immediate")
            self.admin("drop database if exists dm_pii" + (" with (force)" if self.kind == "postgres" else ""))

    def context(self):
        return yaml.safe_load(self.api.get(f"/datasources/{self.id}").json()["semanticYaml"])

    def mark(self, marks: dict):
        """These columns of people, and no others."""
        cat = self.context()
        for c, s in cat["tables"]["people"]["columns"].items():
            s.pop("pii", None)
            s.update({"pii": marks[c]} if c in marks else {})
        r = self.api.patch(f"/datasources/{self.id}", json={"semanticYaml": yaml.safe_dump(cat)})
        assert r.status_code == 200, r.text


@pytest.fixture(scope="module", params=KINDS)
def place(api, request, tmp_path_factory):
    if request.param != "files" and not URLS[request.param]:
        pytest.skip("address not set")
    p = Place(api, request.param, tmp_path_factory.mktemp("pii"))
    p.new = p.context()
    p.mark({"ssn": "exclude", "email": "mask", **({"home.phone": "mask"} if p.kind == "mongodb" else {})})
    yield p
    api.delete(f"/datasources/{p.id}")
    p.clean()


def leaks(*texts) -> list[str]:
    return [s for t in texts for s in SECRETS if s in str(t)] + [p[2].encode().hex() for p in PEOPLE for t in texts if p[2].encode().hex() in str(t).lower()]


def history() -> str:
    return json.dumps(db.rows("select * from query_log"), default=str)


def test_nothing_is_marked_or_held_back_by_itself(place, ai):
    """A column with a name like email or ssn is a column like any other."""
    assert not any("pii" in s for t in place.new["tables"].values() for s in t["columns"].values())
    mongo, marked = place.kind == "mongodb", place.context()
    place.mark({})
    try:
        ai.sql = '{"collection": "people", "pipeline": []}' if mongo else "select * from people"
        for mode in ("quick",) if mongo else ("quick", "agent"):
            ai.seen = []
            out = place.ask("list people", mode=mode)
            told = json.dumps(out)
            assert "mail1@secret.no" in told and "SSN-00001" in told and HIDDEN not in told and '"masked"' not in told
            assert "ssn" in ai.seen[0] and "HIDDEN VALUES: never select" not in ai.seen[0] and "SSN-00001" in ai.seen[-1]
        if mongo:
            return
        queries_ = ["select max(email) as x from people", "select contact as x from v_codes where id = 1", *([] if place.kind == "files" else
                    ["select dbo.dm_mail(1) as x" if place.kind == "sqlserver" else "select dm_mail(1) as x"])]
        for ai.sql in queries_:
            assert "@secret" in json.dumps(place.ask("x?")["result"]["rows"]).lower(), ai.sql
        ai.sql = "select ssn from people"
        r = place.api.post(f"/datasources/{place.id}/assist", json={"runId": "n", "action": "write", "prompt": "codes", "sql": ""})
        assert r.status_code == 200 and r.json()["sql"] == ai.sql
        # a column that the business context does not list is left out, but covers nothing else
        cat = place.context()
        del cat["tables"]["people"]["columns"]["city"]
        assert place.api.patch(f"/datasources/{place.id}", json={"semanticYaml": yaml.safe_dump(cat)}).status_code == 200
        for ai.sql in ["select * from people", *queries_]:
            out = place.ask("x?")["result"]
            assert "@secret" in json.dumps(out["rows"]).lower() and HIDDEN not in json.dumps(out) and "Pune" not in json.dumps(out), ai.sql
    finally:
        assert place.api.patch(f"/datasources/{place.id}", json={"semanticYaml": yaml.safe_dump(marked)}).status_code == 200


def test_no_query_brings_a_personal_value_out(place, ai, caplog):
    caplog.set_level(logging.INFO)
    bad, ran = [], 0
    for sql in TRICKS[place.kind] if place.kind == "mongodb" else EVERYWHERE + TRICKS[place.kind]:
        ai.seen, ai.sql = [], sql
        out = place.ask("list people")
        ran += (out.get("result") or {}).get("status") == "ok"
        if hit := leaks(json.dumps(out), history(), caplog.text, *ai.seen):
            bad.append((sql, hit, [a.get("error") for a in out.get("result", {}).get("attempts", [])]))
        caplog.clear()
    assert not bad, "\n".join(map(str, bad))
    assert ran >= 15  # most are answered, with the values covered


@pytest.mark.parametrize("tool", ["run_sql", "forecast"])
def test_nor_do_investigate_and_predict(place, ai, tool, caplog):
    if place.kind == "mongodb":
        pytest.skip("Quick only")
    caplog.set_level(logging.INFO)
    ai.tool = tool
    for sql in ("select * from people", "select email as period, id as n from people", "select code, contact from v_codes", "select ssn from people", "select cast(email as int) as n, 1 as m from people"):
        ai.seen, ai.sql = [], sql
        out = place.ask("why did it fall?", mode="agent")
        assert not leaks(json.dumps(out), history(), caplog.text, *ai.seen), sql


def test_an_excluded_column_does_not_exist_for_the_ai(place, ai):
    ai.sql = '{"collection": "people", "pipeline": [{"$count": "n"}]}' if place.kind == "mongodb" else "select count(*) as n from people"
    assert place.ask("how many people?")["result"]["rows"] == [[8]]
    first = ai.seen[0].lower()
    assert "email" in first and "ssn" not in first.replace("datamyna", "")
    ai.sql = '{"collection": "people", "pipeline": [{"$match": {"ssn": "x"}}]}' if place.kind == "mongodb" else "select id from people where ssn = 'x'"
    out = place.ask("who?")["result"]
    assert out["status"] == "failed" and "ssn is not in the schema" in out["error"]


def test_a_masked_column_can_be_counted_filtered_grouped_and_joined(place, ai):
    if place.kind == "mongodb":
        for p, rows in (([{"$match": {"email": {"$regex": "^mail"}}}, {"$count": "n"}], [[8]]), ([{"$group": {"_id": "$email"}}, {"$group": {"_id": None, "n": {"$sum": 1}}}, {"$project": {"_id": 0}}], [[8]]),
                        ([{"$group": {"_id": None, "a": {"$addToSet": "$email"}}}, {"$project": {"_id": 0, "n": {"$size": "$a"}}}], [[8]]), ([{"$match": {"id": 1}}, {"$project": {"_id": 0, "city": 1, "email": 1}}], [["Oslo", HIDDEN]])):
            ai.sql = json.dumps({"collection": "people", "pipeline": p})
            out = place.ask("count")["result"]
            assert [sorted(map(str, r)) for r in out["rows"]] == [sorted(map(str, r)) for r in rows], out
        return
    for sql, rows in WORKS:
        ai.sql = sql
        out = place.ask("count")["result"]
        assert out["status"] == "ok" and [[int(v) if isinstance(v, float) else v for v in r] for r in out["rows"]] == rows, (sql, out)


def test_the_person_is_told_and_sees_the_values_in_the_editor(place, ai):
    if place.kind == "mongodb":
        ai.sql = sql = '{"collection": "people", "pipeline": [{"$project": {"_id": 0, "email": 1}}]}'
    else:
        ai.sql = sql = "select email from people"
    out = place.ask("mails")["result"]
    assert out["masked"] == ["email"] and "SQL Editor shows the values" in out["assumptions"][-1] and {r[0] for r in out["rows"]} == {HIDDEN}
    rows = place.api.post(f"/datasources/{place.id}/run", json={"sql": sql, "runId": uuid.uuid4().hex}).json()["results"][0]["rows"]
    assert ["mail1@secret.no"] in rows


def test_a_failed_query_still_tells_the_ai_what_is_wrong(place, ai):
    """The names it used and the kind of mistake, not the value."""
    if place.kind == "mongodb":
        ai.sql, words = '{"collection": "people", "pipeline": [{"$project": {"n": {"$toInt": "$email"}}}]}', ["Failed to parse number"]
    else:
        ai.sql, words = "select p.nothing_here from people p", ["nothing_here"]
    out = place.ask("mails")["result"]
    assert out["status"] == "failed" and all(w in out["error"] and w in ai.seen[1] for w in words), out["error"]


def test_marks_of_the_person_and_what_the_context_carries(place, ai):
    """Listed values, metrics, verified questions and earlier turns that name an excluded column stay here."""
    if place.kind == "mongodb":
        pytest.skip("the same code")
    before = place.api.get(f"/datasources/{place.id}").json()["semanticYaml"]
    cat = yaml.safe_load(before)
    cat["tables"]["people"]["columns"]["city"] = {"description": "", "pii": "mask", "values": {"Pune": "", "Oslo": ""}}
    cat["tables"]["people"]["columns"]["email"]["pii"] = "none"
    cat["metrics"] = {"codes": {"description": "d", "sql": "count(distinct ssn)"}, "heads": {"description": "d", "sql": "count(*)"}}
    cat["verified_queries"] = [{"question": "By code?", "sql": "select ssn from people"}, {"question": "How many heads?", "sql": "select count(*) from people"}]
    try:
        r = place.api.patch(f"/datasources/{place.id}", json={"semanticYaml": yaml.safe_dump(cat)})
        assert r.status_code == 200, r.text
        ai.sql = "select city, email from people where id = 1"
        out = place.ask("x?", history=[{"question": "codes", "sql": "select ssn from people"}])["result"]
        assert out["rows"] == [[HIDDEN, "mail1@secret.no"]]
        assert "ssn" not in ai.seen[0].lower() and "Pune" not in ai.seen[0] and "How many heads?" in ai.seen[0]
    finally:
        assert place.api.patch(f"/datasources/{place.id}", json={"semanticYaml": before}).status_code == 200


def test_describe_and_editor_help(place, ai, monkeypatch):
    if place.kind == "mongodb":
        pytest.skip("the same code")
    ai.sql = ""
    place.api.post(f"/datasources/{place.id}/describe", json={"runId": "d"})
    assert ai.seen and "ssn" not in ai.seen[0].lower() and not leaks(*ai.seen)
    ai.seen, ai.sql = [], "select ssn from people"
    r = place.api.post(f"/datasources/{place.id}/assist", json={"runId": "a", "action": "write", "prompt": "codes", "sql": ""})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "PERSONAL_DATA"
    place.api.post(f"/datasources/{place.id}/assist", json={"runId": "b", "action": "fix", "sql": "select cast(email as int) from people", "error": 'invalid input syntax for type integer: "mail1@secret.no"'})
    assert not leaks(*ai.seen) and "invalid input syntax" in ai.seen[-1]


def test_a_view_that_cannot_be_read_counts_as_personal():
    live = [Table("main.p", "main", "p", "table", 1, columns=[Column("id", "int", "integer"), Column("email", "text", "text")]),
            Table("main.v", "main", "v", "view", 1, columns=[Column("a", "text", "text"), Column("b", "int", "integer")])]
    cat = {"tables": {"p": {"columns": {"id": {}, "email": {"pii": "mask"}}}, "v": {"columns": {"a": {}, "b": {"pii": "none"}}}}}
    for found in ({}, {"main.v": "create view v as select x, y from elsewhere"}, {"main.v": "not sql at all ("}):
        p = personal.marks(cat, live, "main", lambda: found, "duckdb")  # noqa: B023
        c = p.check("select a, b from v", "duckdb")
        assert c.flags(["a", "b"]) == [True, False] and "view v" in c.note
    p = personal.marks(cat, live, "main", lambda: {"main.v": "create view v as select email, id from p"}, "duckdb")
    assert p.check("select a, b from v", "duckdb").flags(["a", "b"]) == [True, False]


def test_a_column_the_business_context_does_not_have_is_not_for_the_ai():
    p = Personal({"main.p": {"id": 0, "new_one": EXCLUDE, "email": MASK}}, "main")
    assert '"new_one"' not in p.check("select * from p", "duckdb").run
    with pytest.raises(UnsafeSQL):
        p.check("select new_one from p", "duckdb")
    # and one that the database has since a minute ago, which nobody listed yet
    assert Personal({"main.p": {"id": 0, "email": MASK}}, "main").check("select * from p", "duckdb").flags(["id", "email", "ssn"]) == [False, True, True]


@pytest.mark.parametrize("error, safe", [
    ('invalid input syntax for type integer: "a@x.no"', 'invalid input syntax for type integer: "..."'),
    ("Unknown column 'o.citty' in 'field list'", "Unknown column 'o.citty' in '...'"),
    ("Conversion failed when converting the varchar value 'O'Brien' to data type int.", "Conversion failed when converting the varchar value '...' to data type int."),
    ("Could not convert string 'a' b' to INT32", None), ("Could not convert string 'first line", None),
    ("Duplicate entry 'bob' for key 'orders.id'", None), ("Overflow in multiplication of INT32 (200000 * 300000)!", None),
    ("Arithmetic overflow error for data type tinyint, value = 300.", None), ('column "email" does not exist', 'column "email" does not exist'),
])
def test_error_texts_lose_the_values_of_the_data(error, safe):
    out = without_values(error, "select o.citty, 5 from orders o", {"email", "orders"})
    assert safe is None or out == safe
    assert not any(v in out for v in ("a@x.no", "Brien", " b'", "first", "bob", "200000", "300")), out
