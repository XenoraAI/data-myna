"""Other databases and schemas in the SQL Editor, on the same throwaway servers as test_editor_databases.py, plus
MONGO_TEST_URL. Makes the databases dm_own, dm_second and dm_closed and a login that cannot open dm_closed; removes them."""
import json
import os
import secrets
import uuid

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

import main
from domain.models import ConnectionConfig
from repository import datasource_repo, db as app_db
from routers.app import queries
from security.sql_guard import UnsafeSQL
from security.statements import databases_named
from service import schema_cache

URLS = {k: os.getenv(v) for k, v in {"postgres": "PG_TEST_URL", "mysql": "MYSQL_TEST_URL", "mariadb": "MARIADB_TEST_URL",
                                     "sqlserver": "MSSQL_TEST_URL", "mongodb": "MONGO_TEST_URL"}.items()}
MY = ("mysql", "mariadb")
KNOWN = ["shop", "Other", "master"]


@pytest.mark.parametrize("dialect, sql, names", [
    ("mysql", "update Other.t set a = 1", {"Other"}),
    ("mysql", "update `other`.t set a = 1", {"Other"}),
    ("mysql", "update t join Other.u on u.a = t.a set u.b = 1", {"Other"}),
    ("mysql", "delete Other.t from Other.t", {"Other"}),
    ("mysql", "insert into t select * from Other.t", {"Other"}),
    ("mysql", "create table Other.t (a int)", {"Other"}),
    ("mysql", "rename table t to Other.t", {"Other"}),
    ("mysql", "alter table t rename to Other.t", {"Other"}),
    ("mysql", "drop database Other", {"Other"}),
    ("mysql", "drop schema if exists `Other`", {"Other"}),
    ("mysql", "alter database Other character set utf8mb4", {"Other"}),
    ("mysql", "grant all on Other.* to x", {"Other"}),
    ("mysql", "call Other.p()", {"Other"}),
    ("mysql", "create procedure p() begin delete from Other.t; end", {"Other"}),
    ("mysql", "create trigger g after insert on t for each row delete from Other.t", {"Other"}),
    ("mysql", "select Other.f(1)", {"Other"}),
    ("mysql", "update hidden.t set a = 1", {"hidden"}),
    ("mysql", "update t set a = 'Other.t'", set()),
    ("mysql", "update t set t.a = 1", set()),
    ("tsql", "update Other.dbo.t set a = 1", {"Other"}),
    ("tsql", "delete from [Other]..t", {"Other"}),
    ("tsql", "select * into Other.dbo.t from t", {"Other"}),
    ("tsql", "exec Other.dbo.p", {"Other"}),
    ("tsql", "exec Other..p", {"Other"}),
    ("tsql", "create procedure p as delete from Other.dbo.t", {"Other"}),
    ("tsql", "drop table Other.dbo.t", {"Other"}),
    ("tsql", "alter database Other set read_only", {"Other"}),
    ("tsql", "drop database Other", {"Other"}),
    ("tsql", "merge Other.dbo.t as a using u on a.i = u.i when matched then delete;", {"Other"}),
    ("tsql", "update dbo.t set a = 1", set()),
    ("tsql", "create synonym s for Other.dbo.t", {"Other"}),
    ("postgres", "drop database \"Other\"", {"Other"}),
    ("postgres", "update s.t set a = 1", set()),
])
def test_the_databases_a_change_names(dialect, sql, names):
    assert set(databases_named(sql, dialect, KNOWN)) == names


@pytest.mark.parametrize("dialect, sql", [("mysql", "grant all on *.* to x"), ("tsql", "exec srv.Other.dbo.p"),
                                          ("tsql", "delete from srv.Other.dbo.t")])
def test_every_database_or_another_server_is_refused(dialect, sql):
    with pytest.raises(UnsafeSQL):
        databases_named(sql, dialect, KNOWN)


def test_older_data_opens_and_history_still_works_for_an_older_app():
    assert app_db.row("pragma user_version")["user_version"] == len(app_db.MIGRATIONS) == 1
    ds = f"x{uuid.uuid4().hex}"
    datasource_repo.log_query("t", ds, None, None, "select 1", "ok", 1, 1)
    datasource_repo.log_query("t", ds, None, None, "select 1", "ok", 1, 1, ("other", ""))
    assert len(app_db.rows("select * from query_log where datasource_id = ?", ds)) == 2
    datasource_repo.delete("t", ds)
    assert not app_db.rows("select * from query_place where query_id not in (select id from query_log)")


