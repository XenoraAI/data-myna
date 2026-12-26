"""MongoDB without a database name: the source uses every database that the login may read.
The tests with a server need MONGO_TEST_URL, a throwaway MongoDB. They make the databases dmn_* and logins, and remove them."""
import json
import secrets
import uuid
from urllib.parse import urlparse

import pymongo
import pytest
import yaml
from fastapi.testclient import TestClient

import fake_ai
import main
from adapters.mongo import READ_ALL, guard
from domain.errors import ConnectorError
from llm import providers
from semantic import catalog
from test_editor_places import URLS

ALL = {"shop.orders", "shop.a.b", "crm.orders"}


def q(collection, *pipeline, **more):
    return {**more, "collection": collection, "pipeline": list(pipeline)}


@pytest.mark.parametrize("query, allowed, db", [
    (q("orders", database="shop"), ALL, ""), (q("orders", database="crm"), ALL, ""), (q("a.b", database="shop"), ALL, ""),
    (q("orders", {"$lookup": {"from": "a.b", "as": "x", "localField": "a", "foreignField": "a"}}, database="shop"), ALL, ""),
    (q("orders"), {"shop.orders"}, "shop"), (q("orders", database="shop"), {"shop.orders"}, "shop"), (q("fs.files"), {"fs.files"}, "shop"),
])
def test_allowed(query, allowed, db):
    assert json.loads(guard(query, allowed, db)) == query


@pytest.mark.parametrize("query, allowed, db", [
    (q("orders"), ALL, ""),                                    # which one?
    (q("shop.orders"), ALL, ""), (q("orders", database="hr"), ALL, ""), (q("orders", database=""), ALL, ""), (q("orders", database=["shop"]), ALL, ""),
    (q("b", database="shop.a"), ALL, ""),                      # not split at a dot
    (q("orders", database="crm"), {"shop.orders"}, "shop"),
    (q("files", database="fs"), {"fs.files"}, "shop"),         # "fs.files" is a collection of shop
    (q("orders", {"$lookup": {"from": "a.b", "as": "x"}}, database="crm"), ALL, ""),
    (q("orders", {"$lookup": {"from": "shop.a.b", "as": "x"}}, database="crm"), ALL, ""),
    (q("orders", {"$lookup": {"from": {"db": "shop", "coll": "orders"}, "as": "x"}}, database="crm"), ALL, ""),
    (q("orders", {"$graphLookup": {"from": "a.b", "as": "x"}}, database="crm"), ALL, ""),
    (q("orders", {"$facet": {"a": [{"$lookup": {"from": "a.b", "as": "x"}}]}}, database="crm"), ALL, ""),
    (q("orders", {"$unionWith": "orders"}, database="shop"), ALL, ""),
    (q("orders", {"$out": {"db": "crm", "coll": "x"}}, database="shop"), ALL, ""),
    (q("orders", {"$merge": {"into": {"db": "crm", "coll": "x"}}}, database="shop"), ALL, ""),
])
def test_refused(query, allowed, db):
    with pytest.raises(ConnectorError):
        guard(query, allowed, db)


def test_context_moves_between_one_and_all():
    one = {"tables": {"orders": {"columns": {"who": {"joins": "fs.files._id"}}}, "fs.files": {"columns": {}}}, "metrics": {"m": {"tables": ["orders"]}},
           "verified_queries": [{"question": "?", "sql": json.dumps(q("orders"))}]}
    every = catalog.rehomed(one, "shop", "")
    assert list(every["tables"]) == ["shop.orders", "shop.fs.files"] and every["metrics"]["m"]["tables"] == ["shop.orders"]
    assert every["tables"]["shop.orders"]["columns"]["who"]["joins"] == "shop.fs.files._id"
    assert json.loads(every["verified_queries"][0]["sql"]) == q("orders", database="shop")
    assert catalog.rehomed(every, "", "shop") == one and catalog.rehomed(one, "shop", "crm") is one


