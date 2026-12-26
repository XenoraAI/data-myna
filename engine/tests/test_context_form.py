"""Tables and what they mean, saved together from a form: only what a person changed is different afterwards."""
import time

import pytest
import yaml

import main
import switch_places as places
from domain.models import Column, Table
from fastapi.testclient import TestClient
from routers.app import sources
from semantic import catalog, editing
from test_cross_sources import CRM, SHOP, files
from test_describe import Ai
from test_editor_places import URLS

TEXT = """# About this shop
database: main
tables:
  # the main table
  shop:
    description: 'Orders #1'   # asked Ann
    synonyms: [sales]
    owner: Ann
    columns:
      client: {description: Who, values: {1: big, 2: small, false: other}, joins: crm.customer_no}
      # in euros
      amount:
        description: Euros
        pii: none
      buyer: {description: ''}
  crm:
    description:
    columns:
      customer_no: {description: Number}
      city:
metrics:
  revenue: {description: Sold, sql: sum(amount), tables: [shop], note: 2026-01-01}
rules:
- revenue: leaves out returns
- Weeks start on Monday
aliases: {NY: 1}
verified_queries:
- question: How many?
  sql: select count(*) from shop
"""


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.fixture
def shop(api, tmp_path):
    i = files(api, tmp_path, "Shop", SHOP)
    crm = tmp_path / "crm.csv"
    crm.write_text(CRM)
    [t] = api.post("/files/preview", json={"path": str(crm)}).json()
    assert api.post(f"/datasources/{i}/files", json={"items": [{k: t[k] for k in ("path", "file", "sheet", "delimiter", "encoding", "table")}]}).status_code == 200
    r = api.patch(f"/datasources/{i}", json={"semanticYaml": TEXT})
    assert r.status_code == 200, r.text
    yield i
    api.delete(f"/datasources/{i}")


def load(api, i):
    return api.get(f"/datasources/{i}/context").json()


def save(api, i, was, context, **more):
    return api.put(f"/datasources/{i}/context", json={"saved": was["text"], "base": was["text"], "context": context, **more})


def test_opening_and_saving_changes_nothing(api, shop):
    was = load(api, shop)
    assert was["context"]["tables"]["shop"]["columns"]["client"]["values"] == {"1": "big", "2": "small", "false": "other"}
    assert save(api, shop, was, was["context"]).json()["semanticYaml"] == TEXT


def test_one_change_leaves_every_other_line_and_comment(api, shop):
    was = load(api, shop)
    ctx = was["context"]
    ctx["tables"]["shop"]["description"] = "Orders"
    ctx["tables"]["shop"]["columns"]["client"]["values"]["1"] = "large"
    ctx["tables"]["crm"]["columns"]["city"] = {"description": "Where: they live"}
    ctx["rules"].append("New: rule")
    out = save(api, shop, was, ctx)
    assert out.status_code == 200, out.text
    now = out.json()["semanticYaml"]
    want = yaml.safe_load(TEXT)
    want["tables"]["shop"]["description"] = "Orders"
    want["tables"]["shop"]["columns"]["client"]["values"][1] = "large"
    want["tables"]["crm"]["columns"]["city"] = {"description": "Where: they live"}
    want["rules"].append("New: rule")
    assert yaml.safe_load(now) == want
    for line in ("# About this shop", "  # the main table", "    description: Orders   # asked Ann", "      # in euros", "    owner: Ann"):
        assert line in now.splitlines()
    assert len(set(TEXT.splitlines()) - set(now.splitlines())) <= 4


def test_an_unselected_table_keeps_its_text_out_of_use(api, shop):
    was = load(api, shop)
    crm = was["context"]["tables"].pop("crm")
    out = save(api, shop, was, was["context"]).json()
    assert out["tables"] == ["main.shop"] and "customer_no: {" not in out["semanticYaml"]
    now = load(api, shop)
    assert now["kept"]["crm"]["columns"] == {**crm["columns"], "city": {}}
    now["context"]["tables"]["crm"] = now["kept"]["crm"]
    out = save(api, shop, now, now["context"]).json()
    assert set(out["tables"]) == {"main.shop", "main.crm"}
    again = yaml.safe_load(out["semanticYaml"])["tables"]["crm"]
    assert again["columns"]["customer_no"]["description"] == "Number" and "mail" not in again["columns"]  # hidden before, hidden now
    assert load(api, shop)["kept"] == {}


def test_text_that_was_removed_by_hand_is_kept_too(api, shop):
    cat = yaml.safe_load(TEXT)
    del cat["tables"]["crm"]
    api.patch(f"/datasources/{shop}", json={"semanticYaml": yaml.safe_dump(cat)})
    assert "crm" in load(api, shop)["kept"]
    out = api.patch(f"/datasources/{shop}", json={"tables": ["main.shop", "main.crm"]}).json()
    assert yaml.safe_load(out["semanticYaml"])["tables"]["crm"]["columns"]["customer_no"]["description"] == "Number"


def test_a_new_table_gets_its_columns_and_values(api, shop):
    cat = yaml.safe_load(TEXT)
    del cat["tables"]["crm"]
    api.patch(f"/datasources/{shop}", json={"semanticYaml": yaml.safe_dump(cat)})
    from repository import db
    db.execute("delete from unselected_text")
    was = load(api, shop)
    was["context"]["tables"]["crm"] = {"description": "Customers", "columns": {"city": {"description": "Home"}}}
    out = yaml.safe_load(save(api, shop, was, was["context"]).json()["semanticYaml"])["tables"]["crm"]
    assert out["description"] == "Customers" and out["columns"]["city"]["description"] == "Home" and set(out["columns"]) == {"customer_no", "city", "mail"}