def test_a_saved_query_keeps_its_place():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as api:
        at = f"/datasources/x{uuid.uuid4().hex}/saved"
        q = api.post(at, json={"name": "a", "sql": "select 1", "database": "other", "searchSchema": "s"}).json()
        assert (q["database"], q["schema"]) == ("other", "s") and api.get(at).json() == [q]
        assert api.put(f"{at}/{q['id']}", json={"name": "a", "sql": "select 2"}).json()["database"] == ""
        app_db.execute("delete from saved_place")  # as an older version leaves it
        assert api.get(at).json()[0]["schema"] == ""
        assert api.delete(f"{at}/{q['id']}").status_code == 204 and api.get(at).json() == []


class Server:
    def __init__(self, api, kind):
        self.api, self.kind = api, kind
        self.pw = "Aa1" + secrets.token_hex(12)
        self.clean()
        self.admin(*{
            "postgres": ["create database dm_own", "create database dm_second", "create database dm_closed",
                         f"create role dm_login login password '{self.pw}'", "revoke connect on database dm_closed from public"],
            "sqlserver": ["create database dm_own", "create database dm_second", "create database dm_closed",
                          f"create login dm_login with password = '{self.pw}', check_policy = off"],
        }.get(kind) or ["create database dm_own", "create database dm_second", "create database dm_closed",
                        f"create user dm_login identified by '{self.pw}'", "grant all on dm_own.* to dm_login", "grant all on dm_second.* to dm_login"])
        for d in ("dm_own", "dm_second"):
            make = ["create table place (id int primary key, name varchar(20))", f"insert into place values (1, '{d}')"]
            if kind == "postgres":
                make += ["create schema empty_one", 'create schema "Odd ""name"', 'create table "Odd ""name".place (id int primary key, name text)',
                         f"insert into \"Odd \"\"name\".place values (1, 'odd {d}')", "create schema hidden",
                         'grant usage on schema empty_one, "Odd ""name" to dm_login', "grant usage, create on schema public to dm_login",
                         'grant all on place, "Odd ""name".place to dm_login']
            if kind == "sqlserver":
                make += ["create user dm_login for login dm_login", "alter role db_owner add member dm_login"]
            self.admin(*make, database=d)
        if kind == "sqlserver":
            self.admin("create schema empty_one", database="dm_second")
        r = api.post("/datasources", json={"name": f"P {kind}", "connector": kind, "connection": self.conn("dm_own", "dm_login", self.pw),
                                           "tables": [f"{self.home}.place"]})
        assert r.status_code == 201, r.text
        self.id = r.json()["id"]

    @property
    def home(self):
        return {"postgres": "public", "sqlserver": "dbo"}.get(self.kind, "dm_own")

    def conn(self, database, user=None, password=None):
        head, _, _ = URLS[self.kind].rpartition("/")
        if user:
            scheme, _, rest = head.partition("://")
            head = f"{scheme}://{user}:{password}@{rest.rpartition('@')[2]}"
        return {"mode": "uri", "uri": f"{head}/{database}", "sslMode": "prefer"}

    def admin(self, *sqls, database=None):
        c = {"mode": "uri", "uri": URLS[self.kind], "sslMode": "prefer"} if not database else self.conn(database)
        a = queries.get_connection(self.kind, ConnectionConfig.model_validate(c))
        out = []
        for s in sqls:
            conn = a.open(readonly=False)
            if "database" in s:
                conn.rollback()
                conn.autocommit(True) if self.kind in MY else setattr(conn, "autocommit", True)
            try:
                cur = a.user_cursor(conn)
                cur.execute(s)
                out = [list(r.values()) if isinstance(r, dict) else list(r) for r in cur.fetchall()] if cur.description else []
                if "database" not in s:
                    conn.commit()
            finally:
                conn.close()
        return out

    def clean(self):
        force = " with (force)" if self.kind == "postgres" else ""
        for d in ("dm_own", "dm_second", "dm_closed"):
            if self.kind == "sqlserver":
                self.admin(f"if db_id('{d}') is not null alter database {d} set single_user with rollback immediate")
            self.admin(f"drop database if exists {d}{force}")
        self.admin("if suser_id('dm_login') is not null drop login dm_login" if self.kind == "sqlserver"
                   else "drop role if exists dm_login" if self.kind == "postgres" else "drop user if exists dm_login")

    def get(self, path, **params):
        return self.api.get(f"/datasources/{self.id}/{path}", params=params)

    def post(self, path, **body):
        return self.api.post(f"/datasources/{self.id}/{path}", json={"runId": uuid.uuid4().hex, **body})

    def run(self, sql, **body):
        out = self.post("run", sql=sql, **body).json()
        return out

    def agree(self, sql, **body):
        c = self.run(sql, **body)["confirm"]
        return c, self.run(sql, **body, confirm=c["token"], typed=c["typeToConfirm"])

    def read_only(self, database, on=True):
        return self.post("read-only", database=database, on=on)

    def table(self, database):
        return {"postgres": "public.place", "sqlserver": f"{database}.dbo.place"}.get(self.kind, f"{database}.place")

    def value(self, database):
        return self.admin("select name from place where id = 1", database=database)[0][0]


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.fixture(scope="module", params=[k for k in URLS if k != "mongodb"])
def server(api, request):
    if not URLS[request.param]:
        pytest.skip("address not set")
    s = Server(api, request.param)
    yield s
    api.delete(f"/datasources/{s.id}")
    s.clean()