# ── on a server ───────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def api():
    server = fake_ai.start()
    was = providers.PROVIDERS["anthropic"]["base_url"]
    providers.PROVIDERS["anthropic"]["base_url"] = f"http://127.0.0.1:{server.server_port}"
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        client.put("/settings/providers/anthropic", json={"apiKey": fake_ai.KEY})
        yield client
        client.delete("/settings/providers/anthropic")
    providers.PROVIDERS["anthropic"]["base_url"] = was
    server.shutdown()


class Server:
    def __init__(self, client):
        self.client, self.pw = client, secrets.token_hex(12)
        self.host, self.port = pymongo.uri_parser.parse_uri(URLS["mongodb"])["nodelist"][0]

    def login(self, user: str, **more) -> dict:
        return {"mode": "fields", "host": self.host, "port": str(self.port), "username": user, "password": self.pw, "sslMode": "disable", **more}

    def uri(self, user: str, end: str) -> dict:
        return {"mode": "uri", "uri": f"mongodb://{user}:{self.pw}@{self.host}:{self.port}{end}", "sslMode": "disable"}


@pytest.fixture(scope="module")
def server():
    if not URLS["mongodb"]:
        pytest.skip("address not set")
    with pymongo.MongoClient(URLS["mongodb"]) as c:
        s = Server(c)
        c.dmn_shop.orders.insert_many([{"city": "Oslo", "amount": 5}, {"city": "Rome", "amount": 7}])
        c.dmn_shop["eu.orders"].insert_one({"city": "Bonn", "amount": 1})
        c.dmn_crm.orders.insert_one({"client": "Ann", "phone": "555"})
        c.dmn_hr.pay.insert_one({"salary": 9})
        c.dmn_big.create_collection("c000")
        for i in range(READ_ALL + 1):
            c.dmn_big[f"c{i:03}"].insert_one({"v": i})
        two = [{"role": "read", "db": "dmn_shop"}, {"role": "read", "db": "dmn_crm"}]
        users = {"admin": {"dmn_two": two, "dmn_none": [], "dmn_big": [{"role": "read", "db": "dmn_big"}]}, "dmn_shop": {"dmn_local": ["read"]}}
        for db, some in users.items():
            for u, roles in some.items():
                c[db].command("createUser", u, pwd=s.pw, roles=roles)
        try:
            yield s
        finally:
            for db, some in users.items():
                for u in some:
                    c[db].command("dropUser", u)
            for db in ("dmn_shop", "dmn_crm", "dmn_hr", "dmn_big"):
                c.drop_database(db)


THREE = ["dmn_crm.orders", "dmn_shop.eu.orders", "dmn_shop.orders"]


def look(api, connection):
    b = {"connector": "mongodb", "connection": connection}
    r = api.post("/connections/schema", json=b)
    return api.post("/connections/test", json=b).json(), [t["id"] for t in r.json()["tables"]] if r.status_code == 200 else r.json()["detail"]


def test_which_collections_a_connection_brings(api, server):
    s = server
    for c in (s.login("dmn_two"), s.uri("dmn_two", ""), s.uri("dmn_two", "/"), s.uri("dmn_two", "/?authSource=admin")):
        test, found = look(api, c)
        assert test["ok"] and not test["needsDatabase"] and found == THREE, (test, found)
    for c in (s.login("dmn_two", database="dmn_shop"), s.uri("dmn_two", "/dmn_shop?authSource=admin"), {**s.uri("dmn_two", "/"), "chosenDatabase": "dmn_shop"},
              s.uri("dmn_local", "/dmn_shop"),  # the driver's rule: sign in where the string points
              s.uri("dmn_local", "/?authSource=dmn_shop"), s.login("dmn_local", authSource="dmn_shop")):
        test, found = look(api, c)
        assert test["ok"] and not test["needsDatabase"] and found == THREE[1:], (test, found)
    assert look(api, s.uri("dmn_two", "/dmn_shop"))[0]["error"]["code"] == "AUTH_FAILED"


