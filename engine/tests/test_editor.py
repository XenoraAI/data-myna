"""The SQL Editor on the sample files: format, plan, export, and that files stay read-only."""
import json
import re
import uuid
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

import main
from domain.models import read_only
from files import export
from routers.app import editor

SRC = Path(main.__file__).parent


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client


@pytest.fixture(scope="module")
def shop(api):
    made = api.post("/datasources/sample")
    if made.status_code == 201:
        yield made.json()["id"]
        api.delete(f"/datasources/{made.json()['id']}")
        return
    yield next(s["id"] for s in api.get("/datasources").json() if s["name"].startswith("Sample"))  # test_app.py made it


def post(api, shop, path, /, **b):
    return api.post(f"/datasources/{shop}/{path}", json={"runId": uuid.uuid4().hex, **b})


def test_only_the_editor_can_open_a_connection_that_writes():
    """Every other part of the engine, the AI's above all, has only run_readonly."""
    for f in SRC.rglob("*.py"):
        text, name = f.read_text(), f.relative_to(SRC).as_posix()
        if name not in ("service/editor_service.py", "adapters/changes.py"):
            assert not re.search(r"adapters\.changes|import changes|Changes\(", text), name
        if name != "adapters/changes.py":
            assert "(readonly=False" not in text, name
        if name != "routers/editor.py":
            assert not re.search(r"editor\.(run|edit_rows)", text), name


def test_mongodb_stays_read_only_and_only_the_switch_changes_that_for_files(api, shop):
    assert read_only("mongodb", {}) == read_only("mongodb", {"allowChanges": True}) == read_only("mongodb", {"readOnly": []}) == [""]
    assert read_only("files", {}) == []
    assert api.post(f"/datasources/{shop}/read-only", json={"on": True}).json()["readOnly"] == [""]
    assert api.patch(f"/datasources/{shop}", json={"settings": {"readOnly": []}}).json()["readOnly"] == [""]
    [r] = post(api, shop, "run", sql="delete from orders").json()["results"]
    assert r["status"] == "error" and "Read-only is on" in r["error"]["hint"]
    assert api.post(f"/datasources/{shop}/read-only", json={"on": False}).json()["readOnly"] == []


def test_files_show_their_tables_too(api, shop):
    for sql in ("show tables", "describe orders", "explain select * from orders"):
        [r] = post(api, shop, "run", sql=sql).json()["results"]
        assert r["status"] == "ok" and r["rows"], sql
    [r] = post(api, shop, "run", sql="explain analyze delete from orders").json()["results"]
    assert r["status"] == "error"


def test_nothing_runs_when_one_statement_may_not(api, shop):
    out = post(api, shop, "run", sql="select 1; attach 'x.db' as x; select 2").json()
    assert [r["status"] for r in out["results"]] == ["skipped", "error", "skipped"]


def test_places_count_like_javascript(api, shop):
    sql = "select '😀😀' as x; select colum from orders"
    js = lambda i: len(sql[:i].encode("utf-16-le")) // 2  # noqa: E731
    out = post(api, shop, "run", sql=sql, at=js(sql.index("colum"))).json()
    [r] = out["results"]
    assert r["start"] == js(sql.index("select colum")) and r["position"] == js(sql.index("colum"))
    [r] = post(api, shop, "run", sql="select * frm orders where").json()["results"]
    assert r["position"] is not None and r["position"] >= 9


def test_format(api, shop):
    fmt = lambda sql: api.post(f"/datasources/{shop}/format", json={"sql": sql}).json()  # noqa: E731
    out = fmt("-- first\nselect a,b from t where x=1; -- between\n\nselect /* keep */ 2 as b;")
    assert "SELECT\n  a,\n  b\nFROM t" in out["sql"] and all(c in out["sql"] for c in ("-- first", "-- between", "keep")) and not out["skipped"]
    assert fmt("selec from; select 1") == {"sql": "selec from; SELECT\n  1", "skipped": 1}
    assert fmt(out["sql"])["sql"] == out["sql"]


def test_plan_structure_and_objects(api, shop):
    assert post(api, shop, "plan", sql="select count(*) from orders").json()["rows"]
    assert post(api, shop, "plan", sql="analyze select 1").status_code == 400
    s = api.get(f"/datasources/{shop}/structure", params={"schema": "main", "name": "orders"}).json()
    assert s["create"].startswith("CREATE TABLE") and not s["createIsBuilt"] and s["columns"]
    assert api.get(f"/datasources/{shop}/objects/indexes").json() == []


ROWS = [[1, "=1+1", None, True, 12345678901234567890], [2, "a\"b,\nç", 1.5, False, 2]]


@pytest.mark.parametrize("kind", ["csv", "json", "xlsx"])
def test_export_of_loaded_rows(api, shop, tmp_path, kind):
    f = tmp_path / f"out.{kind}"
    f.write_text("old")
    r = post(api, shop, "export", path=str(f), columns=["id", "text", "n", "ok", "big"], rows=ROWS)
    assert json.loads(r.text.splitlines()[-1]) == {"rows": 2}
    if kind == "csv":
        assert f.read_text("utf-8-sig") == 'id,text,n,ok,big\n1,\'=1+1,,true,12345678901234567890\n2,"a""b,\nç",1.5,false,2\n'
    elif kind == "json":
        assert json.loads(f.read_text())[0] == {"id": 1, "text": "=1+1", "n": None, "ok": True, "big": 12345678901234567890}
    else:
        got = [list(x) for x in openpyxl.load_workbook(f)["Result"].iter_rows()]
        assert got[1][1].value == "=1+1" and got[1][1].data_type == "s" and got[1][4].value == "12345678901234567890" and got[2][2].value == 1.5
    assert [p.name for p in tmp_path.iterdir()] == [f.name]


def test_export_of_every_row(api, shop, tmp_path):
    f = tmp_path / "all.csv"
    r = post(api, shop, "export", path=str(f), sql="select 1; select range as n from range(50000)", at=12)
    assert json.loads(r.text.splitlines()[-1]) == {"rows": 50000} and len(f.read_text().splitlines()) == 50001


def test_export_writes_whole_files_of_its_own_kinds_only(api, shop, tmp_path):
    for path in (tmp_path / ".zshrc", tmp_path / "x.sh", Path("rel.csv"), tmp_path / "no" / "x.csv"):
        assert '"error"' in post(api, shop, "export", path=str(path), columns=["a"], rows=[[1]]).text
    f = tmp_path / "keep.csv"
    f.write_text("old")
    api.post("/cancel/early")
    r = post(api, shop, "export", path=str(f), sql="select range from range(50000)", runId="early")
    assert "CANCELLED" in r.text and f.read_text() == "old" and len(list(tmp_path.iterdir())) == 1


def test_exact_numbers():
    assert export._exact(Decimal("12.50")) == 12.5 and export._exact(Decimal("0.1234567890123456789")) == "0.1234567890123456789"


def test_confirmations_do_not_pile_up():
    assert len(editor._pending) < 50


def test_says_when_there_are_more_rows(api, shop):
    for sql, n, more in (("select range from range(11)", 10, True), ("select range from range(10)", 10, False), ("select range from range(99) limit 10", 10, False)):
        [r] = post(api, shop, "run", sql=sql, maxRows=10).json()["results"]
        assert (len(r["rows"]), r["rowCount"], r["truncated"]) == (n, n, more), sql