@pytest.fixture
def srv(server):
    for d in ("", "dm_second"):
        server.read_only(d, False)
    return server


def test_lists_what_the_login_may_open(srv):
    found = {d["name"]: d for d in srv.get("databases").json()}
    assert found["dm_own"] == {"name": "dm_own", "system": False, "own": True}
    assert found["dm_second"]["own"] is False and "dm_closed" not in found
    system = {"postgres": "template1", "sqlserver": "master"}.get(srv.kind, "information_schema")
    assert found[system]["system"] is True
    schemas = {s["name"]: s["system"] for s in srv.get("schema", database="dm_second").json()["schemas"]}
    if srv.kind == "postgres":
        assert schemas["empty_one"] is False and schemas['Odd "name'] is False and schemas["pg_catalog"] is True and "hidden" not in schemas
        assert any(t["name"] == "pg_class" for t in srv.get("schema", database="dm_second", system="pg_catalog").json()["tables"])
    elif srv.kind == "sqlserver":
        assert schemas == {"dbo": False, "empty_one": False}
    else:
        assert schemas == {}


def test_only_names_that_the_server_lists_are_opened(srv):
    for name in ("dm_closed", "nope", "dm_second'--", "dm_second;drop database dm_own", 'dm_second" host=evil', "DM_SECOND", "dm_second?host=evil",
                 "../x", "dm_second\n"):
        for r in (srv.get("schema", database=name), srv.post("run", sql="select 1", database=name), srv.get("structure", database=name, schema="x", name="y"),
                  srv.read_only(name), srv.post("table-rows", database=name, schema=srv.home, name="place"),
                  srv.post("plan", sql="select 1", database=name)):
            assert r.status_code == 400 and r.json()["detail"]["code"] == "NO_DATABASE", (name, r.text)
    for name in ("nope", "hidden", 'public", pg_catalog', "public; select 1", "'"):
        r = srv.post("run", sql="select 1", searchSchema=name)
        assert r.status_code == 400 and r.json()["detail"]["code"] == "NO_SCHEMA", (name, r.text)


def test_a_query_runs_where_its_tab_is(srv):
    read = "select name from place"
    assert srv.run(read)["results"][0]["rows"] == [["dm_own"]]
    assert srv.run(read, database="dm_own")["results"][0]["rows"] == [["dm_own"]]
    assert srv.run(read, database="dm_second")["results"][0]["rows"] == [["dm_second"]]
    assert srv.run(read)["results"][0]["rows"] == [["dm_own"]]
    assert srv.post("plan", sql=read, database="dm_second").status_code == 200
    assert [t["name"] for t in srv.get("schema", database="dm_second").json()["tables"]].count("place") >= 1
    home = "dm_second" if srv.kind in MY else srv.home
    assert srv.get("structure", database="dm_second", schema=home, name="place").json()["primaryKey"] == ["id"]
    assert srv.post("table-rows", database="dm_second", schema=home, name="place").json()["rows"][0] == ["1", "dm_second"]
    where = [(h["database"], h["schema"]) for h in srv.get("history").json()]
    assert where[:3] == [("", ""), ("dm_second", ""), ("", "")]
    if srv.kind == "postgres":
        out = srv.run(read, database="dm_second", searchSchema='Odd "name')
        assert out["results"][0]["rows"] == [["odd dm_second"]]
        assert srv.get("history").json()[0]["schema"] == 'Odd "name'
        assert srv.run(read, searchSchema='Odd "name')["results"][0]["rows"] == [["odd dm_own"]]