def test_nothing_to_list(api, server):
    c = server.login("dmn_none")
    test, problem = look(api, c)
    assert test["ok"] and test["needsDatabase"] and problem["code"] == "DB_MISSING" and "name" in problem["hint"]
    assert api.post("/connections/databases", json={"connector": "mongodb", "connection": c}).json()["detail"]["code"] == "CANNOT_LIST"


def test_names_from_the_rights_when_listing_is_refused(api, server, monkeypatch):
    def refuse(*_, **__):
        raise pymongo.errors.OperationFailure("not authorized", 13)
    monkeypatch.setattr(pymongo.MongoClient, "list_databases", refuse)
    assert look(api, server.login("dmn_two"))[1] == THREE


def test_one_database_that_fails_does_not_stop_the_others(api, server, monkeypatch):
    real = pymongo.database.Database.list_collection_names

    def some(self, *a, **k):
        if self.name == "dmn_crm":
            raise pymongo.errors.OperationFailure("not authorized", 13)
        return real(self, *a, **k)
    monkeypatch.setattr(pymongo.database.Database, "list_collection_names", some)
    assert look(api, server.login("dmn_two"))[1] == THREE[1:]


@pytest.fixture
def every(api, server):
    r = api.post("/datasources", json={"name": f"Every {uuid.uuid4().hex[:6]}", "connector": "mongodb", "connection": server.login("dmn_two"), "tables": THREE})
    assert r.status_code == 201, r.text
    yield f"/datasources/{r.json()['id']}"
    api.delete(f"/datasources/{r.json()['id']}")


def run(api, at, query, **more):
    r = api.post(f"{at}/run", json={"sql": json.dumps(query), "runId": uuid.uuid4().hex, **more})
    return r.json()["results"][0] if r.status_code == 200 else r.json()["detail"]


def test_a_source_of_every_database(api, server, every):
    d = api.get(every).json()
    assert d["location"].endswith(", all databases") and set(yaml.safe_load(d["semanticYaml"])["tables"]) == set(THREE)
    amounts = {"$group": {"_id": None, "n": {"$sum": "$amount"}}}
    assert api.post(f"{every}/verified", json={"question": "Total?", "sql": json.dumps(q("orders", amounts, database="dmn_shop"))}).status_code == 204
    for bad in (q("orders", amounts), q("pay", database="dmn_hr"), q("orders", {"$lookup": {"from": "eu.orders", "as": "x", "pipeline": []}}, database="dmn_crm")):
        assert api.post(f"{every}/verified", json={"question": "Bad?", "sql": json.dumps(bad)}).status_code == 400, bad
    # SQL Editor: the query names its database, or the tab runs in one
    assert len(run(api, every, q("orders", database="dmn_shop"))["rows"]) == 2 and len(run(api, every, q("eu.orders", database="dmn_shop"))["rows"]) == 1
    assert len(run(api, every, q("orders"), database="dmn_crm")["rows"]) == 1
    assert "database" in json.dumps(run(api, every, q("orders")))
    assert {x["name"] for x in api.get(f"{every}/databases").json() if not x["system"]} == {"dmn_shop", "dmn_crm"}
    assert [t["id"] for t in api.get(f"{every}/schema", params={"database": "dmn_shop"}).json()["tables"]] == THREE[1:]
    # the AI is told to name it
    fake_ai.Handler.seen.clear()
    api.post(f"{every}/ask", json={"question": "Top customers", "runId": uuid.uuid4().hex, "history": [], "schemas": {every.rpartition("/")[2]: ["dmn_shop", "dmn_crm"]}})
    told = json.dumps(fake_ai.Handler.seen[:1])
    assert "EVERY query must name its database" in told and "dmn_shop.eu.orders" in told and "dmn_hr" not in told
    assert api.post(f"{every}/refresh").status_code == 200


