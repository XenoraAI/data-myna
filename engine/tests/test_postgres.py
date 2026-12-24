"""Against a real server: PG_TEST_URL=postgres://user:pw@localhost:5432/db pytest tests/test_postgres.py"""
import os
import threading
import time

import psycopg
import pytest
from conftest import One
from fastapi.testclient import TestClient

import main

URL = os.getenv("PG_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="PG_TEST_URL not set")


@pytest.fixture(scope="module")
def api():
    with psycopg.connect(URL) as c:
        c.execute("drop schema if exists dm_test cascade; create schema dm_test; create table dm_test.a (id int primary key, city text);"
                  "create table dm_test.b (id int primary key, a_id int references dm_test.a, amount numeric(10,2));"
                  "insert into dm_test.a select i, case when i % 2 = 0 then 'Pune' else 'Delhi' end from generate_series(1, 50) i;"
                  "insert into dm_test.b select i, i % 50 + 1, i * 1.5 from generate_series(1, 500) i")
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as client:
        yield client
    with psycopg.connect(URL) as c:
        c.execute("drop schema dm_test cascade")


def test_connect_edit_and_query(api):
    conn = {"mode": "uri", "uri": URL, "sslMode": "prefer", "defaultSchema": "dm_test"}
    test = api.post("/connections/test", json={"connector": "postgres", "connection": conn}).json()
    assert test["ok"], test
    tables = api.post("/connections/schema", json={"connector": "postgres", "connection": conn}).json()["tables"]
    ids = [t["id"] for t in tables if t["schema"] == "dm_test"]
    ds = api.post("/datasources", json={"name": "PG", "connector": "postgres", "connection": conn, "tables": ids})
    assert ds.status_code == 201, ds.text
    ds = ds.json()["id"]
    got = api.get(f"/datasources/{ds}").json()
    assert "joins: a.id" in got["semanticYaml"] and "Pune" in got["semanticYaml"] and URL.split("@")[0] not in str(got)

    run = lambda sql: One(api.post(f"/datasources/{ds}/run", json={"sql": sql, "at": 0, "runId": "p1"}))  # noqa: E731
    assert run("select city, sum(amount) from b join a on a.id = b.a_id group by 1 order by 1").json()["rowCount"] == 2
    assert run("select current_user, version()").status_code == 200
    assert run("select count(*) from pg_catalog.pg_class").status_code == 200
    for sql in ("delete from b", "with x as (delete from b returning *) select * from x", "select pg_terminate_backend(1)"):
        asked = api.post(f"/datasources/{ds}/run", json={"sql": sql, "runId": "p1"}).json()
        assert asked["confirm"] and asked["results"] == [], sql  # nothing ran yet
    assert run("rollback").status_code == 400 and run("select count(*) from b").json()["rows"][0][0] > 0
    assert "colum" in run("select colum from b").json()["detail"]["message"]

    out = []
    t = threading.Thread(target=lambda: out.append(run("select count(*) from generate_series(1, 100000) a, generate_series(1, 100000) b where a * b % 7 = 3")))
    t.start()
    time.sleep(1)
    began = time.time()
    assert api.post("/cancel/p1").json()["cancelled"]
    t.join()
    assert time.time() - began < 3 and out[0].json()["detail"]["code"] == "CANCELLED"

    assert api.patch(f"/datasources/{ds}", json={"connection": {"defaultSchema": "public"}, "name": "PG 2"}).status_code == 200
    bad = api.patch(f"/datasources/{ds}", json={"connection": {"uri": "postgres://nobody:x@localhost:1/x"}})
    assert bad.status_code == 400
    with psycopg.connect(URL) as c:
        c.execute("alter table dm_test.b rename column amount to total")
    api.patch(f"/datasources/{ds}", json={"connection": {"defaultSchema": "dm_test"}})
    assert api.post(f"/datasources/{ds}/refresh").json()["status"] == "Needs attention"