def test_the_ai_keeps_the_sources_own_tables(srv):
    srv.get("schema", database="dm_second")
    assert f"t:{srv.id}" not in schema_cache._cache
    own = [k for k in schema_cache._cache if k.endswith(f":{srv.id}")]
    srv.get("schema")
    own = [k for k in schema_cache._cache if k.endswith(f":{srv.id}")]
    assert len(own) == 1
    before = [t.id for t in schema_cache._cache[own[0]][1]]
    srv.get("schema", database="dm_second", refresh=True)
    assert [t.id for t in schema_cache._cache[own[0]][1]] == before and not any("dm_second" in t for t in before)


def saved(srv, settings):
    app_db.execute("update datasources set settings = ? where id = ?", json.dumps(settings), srv.id)
    return srv.api.get(f"/datasources/{srv.id}").json()["readOnly"]


def test_changes_run_unless_the_database_is_read_only(srv):
    sql = "update place set name = 'changed' where id = 1"
    c, out = srv.agree(sql)
    assert c["database"] == "dm_own" and out["results"][0]["affected"] == 1
    c = srv.run(sql, database="dm_second")["confirm"]
    assert c["database"] == "dm_second"
    assert srv.run(sql, confirm=c["token"])["detail"]["code"] == "CONFIRM_AGAIN"  # agreed for the other database
    assert srv.value("dm_second") == "dm_second"
    c, out = srv.agree(sql, database="dm_second")
    assert out["results"][0]["affected"] == 1 and srv.value("dm_second") == "changed"
    srv.admin("update place set name = 'dm_own'", database="dm_own")
    srv.admin("update place set name = 'dm_second'", database="dm_second")
    assert srv.read_only("dm_second").json()["readOnly"] == ["dm_second"]
    [refused] = srv.run(sql, database="dm_second")["results"]
    assert refused["status"] == "error" and "dm_second" in refused["error"]["hint"] and srv.value("dm_second") == "dm_second"
    assert srv.run(sql)["confirm"]
    assert srv.read_only("dm_own").json()["readOnly"] == ["", "dm_second"]  # its name means the same as ""
    assert srv.run(sql)["results"][0]["status"] == "error"
    assert srv.read_only("dm_own", False).json()["readOnly"] == ["dm_second"]


def test_settings_of_an_earlier_version(srv):
    """It had the opposite switch, off at first: a list of the databases where changes were allowed."""
    sql, place = "update place set name = 'x' where id = 1", lambda d: bool(srv.run(sql, database=d)["confirm"])
    for old in ({}, {"currency": "EUR"}, {"allowChanges": True}, {"allowChanges": [""]}, {"allowChanges": ["", "dm_second"]}):
        assert saved(srv, old) == [] and place("") and place("dm_second"), old
    for old in ({"allowChanges": []}, {"allowChanges": False}, {"allowChanges": ["dm_second"]}):  # a person used the switch and left it off here
        assert saved(srv, old) == [""] and not place("") and place("dm_second"), old
    assert srv.read_only("", False).json()["readOnly"] == [] and place("")
    assert "allowChanges" not in srv.api.get(f"/datasources/{srv.id}").json()["settings"]
    saved(srv, {"allowChanges": []})
    srv.api.patch(f"/datasources/{srv.id}", json={"settings": {"currency": "USD"}})  # saving other settings does not lose it
    assert not place("")
    for broken in (None, True, "x", {"a": 1}):  # what nobody can read protects
        assert saved(srv, {"readOnly": broken}) == [""] and not place(""), broken
    saved(srv, {})