def test_a_field_kept_from_the_ai_in_one_of_two_same_names(api, server, every):
    cat = yaml.safe_load(api.get(every).json()["semanticYaml"])
    cat["tables"]["dmn_crm.orders"]["columns"]["phone"] = {"pii": "exclude"}
    assert api.patch(every, json={"semanticYaml": yaml.safe_dump(cat)}).status_code == 200
    from routers.app import TENANT, queries
    from service.sql_query_service import checked
    ds = queries.get_database(TENANT, every.rpartition("/")[2])
    adapter = queries.get_connection(ds.connector, ds.connection)
    ctx = queries.get_semantic_layer(adapter, ds.semantic_yaml, schemas=["dmn_shop", "dmn_crm"])
    rows = lambda db: checked(ctx, adapter, guard(q("orders", database=db), ctx.allowed, "")).run
    assert "phone" not in json.loads(json.dumps(adapter.run_readonly(rows("dmn_crm"), 10)))["columns"]
    assert "city" in adapter.run_readonly(rows("dmn_shop"), 10)["columns"]


def test_from_one_database_to_all_and_back(api, server):
    r = api.post("/datasources", json={"name": "Moves", "connector": "mongodb", "connection": server.login("dmn_two", database="dmn_shop"), "tables": ["dmn_shop.orders"]})
    at = f"/datasources/{r.json()['id']}"
    try:
        cat = yaml.safe_load(api.get(at).json()["semanticYaml"])
        assert list(cat["tables"]) == ["orders"]  # as before this was possible
        cat["tables"]["orders"]["description"] = "NOTE"
        assert api.patch(at, json={"semanticYaml": yaml.safe_dump(cat)}).status_code == 200
        assert api.post(f"{at}/verified", json={"question": "All?", "sql": json.dumps(q("orders"))}).status_code == 204
        now = api.patch(at, json={"connection": server.login("dmn_two", database="")})
        assert now.status_code == 200, now.text
        cat = yaml.safe_load(now.json()["semanticYaml"])
        assert list(cat["tables"]) == ["dmn_shop.orders"] and cat["tables"]["dmn_shop.orders"]["description"] == "NOTE"
        assert json.loads(cat["verified_queries"][0]["sql"])["database"] == "dmn_shop" and now.json()["moved"]["database"] == "all databases"
        back = api.patch(at, json={"connection": server.login("dmn_two", database="dmn_shop")})
        assert back.status_code == 200, back.text
        cat = yaml.safe_load(back.json()["semanticYaml"])
        assert cat["tables"]["orders"]["description"] == "NOTE" and len(cat["verified_queries"]) == 1 and "database" not in json.loads(cat["verified_queries"][0]["sql"])
    finally:
        api.delete(at)


def test_many_collections_are_read_when_they_are_needed(api, server):
    b = {"connector": "mongodb", "connection": server.login("dmn_big")}
    tables = api.post("/connections/schema", json=b).json()["tables"]
    assert len(tables) == READ_ALL + 1 and not any(t["read"] or t["columns"] for t in tables)
    r = api.post("/datasources", json={**b, "name": "Big", "tables": ["dmn_big.c001"]})
    at = f"/datasources/{r.json()['id']}"
    try:
        assert list(yaml.safe_load(api.get(at).json()["semanticYaml"])["tables"]["dmn_big.c001"]["columns"]) == ["_id", "v"]
        read = lambda: {t["id"] for t in api.get(f"{at}/schema").json()["tables"] if t["read"]}
        assert read() == {"dmn_big.c001"}
        assert [c["name"] for c in api.get(f"{at}/fields", params={"table": "dmn_big.c002"}).json()["columns"]] == ["_id", "v"]
        assert read() == {"dmn_big.c001", "dmn_big.c002"}
        l = api.get(f"{at}/context").json()
        l["context"]["tables"]["dmn_big.c003"] = {}
        assert api.put(f"{at}/context", json={"saved": l["text"], "base": l["text"], "context": l["context"]}).status_code == 200
        assert list(yaml.safe_load(api.get(at).json()["semanticYaml"])["tables"]["dmn_big.c003"]["columns"]) == ["_id", "v"]
        changes = api.post(f"{at}/refresh").json()["changes"]
        assert not changes["new"] and not changes["gone"] and not changes["columns"], changes
        assert api.get(f"{at}/fields", params={"table": "dmn_big.nope"}).status_code == 400
    finally:
        api.delete(at)