def test_a_change_from_elsewhere_is_not_overwritten(api, shop):
    was = load(api, shop)
    api.post(f"/datasources/{shop}/hints", json={"text": "From the Quality page"})
    was["context"]["tables"]["shop"]["description"] = "Mine"
    r = save(api, shop, was, was["context"])
    assert r.status_code == 400 and r.json()["detail"]["code"] == "CONFLICT"
    assert "From the Quality page" in load(api, shop)["text"]


def test_a_lost_comment_is_asked_about(api, shop):
    was = load(api, shop)
    del was["context"]["tables"]["shop"]["columns"]["amount"]
    del was["context"]["tables"]["shop"]["columns"]["client"]
    del was["context"]["tables"]["shop"]["columns"]["buyer"]
    del was["context"]["metrics"]["revenue"]
    r = save(api, shop, was, was["context"])
    assert r.status_code == 400 and r.json()["detail"]["code"] == "LOSES_COMMENTS", r.text
    assert save(api, shop, was, was["context"], lose=True).status_code == 200


def test_no_table_and_errors_are_refused(api, shop):
    was = load(api, shop)
    assert save(api, shop, was, {**was["context"], "tables": {}}).json()["detail"]["code"] == "NO_TABLES"
    was["context"]["metrics"]["revenue"]["tables"] = ["nope"]
    assert "unknown table nope" in save(api, shop, was, was["context"]).json()["detail"]["message"]
    assert load(api, shop)["text"] == TEXT


def test_between_the_form_and_the_text(api, shop):
    was = load(api, shop)
    was["context"]["tables"]["shop"]["description"] = "Mine"
    text = api.post(f"/datasources/{shop}/context/text", json={"base": was["text"], "context": was["context"]}).json()["text"]
    assert "description: Mine   # asked Ann" in text and load(api, shop)["text"] == TEXT  # nothing is saved
    form = api.post(f"/datasources/{shop}/context/form", json={"text": text}).json()
    assert form["context"] == was["context"]
    bad = api.post(f"/datasources/{shop}/context/form", json={"text": "tables: ["})
    assert bad.status_code == 400 and "line" in bad.json()["detail"]["message"]
    r = api.put(f"/datasources/{shop}/context", json={"saved": TEXT, "base": text})
    assert r.status_code == 200 and r.json()["semanticYaml"] == text


def test_one_table_is_described_and_comments_stay(api, shop, monkeypatch):
    monkeypatch.setattr(sources.enricher, "llm", ai := Ai())
    out = api.post(f"/datasources/{shop}/describe", json={"runId": "one", "tables": ["shop"]}).json()
    assert [d["table"] for d in out["described"]] == ["shop"] and not out["complete"]
    assert "customer_no" not in ai.prompts[0] and "# in euros" in out["semanticYaml"]


def test_the_joins_of_a_new_table_are_found():
    a = Table("s.a", "s", "a", "table", 1, columns=[Column("b_id", "int", "number", foreignKey={"table": "s.b", "column": "id"})])
    b = Table("s.b", "s", "b", "table", 1, columns=[Column("id", "int", "number", isPrimaryKey=True)])
    cat = {"tables": {"a": {"columns": {"b_id": {"description": "x"}}}, "b": {"columns": {"id": {}}}}}
    catalog.join_new(cat, [a, b], "s", ["b"])
    assert cat["tables"]["a"]["columns"]["b_id"] == {"description": "x", "joins": "b.id"}


def test_a_large_source_is_quick():
    cat = {"database": "x", "tables": {f"t{i}": {"description": "", "synonyms": [], "columns": {f"c{k}": {"description": ""} for k in range(12)}} for i in range(500)}}
    text = catalog.dump(cat)
    new = catalog.parse(text)
    new["tables"]["t250"]["columns"]["c3"]["description"] = "Changed"
    began = time.monotonic()
    out = editing.edited(text, new)
    print("seconds", time.monotonic() - began)
    assert len(set(out.splitlines()) - set(text.splitlines())) == 1


@pytest.mark.parametrize("kind", list(URLS))
def test_a_database(api, kind):
    if not URLS[kind]:
        pytest.skip("no test server")
    places.make(kind)
    home, i = places.home(kind, "dm_one"), None
    try:
        r = api.post("/datasources", json={"name": f"Form {kind}", "connector": kind, "connection": places.connection(kind, "dm_one"), "tables": [f"{home}.orders"]})
        assert r.status_code == 201, r.text
        i = r.json()["id"]
        # The second table gets a draft, and the foreign key of the first one now leads to it.
        was = load(api, i)
        was["context"]["tables"]["customers"] = {"columns": {"name": {"description": "Full name"}}}
        out = save(api, i, was, was["context"])
        assert out.status_code == 200, out.text
        tables = yaml.safe_load(out.json()["semanticYaml"])["tables"]
        assert tables["customers"]["columns"]["name"]["description"] == "Full name" and "status" in tables["customers"]["columns"]
        if kind != "mongodb":
            assert tables["orders"]["columns"]["customer_id"]["joins"] == "customers.id" and tables["customers"]["columns"]["status"]["values"]
        # Unselected, then another database, and back: the text is still kept, and still not selected.
        now = load(api, i)
        del now["context"]["tables"]["customers"]
        assert save(api, i, now, now["context"]).status_code == 200
        for place in ("dm_other", "dm_one"):
            r = api.patch(f"/datasources/{i}", json={"connection": places.connection(kind, place), "leave": True})
            assert r.status_code == 200, r.text
            assert ("customers" in load(api, i)["kept"]) == (place == "dm_one")
        assert r.json()["tables"] == [f"{home}.orders"] and "Full name" not in r.json()["semanticYaml"]
    finally:
        if i:
            api.delete(f"/datasources/{i}")
        places.drop(kind)