def test_a_change_cannot_name_a_database_that_is_read_only(srv):
    if srv.kind == "postgres":
        srv.read_only("dm_second")
        assert srv.run("drop database dm_second")["results"][0]["status"] == "error"
        return
    there = srv.table("dm_second")
    assert srv.run(f"update {there} set name = 'x' where id = 1")["confirm"]["statements"]
    srv.read_only("dm_second")
    for sql in (f"update {there} set name = 'x'", f"delete from {there}", f"drop table {there}", f"insert into {there} values (2, 'x')",
                f"insert into place select id + 1, name from {there}", "drop database dm_second"):
        [r] = srv.run(sql)["results"]
        assert r["status"] == "error" and "dm_second" in r["error"]["message"], sql
    assert srv.value("dm_second") == "dm_second"
    if srv.kind in MY:  # rows of a table there follow the rules of that database, whatever tab they come from
        assert "dm_second" in srv.post("table-rows", schema="dm_second", name="place").json()["reason"]
        assert srv.post("edits", schema="dm_second", name="place", edits=[{"type": "delete", "key": {"id": "1"}}]).status_code == 400
    srv.read_only("dm_second", False)
    srv.read_only("")
    [r] = srv.run(f"delete from {srv.table('dm_own')}", database="dm_second")["results"]
    assert r["status"] == "error" and "dm_own" in r["error"]["message"] and srv.value("dm_own") == "dm_own"


def test_rows_are_edited_in_the_database_they_came_from(srv):
    home = "dm_second" if srv.kind in MY else srv.home
    body = {"database": "dm_second", "schema": home, "name": "place",
            "edits": [{"type": "update", "key": {"id": "1"}, "set": {"name": "edited"}, "was": {"name": "dm_second"}}]}
    srv.read_only("dm_second")
    assert srv.post("edits", **body).status_code == 400
    srv.read_only("dm_second", False)
    c = srv.post("edits", **body).json()["confirm"]
    assert c["database"] == "dm_second"
    assert srv.post("edits", **body, confirm=c["token"]).status_code == 200
    assert (srv.value("dm_own"), srv.value("dm_second")) == ("dm_own", "edited")
    srv.admin("update place set name = 'dm_second'", database="dm_second")


def test_host_login_and_encryption_never_change(srv):
    cfg = ConnectionConfig.model_validate(srv.conn("dm_own", "dm_login", srv.pw))
    a, b = queries.get_connection(srv.kind, cfg), queries.get_connection(srv.kind, cfg)
    b.database = "dm_second"
    was, now = a.target(), b.target()
    assert now[2] == "dm_second" and (*was[:2], *was[3:]) == (*now[:2], *now[3:])


@pytest.mark.skipif(not URLS["mongodb"], reason="no test database set")
def test_mongodb(api):
    url, pw = URLS["mongodb"], "Aa1" + secrets.token_hex(12)
    with MongoClient(url) as admin:
        def clean():
            for d in ("dm_own", "dm_second", "dm_closed"):
                admin.drop_database(d)
            if admin.admin.command("usersInfo", "dm_login")["users"]:
                admin.admin.command("dropUser", "dm_login")
        clean()
        for d in ("dm_own", "dm_second", "dm_closed"):
            admin[d].place.insert_one({"name": d})
        admin.admin.command("createUser", "dm_login", pwd=pw, roles=[{"role": "read", "db": d} for d in ("dm_own", "dm_second")])
        host = url.rpartition("@")[2].split("/")[0]
        ds = api.post("/datasources", json={"name": "P mongo", "connector": "mongodb", "tables": ["dm_own.place"], "connection": {
            "mode": "uri", "uri": f"mongodb://dm_login:{pw}@{host}/dm_own?authSource=admin", "sslMode": "disable"}})
        assert ds.status_code == 201, ds.text
        at = f"/datasources/{ds.json()['id']}"
        try:
            found = api.get(f"{at}/databases").json()
            assert [d["name"] for d in found if not d["system"]] == ["dm_own", "dm_second"] and found[0]["own"] is True
            assert [t["id"] for t in api.get(f"{at}/schema", params={"database": "dm_second"}).json()["tables"]] == ["dm_second.place"]
            run = lambda **b: api.post(f"{at}/run", json={"runId": "m", "sql": '{"collection": "place", "pipeline": [{"$project": {"_id": 0}}]}', **b})  # noqa: E731
            assert run().json()["results"][0]["rows"] == [["dm_own"]] and run(database="dm_second").json()["results"][0]["rows"] == [["dm_second"]]
            assert run(database="dm_closed").status_code == 400
            assert api.post(f"{at}/read-only", json={"on": True}).status_code == 400
            for tried in ('{"collection": "place", "pipeline": [{"$out": "x"}]}', 'db.place.deleteMany({})', '{"delete": "place"}'):
                [r] = run(sql=tried).json()["results"]
                assert r["status"] == "error" and "only read MongoDB" in r["error"]["hint"], tried
        finally:
            api.delete(at)
            clean()
