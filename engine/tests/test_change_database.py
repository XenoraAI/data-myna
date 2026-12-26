"""One data source, first on one database and then on another: nothing of the first may be used for the second.
Needs throwaway servers, see URLS in test_editor_places.py."""
import json
import uuid
from urllib.parse import urlsplit

import pytest
import yaml
from fastapi.testclient import TestClient

import fake_ai
import main
from llm import providers
from switch_places import connection, drop, home, make, sql
from test_editor_places import URLS

NOTE, RULE = "PEOPLE-NOTE", "orders older than 2020 do not count"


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


class Shop:
    """A source on dm_one with two tables, a description, a rule and a verified question."""

    def __init__(self, api, kind: str, mode: str):
        self.api, self.kind, self.mode, h = api, kind, mode, home(kind, "dm_one")
        self.ids = [f"{h}.customers", f"{h}.orders"]
        r = api.post("/datasources", json={"name": f"Change {kind} {mode}", "connector": kind, "connection": connection(kind, "dm_one", mode), "tables": self.ids})
        assert r.status_code == 201, r.text
        self.at = f"/datasources/{r.json()['id']}"
        cat = self.cat()
        cat["tables"]["customers"]["description"], cat["rules"] = NOTE, [RULE]
        assert self.patch(semanticYaml=yaml.safe_dump(cat)).status_code == 200
        self.query = "select name from customers where id < 4321" if kind != "mongodb" else json.dumps({"collection": "customers", "pipeline": [{"$match": {"id": {"$lt": 4321}}}]})
        assert api.post(f"{self.at}/verified", json={"question": "Who?", "sql": self.query}).status_code == 204

    def now(self) -> dict:
        return self.api.get(self.at).json()

    def cat(self) -> dict:
        return yaml.safe_load(self.now()["semanticYaml"] or "") or {"tables": {}}

    def patch(self, **body):
        return self.api.patch(self.at, json=body)

    def to(self, place: str, **more):
        return self.patch(connection=connection(self.kind, place, self.mode), **more)

    def sent(self) -> str:
        """What the AI gets for a question in a chat that began on dm_one."""
        fake_ai.Handler.seen.clear()
        self.answer = self.api.post(f"{self.at}/ask", json={"question": "Top customers", "runId": uuid.uuid4().hex, "history": [{"question": "names", "sql": self.query}]}).text
        return json.dumps(fake_ai.Handler.seen[:1])


@pytest.fixture(scope="module", params=[k for k in ("postgres", "mysql", "sqlserver", "mongodb")])
def kind(request):
    if not URLS.get(request.param):
        pytest.skip("no test server")
    make(request.param)
    yield request.param
    drop(request.param)


@pytest.fixture(params=["fields", "uri"])
def shop(api, kind, request):
    s = Shop(api, kind, request.param)
    yield s
    api.delete(s.at)


def test_other_tables(shop):
    before = shop.now()
    asked = shop.to("dm_other")
    assert asked.status_code == 400 and asked.json()["detail"]["code"] == "LEAVES_TEXT"
    assert all(w in asked.json()["detail"]["message"] for w in ("dm_other", "customers", "1 verified question", "1 rule")), asked.text
    assert shop.now() == before  # nothing happens before the person agrees

    r = shop.to("dm_other", leave=True)
    assert r.status_code == 200 and r.json()["moved"] == {"database": "dm_other", "stayed": 0, "back": 0}, r.text
    now = shop.now()
    assert now["tables"] == [] and not now["semanticYaml"] and now["status"] == "Needs attention" and "to ask questions about" in now["statusMessage"]
    there = [t["id"] for t in shop.api.get(f"{shop.at}/schema").json()["tables"]]
    assert [t.split(".")[1] for t in there] == ["patients", "visits"]
    assert shop.sent() == "[]" and "Questions are paused" in shop.answer
    for path, body in (("describe", {"runId": "d"}), ("suggestions", {"runId": "s"})):
        assert shop.api.post(f"{shop.at}/{path}", json=body).status_code == 400
    assert not fake_ai.Handler.seen

    chosen = shop.patch(tables=there).json()
    assert chosen["status"] == "Connected" and chosen["statusMessage"] is None and chosen["tables"] == there
    sent = shop.sent()
    assert "patients" in sent and not any(w in sent for w in (NOTE, RULE, "Who?", "4321", "customer_id"))

    back = shop.to("dm_one", leave=True).json()
    assert back["moved"] == {"database": "dm_one", "stayed": 0, "back": 2} and back["tables"] == shop.ids and back["status"] == "Connected"
    cat = shop.cat()
    assert cat["tables"]["customers"]["description"] == NOTE and cat["rules"] == [RULE] and cat["verified_queries"][0]["question"] == "Who?"
    assert "patients" not in cat["tables"]


def test_same_names_other_columns(shop):
    r = shop.to("dm_mixed", leave=True).json()
    assert [t.split(".")[1] for t in r["tables"]] == ["orders"] and r["moved"]["stayed"] == 1 and r["status"] == "Connected"
    cat = shop.cat()
    assert list(cat["tables"]) == ["orders"] and cat["rules"] == [RULE] and not cat.get("verified_queries")
    assert "joins" not in cat["tables"]["orders"]["columns"]["customer_id"]  # to a table that is not selected
    sent = shop.sent()
    assert not any(w in sent for w in (NOTE, "Who?", "4321", "full_name"))


