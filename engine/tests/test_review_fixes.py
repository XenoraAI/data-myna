"""Regression checks for the 2026-12 review's fixes."""
import json
from types import SimpleNamespace

import pytest

from adapters import base
from adapters.factory import get_adapter
from adapters.mongo import MongoAdapter
from adapters.postgres import PostgresAdapter
from domain.errors import ConnectorError
from domain.models import Column, ConnectionConfig, DataSource, Table, TestResult
from security.sql_guard import UnsafeSQL, validate
from semantic import catalog
from service import datasource_service as dss
from service.sql_query_service import SqlQueryService

A = {"public.orders"}


@pytest.mark.parametrize("sql", [
    'select * from "Orders"',                                  # quoted ident must not fold to orders
    "select pg_file_write('/x', 'y', false)",
    "select dblink_connect('host=evil')",
    "select lo_get(1)",
    "select * from pg_ls_logdir()",
    "select query_to_xml('select * from other.orders', true, true, '')",
    "select 'abc",                                             # tokenizer error -> UnsafeSQL, not 500
])
def test_guard_rejects(sql):
    with pytest.raises(UnsafeSQL):
        validate(sql, A, "public", 10, "postgres")


def test_guard_keeps_case_for_real_mixed_case_table():
    assert validate('select * from "Orders"', {"public.Orders"}, "public", 10, "postgres")
    with pytest.raises(UnsafeSQL):
        validate("select * from Orders", {"shop.orders"}, "shop", 10, "mysql")


def test_mongo_flatten_nested():
    assert dict(MongoAdapter._flatten({"a": {"b": 1}, "c": 2})) == {"a.b": 1, "c": 2}


def test_only_file_sources_open_a_file():
    cfg = ConnectionConfig(host="db.example.com", file_path="/x.duckdb")
    assert get_adapter("postgres", cfg).cfg.file_path == ""


def test_search_path_rejects_option_injection(monkeypatch):
    monkeypatch.setattr(base.config, "ALLOW_PRIVATE_DB_HOSTS", True)
    cfg = ConnectionConfig(host="localhost", default_schema="x -c default_transaction_read_only=off")
    with pytest.raises(ConnectorError):
        PostgresAdapter(cfg).connect()


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "10.0.0.5", "localhost"])
def test_private_hosts_refused(monkeypatch, host):
    monkeypatch.setattr(base.config, "ALLOW_PRIVATE_DB_HOSTS", False)
    res = PostgresAdapter(ConnectionConfig(host=host)).test()
    assert not res.ok and res.error["code"] == "HOST_NOT_ALLOWED"
    with pytest.raises(ConnectorError):
        MongoAdapter(ConnectionConfig(mode="uri", uri=f"mongodb://u:p@{host}:27017/db"))._uri()


# ── medium items ──────────────────────────────────────────────────────────

LIVE = [Table(id="public.t", schema="public", name="t", kind="table", rowCount=1,
              columns=[Column(name="c", nativeType="text", dataType="text")])]


# MongoDB

class Mongo(MongoAdapter):
    ran: list = []

    def run_readonly(self, query, max_rows, timeout_ms=None):
        self.ran.append(query)
        return {"rows": []}


@pytest.mark.parametrize("execute", [True, False])
@pytest.mark.parametrize("query", [
    {"collection": "users", "pipeline": []},
    {"collection": "orders", "pipeline": [{"$lookup": {"from": "users", "as": "u"}}]},
    {"collection": "orders", "pipeline": [{"$lookup": {"from": {"db": "x", "coll": "orders"}, "as": "u"}}]},
    {"collection": "orders", "pipeline": [{"$lookup": {"from": "orders", "as": "u", "pipeline": [{"$unionWith": "users"}]}}]},
    {"collection": "orders", "pipeline": [{"$facet": {"a": [{"$unionWith": {"coll": "users"}}]}}]},
    {"collection": ["orders"], "pipeline": []},
    {"collection": "orders", "pipeline": [{"$out": "x"}]},
])
def test_mongo_check_stays_inside_the_source(query, execute):
    m = Mongo(ConnectionConfig(database="shop"))
    m.ran = []
    with pytest.raises(ConnectorError):
        SqlQueryService.check_sql(m, json.dumps(query), {"shop.orders"}, execute)
    assert not m.ran


def test_mongo_check_runs_allowed_queries_and_dates():
    m = Mongo(ConnectionConfig(database="shop"))
    m.ran = []
    q = '{"collection": "orders", "pipeline": [{"$match": {"d": {"$gte": {"$date": "2026-11-01T00:00:00Z"}}}}]}'
    assert SqlQueryService.check_sql(m, q, {"shop.orders"})["sql"] == q
    assert json.loads(m.ran[0]) == json.loads(q)
    SqlQueryService.check_sql(m, q, None)  # setup: no collections chosen yet
    assert len(m.ran) == 2