# ── "/admin" at the end of a connection string ────────────────────────────

def test_admin_in_the_string_is_where_to_sign_in(api, server):
    for end in ("/admin", "/admin?retryWrites=true"):
        test, found = look(api, server.uri("dmn_two", end))
        assert test["ok"] and found == THREE, (end, test, found)
    test, found = look(api, {**server.uri("dmn_two", "/admin"), "chosenDatabase": "dmn_crm"})
    assert test["ok"] and found == ["dmn_crm.orders"]


def test_collections_that_somebody_made_in_admin_are_there_too(api, server):
    with pymongo.MongoClient(URLS["mongodb"]) as c:
        c.admin.dmn_notes.insert_one({"v": 1})
        try:
            root = {"mode": "uri", "uri": urlparse(URLS["mongodb"])._replace(path="", query="").geturl() + "/admin", "sslMode": "disable"}
            found = look(api, root)[1]
            assert "admin.dmn_notes" in found and "dmn_shop.orders" in found and not any(t.startswith("admin.system.") for t in found)
        finally:
            c.admin.drop_collection("dmn_notes")


def saved_before(at, tables: str):
    """As an earlier version saved it: only the database admin."""
    from repository import datasource_repo
    from routers.app import TENANT
    ds_id = at.rpartition("/")[2]
    row = datasource_repo.get(TENANT, ds_id)
    cfg = {k: v for k, v in row["config"].items() if k != "adminSignsIn"}
    datasource_repo.update(TENANT, ds_id, {"config": cfg, "semantic_yaml": tables, "tables": ["admin.dmn_notes"] if tables else []})


@pytest.mark.parametrize("how", ["refresh", "save"])
def test_a_saved_source_with_admin_gets_every_database_and_keeps_its_selection(api, server, how):
    with pymongo.MongoClient(URLS["mongodb"]) as c:
        c.admin.dmn_notes.insert_one({"v": 1})
        uri = {"mode": "uri", "uri": urlparse(URLS["mongodb"])._replace(path="", query="").geturl() + "/admin", "sslMode": "disable"}
        r = api.post("/datasources", json={"name": f"Old {how}", "connector": "mongodb", "connection": uri, "tables": []})
        at = f"/datasources/{r.json()['id']}"
        try:
            saved_before(at, "tables:\n  dmn_notes:\n    description: NOTE\n    columns:\n      _id: {type: objectId}\n      v: {type: int}\n")
            assert [t["id"] for t in api.get(f"{at}/schema", params={"refresh": True}).json()["tables"] if not t["name"].startswith("system.")] == ["admin.dmn_notes"]  # until then as it was
            now = api.post(f"{at}/refresh") if how == "refresh" else api.patch(at, json={"connection": {"mode": "uri", "uri": ""}})
            assert now.status_code == 200, now.text
            now = now.json()
            assert now["tables"] == ["admin.dmn_notes"] and now["status"] == "Connected" and now["location"].endswith(", all databases") and now["moved"]
            assert yaml.safe_load(now["semanticYaml"])["tables"]["admin.dmn_notes"]["description"] == "NOTE"
            assert "dmn_shop.orders" in [t["id"] for t in api.get(f"{at}/schema").json()["tables"]]
        finally:
            api.delete(at)
            c.admin.drop_collection("dmn_notes")