def test_a_copy_keeps_everything_but_the_values(shop):
    assert shop.kind == "mongodb" or set(shop.cat()["tables"]["orders"]["columns"]["state"]["values"]) == {"paid", "open"}
    r = shop.to("dm_copy")  # nothing is lost, so nothing is asked
    assert r.status_code == 200 and r.json()["moved"]["stayed"] == 2 and r.json()["status"] == "Connected", r.text
    cat = shop.cat()
    assert cat["tables"]["customers"]["description"] == NOTE and cat["rules"] == [RULE] and len(cat["verified_queries"]) == 1
    assert shop.kind == "mongodb" or set(cat["tables"]["orders"]["columns"]["state"]["values"]) == {"sent", "lost"}


def test_a_failed_change_loses_nothing(shop):
    before = shop.now()
    for connection_ in ({**connection(shop.kind, "nowhere", shop.mode)}, {**connection(shop.kind, "dm_other"), "port": "1"}):
        r = shop.patch(connection=connection_, leave=True)
        assert r.status_code == 400, r.text
        assert shop.now() == before
    sent = shop.sent()
    assert NOTE in sent and "4321" in sent


def test_another_address_of_the_same_server(shop):
    c, before = connection(shop.kind, "dm_one", shop.mode), shop.now()
    own = urlsplit(URLS[shop.kind]).hostname
    for host in ("127.0.0.1" if own == "localhost" else "localhost", own):  # there and back
        there = {**c, "host": host} if shop.mode == "fields" else {**c, "uri": c["uri"].replace(f"@{own}", f"@{host}")}
        r = shop.patch(connection=there)  # it could be another server, so everything is read again; nothing is lost
        assert r.status_code == 200 and r.json()["moved"]["stayed"] == 2 and r.json()["tables"] == before["tables"], r.text
        assert NOTE in r.json()["semanticYaml"] and "4321" in r.json()["semanticYaml"]


def test_same_database_again(shop):
    before = shop.now()
    r = shop.to("dm_one").json()
    assert r["moved"] is None and r["semanticYaml"] == before["semanticYaml"] and r["tables"] == before["tables"]


def test_refresh_says_what_is_new_and_gone(shop):
    if shop.kind == "mongodb" or shop.mode == "uri":
        pytest.skip("the tables are changed with SQL, and once is enough")
    refresh = lambda: shop.api.post(f"{shop.at}/refresh", json={}).json()  # noqa: E731
    h = home(shop.kind, "dm_one")
    assert refresh()["changes"] == {"new": [], "gone": [], "columns": []}
    try:
        sql(shop.kind, "dm_one", "create table extra (id int primary key)", "alter table customers add city varchar(20)")
        r = refresh()
        assert r["changes"] == {"new": [f"{h}.extra"], "gone": [], "columns": [{"table": f"{h}.customers", "new": ["city"], "gone": []}]}
        assert r["status"] == "Connected" and "city" in shop.cat()["tables"]["customers"]["columns"] and NOTE in r["semanticYaml"]
        assert f"{h}.extra" not in r["tables"] and "city" in shop.sent()

        rename = "exec sp_rename 'customers.name', 'title', 'COLUMN'" if shop.kind == "sqlserver" else "alter table customers rename column name to title"
        sql(shop.kind, "dm_one", "drop table extra", rename)
        r = refresh()
        assert r["changes"] == {"new": [], "gone": [f"{h}.extra"], "columns": [{"table": f"{h}.customers", "new": ["title"], "gone": ["name"]}]}
        assert r["status"] == "Needs attention" and NOTE in r["semanticYaml"]
        sent = shop.sent()  # the text is kept for the person to correct, and the AI gets only what is there
        assert "title" in sent and "4321" not in sent and "Who?" not in sent
    finally:
        drop(shop.kind)
        make(shop.kind)


@pytest.mark.parametrize("way", ["same", "back"])
def test_a_column_renamed_before_the_connection_is_saved(shop, way):
    """Saving the connection, or coming back from another database, says it and learns the new name, as Refresh does."""
    if shop.kind == "mongodb" or shop.mode == "uri":
        pytest.skip("the tables are changed with SQL, and once is enough")
    if way == "back":
        shop.to("dm_other", leave=True)
    try:
        sql(shop.kind, "dm_one", "exec sp_rename 'customers.name', 'title', 'COLUMN'" if shop.kind == "sqlserver" else "alter table customers rename column name to title")
        r = shop.to("dm_one").json()
        for r in (r, shop.api.post(f"{shop.at}/refresh", json={}).json()):
            assert r["status"] == "Needs attention" and "customers.name" in r["statusMessage"] and r["tables"] == shop.ids
            cat = yaml.safe_load(r["semanticYaml"])
            assert "title" in cat["tables"]["customers"]["columns"] and cat["tables"]["customers"]["description"] == NOTE
            assert cat["verified_queries"][0]["question"] == "Who?"  # not lost: the person corrects it
        sent = shop.sent()
        assert "title" in sent and "4321" not in sent and "Who?" not in sent
    finally:
        drop(shop.kind)
        make(shop.kind)