def test_mongo_saved_source_check_uses_its_semantic_layer():
    s = SqlQueryService(repo=SimpleNamespace(log_query=lambda *a: None), llm=object())
    m = Mongo(ConnectionConfig(database="shop"))
    s.get_connection = lambda *a: m
    s.get_database = lambda t, i: _source(connector="mongodb", yaml="tables:\n  orders: {}\n")
    s.validate("t1", "ds1", '{"collection": "orders", "pipeline": []}')
    with pytest.raises(ConnectorError):
        s.validate("t1", "ds1", '{"collection": "users", "pipeline": []}')


def test_mongo_collection_names_may_contain_dots():
    from adapters.mongo import guard
    allowed = catalog.allowed_ids(catalog.parse("tables:\n  fs.files: {}\n"), "shop")
    assert guard('{"collection": "fs.files", "pipeline": []}', allowed, "shop")
    with pytest.raises(ConnectorError):
        guard('{"collection": "fs.chunks", "pipeline": []}', allowed, "shop")


def test_mongo_uri_fields_cannot_add_options(monkeypatch):
    monkeypatch.setattr(base.config, "ALLOW_PRIVATE_DB_HOSTS", True)
    evil = "admin&tlsAllowInvalidCertificates=true"
    uri = MongoAdapter(ConnectionConfig(host="db.example.com", database="shop", auth_source=evil, replica_set=evil))._uri()
    assert "tlsAllowInvalidCertificates=true" not in uri
    for bad in ({"host": "a.example.com,10.0.0.5"}, {"host": "a.example.com/?x=1#"}, {"database": "shop?tls=false"}):
        with pytest.raises(ConnectorError):
            MongoAdapter(ConnectionConfig(**{"host": "db.example.com", "database": "shop", **bad}))._uri()


# Semantic layer

@pytest.mark.parametrize("text, message", [
    ("tables:\n  t: hello\n", "table t: must be a map"),
    ("tables:\n  t: {synonyms: x}\n", "synonyms must be a list"),
    ("tables:\n  t: {columns: [c]}\n", "columns must be a map"),
    ("tables:\n  t:\n    columns: {c: text}\n", "column t.c: must be a map"),
    ("tables:\n  t:\n    columns:\n      c: {values: [a, b]}\n", "values must be a map"),
    ("tables:\n  t: {}\nmetrics: [a]\n", "metrics must be a map"),
    ("tables:\n  t: {}\nmetrics: {m: 1 + 1}\n", "metric m: must be a map"),
    ("tables:\n  t: {}\nmetrics: {m: {sql: x, tables: 5}}\n", "metric m: tables must be a list"),
    ("tables:\n  t: {}\naliases: [a]\n", "aliases must be a map"),
    ("tables:\n  t: {}\nverified_queries: 5\n", "verified_queries must be a list"),
])
def test_catalog_reports_wrong_shapes(text, message):
    res = catalog.validate(text, LIVE, "public")
    assert not res["ok"] and any(message in e for e in res["errors"]), res


# Saved sources

def _source(status="Connected", connector="postgres", yaml="tables:\n  t: {}\n", settings=None):
    return DataSource(id="ds1", tenant_id="t1", name="x", connector=connector, status=status, connection=ConnectionConfig(),
                      semantic_yaml=yaml, tables=[], settings=settings or {}, row={"stats": {}})


def _service(monkeypatch, status, live=LIVE, reachable=True):
    """DatasourceService on one source; returns it and the dict its updates land in."""
    saved: dict = {}

    class Repo:
        def update(self, tenant, ds_id, patch, synced=False):
            saved.update(patch)

    class Adapter:
        cfg = ConnectionConfig()
        sqlglot_dialect = "postgres"

        def default_schema(self):
            return "public"

        def place(self):
            return "localhost/x"

        def introspect(self):
            if not reachable:
                raise RuntimeError("no route to host")
            return live

        def test(self):
            return TestResult(ok=reachable, steps=[], error=None if reachable else {"message": "no route to host"})

    ds = _source(status)
    queries = SimpleNamespace(get_database=lambda *a: ds, get_connection=lambda *a: Adapter())
    monkeypatch.setattr(dss, "to_api", lambda row, detail=False: row or {})
    return dss.DatasourceService(queries, llm=object(), repo=Repo()), saved


@pytest.mark.parametrize("live, reachable, expected", [(LIVE, True, "Connected"), ([], True, "Needs attention"), (LIVE, False, "Error")])
def test_refresh_reports_what_changed(monkeypatch, live, reachable, expected):
    svc, saved = _service(monkeypatch, "Error", live, reachable)
    svc.refresh("t1", "ds1")
    assert saved["status"] == expected


# Currency

def test_currency_reaches_the_api():
    row = {k: None for k in ("id", "name", "description", "status", "status_message", "environment", "tags", "stats", "config",
                             "last_synced_at", "created_by", "server_version", "semantic_yaml", "tables", "secret")}
    import datetime
    now = datetime.datetime(2026, 12, 22)
    row |= {"connector": "postgres", "created_at": now, "updated_at": now}
    assert dss.to_api({**row, "settings": {"currency": "usd"}})["currency"] == "USD"
    assert dss.to_api({**row, "settings": None})["currency"] == "INR"
