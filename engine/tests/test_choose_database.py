"""Connecting without a database name, and choosing it from the list afterwards. The tests with a server use the
addresses of test_editor_places.py."""
import socket

import pytest
from fastapi.testclient import TestClient
from psycopg import OperationalError

import main
from adapters.factory import get_adapter
from domain.errors import ConnectionFailed
from domain.models import ConnectionConfig
from test_editor_places import URLS, Server

KINDS = {"postgres": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB", "sqlserver": "SQL Server", "mongodb": "MongoDB"}


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.mark.parametrize("mode", ["fields", "uri"])
@pytest.mark.parametrize("kind", KINDS)
def test_nothing_listens_on_this_computer(api, kind, mode):
    with socket.socket() as s:  # a port that was just free
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    c = {"mode": "fields", "host": "localhost", "port": str(port), "username": "u", "password": "p", "sslMode": "prefer"}
    scheme = {"postgres": "postgresql", "sqlserver": "mssql"}.get(kind, kind)
    c = {"mode": "uri", "uri": f"{scheme}://u:p@localhost:{port}", "connectTimeoutSec": 2} if mode == "uri" else c
    out = api.post("/connections/test", json={"connector": kind, "connection": c}).json()
    assert out["ok"] is False
    assert out["error"]["hint"] == (f"Nothing is listening on localhost port {port}. Check that {KINDS[kind]} is running. "
                                    "If it runs in Docker, check that Docker and the container are started.")


@pytest.mark.parametrize("kind", [k for k in KINDS if k != "mongodb"])  # it would sign in, and use every database
def test_a_source_needs_a_database(api, kind):
    scheme = {"postgres": "postgresql", "sqlserver": "mssql"}.get(kind, kind)
    for c in ({"mode": "fields", "host": "localhost", "username": "u", "password": "p"}, {"mode": "uri", "uri": f"{scheme}://u:p@localhost"}):
        for path, more in (("/connections/schema", {}), ("/datasources", {"name": "x", "tables": ["a.b"]})):
            r = api.post(path, json={"connector": kind, "connection": c, **more})
            assert r.status_code == 400 and r.json()["detail"]["code"] == "DB_MISSING", r.text


@pytest.mark.parametrize("kind, uri", [("postgres", "postgresql://u:p@db.example.com:1/old?sslmode=require"), ("mysql", "mysql://u:p@db.example.com:1"),
                                       ("sqlserver", "Server=db.example.com,1;User ID=u;Password=p;Encrypt=True")])
def test_the_chosen_database_replaces_only_the_name(kind, uri):
    a, b = (get_adapter(kind, ConnectionConfig(mode="uri", uri=uri, chosen_database=d)) for d in ("", "x' host=evil"))
    was, now = a.target(), b.target()
    assert now[2] == "x' host=evil" and (*was[:2], *was[3:]) == (*now[:2], *now[3:])
    assert b.uri_display().endswith("/x' host=evil") and "p@" not in b.uri_display()


def test_postgres_signs_in_where_it_may(monkeypatch):
    a = get_adapter("postgres", ConnectionConfig(host="localhost", username="ann", password="p"))
    tried = []

    def connect(readonly=True, timeout_ms=None):
        tried.append(a.target()[2])
        raise OperationalError({"postgres": 'permission denied for database "postgres"', "ann": 'database "ann" does not exist',
                                "template1": 'no pg_hba.conf entry for host "::1", user "ann", database "template1"'}[tried[-1]])
    monkeypatch.setattr(a, "connect", connect)
    with pytest.raises(ConnectionFailed) as e:
        a.sign_in()
    assert tried == ["postgres", "ann", "template1"] and e.value.code == "DB_MISSING" and a.database == ""
    tried.clear()

    def wrong(readonly=True, timeout_ms=None):
        tried.append(a.target()[2])
        raise OperationalError('password authentication failed for user "ann"')
    monkeypatch.setattr(a, "connect", wrong)
    with pytest.raises(ConnectionFailed) as e:
        a.sign_in()
    assert tried == ["postgres"] and e.value.code == "AUTH_FAILED"  # a wrong password is sent once


@pytest.fixture(scope="module", params=[k for k in URLS if k != "mongodb"])
def server(api, request):
    if not URLS[request.param]:
        pytest.skip("address not set")
    s = Server(api, request.param)
    yield s
    api.delete(f"/datasources/{s.id}")
    s.clean()


@pytest.mark.parametrize("mode", ["fields", "uri"])
def test_connect_then_choose(api, server, mode):
    uri = server.conn("", "dm_login", server.pw)["uri"].rstrip("/")
    host, _, port = uri.rpartition("@")[2].partition(":")
    c = {"mode": mode, "sslMode": "prefer", **({"uri": uri} if mode == "uri" else {"host": host, "port": port, "username": "dm_login", "password": server.pw})}
    body = {"connector": server.kind, "connection": c}
    test = api.post("/connections/test", json=body).json()
    steps = {s["id"]: s["state"] for s in test["steps"]}
    assert test["ok"] and test["needsDatabase"] and steps["auth"] == "passed" and steps["catalog"] == steps["perm"] == "skipped"
    found = [d["name"] for d in api.post("/connections/databases", json=body).json() if not d["system"]]
    assert {"dm_own", "dm_second"} <= set(found) and "dm_closed" not in found
    c = {**c, "database" if mode == "fields" else "chosenDatabase": "dm_second"}
    body = {"connector": server.kind, "connection": c}
    assert api.post("/connections/test", json=body).json()["needsDatabase"] is False
    tables = [t["id"] for t in api.post("/connections/schema", json=body).json()["tables"]]
    made = api.post("/datasources", json={**body, "name": f"C {server.kind} {mode}", "tables": [t for t in tables if t.endswith(".place")][:1]})
    assert made.status_code == 201, made.text
    at = f"/datasources/{made.json()['id']}"
    try:
        run = lambda: api.post(f"{at}/run", json={"sql": "select name from place", "runId": "c"}).json()["results"][0]["rows"]  # noqa: E731
        assert made.json()["location"].endswith("/dm_second") and run() == [["dm_second"]]
        assert next(d["name"] for d in api.get(f"{at}/databases").json() if d["own"]) == "dm_second"
        # Another database later, without typing the password again; and never none.
        saved = api.get(at).json()["connection"]
        assert api.post(f"{at}/read-only", json={"on": True}).json()["readOnly"] == [""]
        moved = api.patch(at, json={"connection": {**saved, "database" if mode == "fields" else "chosenDatabase": "dm_own"}})
        assert moved.status_code == 200 and moved.json()["readOnly"] == ["dm_second"] and run() == [["dm_own"]]  # the switch belongs to the database
        change = lambda **b: api.post(f"{at}/run", json={"sql": "update place set name = 'x' where id = 1", "runId": "c", **b}).json()["confirm"]  # noqa: E731
        assert change() and not change(database="dm_second")
        back = api.patch(at, json={"connection": saved})
        assert back.json()["readOnly"] == [""] and not change() and change(database="dm_own")
        moved = api.patch(at, json={"connection": {**saved, "database" if mode == "fields" else "chosenDatabase": "dm_own"}})
        # The table list follows: the one with the same name stays chosen, under its id in the new database.
        there = [t["id"] for t in api.get(f"{at}/schema").json()["tables"]]
        assert moved.json()["status"] == "Connected" and moved.json()["tables"] == [t for t in there if t.endswith(".place")][:1]
        # A database without that table: saved, and it says that tables must be chosen again.
        empty = {"postgres": "template1", "sqlserver": "tempdb"}.get(server.kind, "information_schema")
        gone = api.patch(at, json={"connection": {**saved, "database" if mode == "fields" else "chosenDatabase": empty}}).json()
        assert gone["status"] == "Needs attention" and gone["tables"] == [] and "to ask questions about" in gone["statusMessage"], gone
        api.patch(at, json={"connection": {**saved, "database" if mode == "fields" else "chosenDatabase": "dm_own"}})
        r = api.patch(at, json={"connection": {**saved, "database": "", "chosenDatabase": ""}})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "DB_MISSING" and run() == [["dm_own"]]
        elsewhere = {**saved, "host": "127.0.0.2"} if mode == "fields" else {**saved, "uri": uri.replace(server.pw, "")}
        assert api.post("/connections/databases", json={"connector": server.kind, "connection": elsewhere, "datasourceId": made.json()["id"]}).status_code == 400
    finally:
        api.delete(at)


def test_a_login_that_may_not_list(api, monkeypatch):
    def refuse(self):
        raise ConnectionFailed("AUTH_FAILED", "not authorized on admin to execute command")
    monkeypatch.setattr("adapters.mongo.MongoAdapter.databases", refuse)
    r = api.post("/connections/databases", json={"connector": "mongodb", "connection": {"host": "localhost"}})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "CANNOT_LIST" and r.json()["detail"]["hint"] == "Enter the database name."


@pytest.mark.parametrize("mode", ["fields", "uri"])
def test_mongodb_connect_then_choose(api, mode):
    if not URLS["mongodb"]:
        pytest.skip("address not set")
    import pymongo
    u = pymongo.uri_parser.parse_uri(URLS["mongodb"])
    (host, port), user, pw = u["nodelist"][0], u["username"], u["password"]
    base = f"mongodb://{user}:{pw}@{host}:{port}/?authSource=admin"
    c = {"mode": mode, "sslMode": "disable", **({"uri": base} if mode == "uri" else {"host": host, "port": str(port), "username": user, "password": pw})}
    with pymongo.MongoClient(base) as client:
        try:
            client["dm_pick"]["city"].insert_one({"name": "Oslo"})
            body = {"connector": "mongodb", "connection": c}
            test = api.post("/connections/test", json=body).json()
            assert test["ok"] and not test["needsDatabase"], test  # without a name: every database
            assert {"name": "dm_pick", "system": False} in api.post("/connections/databases", json=body).json()
            assert "dm_pick.city" in [t["id"] for t in api.post("/connections/schema", json=body).json()["tables"]]
            body["connection"] = {**c, "database" if mode == "fields" else "chosenDatabase": "dm_pick"}
            assert [t["id"] for t in api.post("/connections/schema", json=body).json()["tables"]] == ["dm_pick.city"]
            made = api.post("/datasources", json={**body, "name": f"M {mode}", "tables": ["dm_pick.city"]})
            assert made.status_code == 201 and made.json()["location"].endswith("/dm_pick"), made.text
            api.delete(f"/datasources/{made.json()['id']}")
        finally:
            client.drop_database("dm_pick")
