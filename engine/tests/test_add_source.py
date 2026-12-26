"""A data source is saved after its first step, and its tables are selected afterwards."""
import uuid

import pytest
from fastapi.testclient import TestClient

import main
from test_editor_places import URLS


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.mark.parametrize("kind", ["postgres", "mongodb"])
def test_saved_before_tables_are_selected(api, kind):
    if not URLS[kind]:
        pytest.skip("address not set")
    connection = {"mode": "uri", "uri": URLS[kind].replace("/?", "/dmn_steps?"), "sslMode": "disable"}
    r = api.post("/datasources", json={"name": f"Steps {uuid.uuid4().hex[:6]}", "connector": kind, "connection": connection, "tables": [], "readOnly": True})
    assert r.status_code == 201, r.text
    at = f"/datasources/{r.json()['id']}"
    try:
        s = api.get(at).json()
        assert s["status"] == "Needs attention" and s["statusMessage"].startswith("Not finished yet. Select ") and s["tables"] == []
        assert s["readOnly"] == [""] and connection["uri"] not in str(s)
        assert api.get(f"{at}/context").json()["context"]["tables"] == {}
        asked = api.post(f"{at}/ask", json={"question": "How many?", "runId": uuid.uuid4().hex, "history": []})
        assert "NO_TABLES" in asked.text or "Select" in asked.text, asked.text
        assert api.post(f"{at}/refresh").json()["status"] == "Needs attention"
    finally:
        assert api.delete(at).status_code == 204


def test_a_connection_that_fails_saves_nothing(api):
    before = api.get("/datasources").json()
    connection = {"mode": "fields", "host": "127.0.0.1", "port": "1", "username": "ann", "password": "x"}
    assert api.post("/datasources", json={"name": "No", "connector": "postgres", "connection": connection, "tables": []}).status_code == 400
    assert api.get("/datasources").json() == before
