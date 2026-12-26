"""Regression checks for the systematic review: who may set up sources, where saved passwords go,
hosts the driver reads differently, and values that JSON or the guard mishandled."""
import datetime
import logging
import socket
from decimal import Decimal
from types import SimpleNamespace

import pytest
from bson import Decimal128, Timestamp
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from psycopg.types.range import Range
from pymongo.errors import OperationFailure

from adapters import base, mongo, sqlserver
from adapters.mongo import MongoAdapter
from adapters.mysql import MySQLAdapter
from adapters.postgres import PostgresAdapter
from adapters.sqlserver import SqlServerAdapter
from domain.errors import ConnectionFailed, ConnectorError
from domain.models import ConnectionConfig, Table
from routers import errors
from security.sql_guard import UnsafeSQL, validate
from service import datasource_service as dss
from service import schema_cache


# ── saved credentials ─────────────────────────────────────────────────────

SAVED = {"mode": "fields", "host": "db.example.com", "port": "5432", "database": "shop", "username": "u"}
URI = {"mode": "uri"}


def _resolve(monkeypatch, saved, secrets, raw, connector="postgres"):
    monkeypatch.setattr(dss.crypto, "open_", lambda s: secrets)
    row = {"connector": "postgres", "config": saved, "secret": "sealed"}
    svc = dss.DatasourceService(SimpleNamespace(get_connection=lambda c, cfg: cfg), llm=object(),
                                repo=SimpleNamespace(get=lambda t, i: row))
    return svc.resolve("t1", connector, raw, "ds1")


@pytest.mark.parametrize("saved, secrets, raw, connector", [
    (SAVED, {"password": "pw"}, {**SAVED, "host": "evil.example"}, "postgres"),
    (SAVED, {"password": "pw"}, {**SAVED, "port": "9999"}, "postgres"),
    (SAVED, {"password": "pw"}, SAVED, "mysql"),
    ({**SAVED, "authMechanism": "X509"}, {"client_cert": "PEM"}, {**SAVED, "authMechanism": "X509", "host": "evil.example"}, "postgres"),
    (URI, {"uri": "postgres://u:pw@db/x", "client_cert": "PEM"},
     {"mode": "uri", "uri": "postgres://evil.example/x", "authMechanism": "X509"}, "postgres"),
])
def test_saved_secrets_never_go_to_another_server(monkeypatch, saved, secrets, raw, connector):
    with pytest.raises(ConnectorError) as e:
        _resolve(monkeypatch, saved, secrets, raw, connector)
    assert e.value.code == "PASSWORD_REQUIRED"


def test_blank_password_still_means_keep_it(monkeypatch):
    pw = {"password": "pw"}
    assert _resolve(monkeypatch, SAVED, pw, {**SAVED, "password": "", "database": "other", "username": "v"}).password == "pw"
    assert _resolve(monkeypatch, SAVED, pw, {**SAVED, "host": "new.example", "password": "typed"}).password == "typed"
    uri = {"uri": "postgres://u:pw@db/x"}
    assert _resolve(monkeypatch, URI, uri, {"mode": "uri", "uri": "", "host": ""}).uri == uri["uri"]
    assert _resolve(monkeypatch, URI, uri, {"mode": "uri", "uri": "postgres://a:b@new/x"}).uri == "postgres://a:b@new/x"
    assert _resolve(monkeypatch, SAVED, {}, {**SAVED, "host": "new.example"}).host == "new.example"  # nothing saved to protect


@pytest.mark.parametrize("uri, shown", [
    ("postgres://u:p@db.example.com/x?sslmode=require", "db.example.com/x"),
    ("postgres://db.example.com/x", "db.example.com/x"),
    ("postgres://u:s3cret@ss/w@db.example.com/x", "db.example.com/x"),
    ("postgres://u:s3cret?w@db.example.com/x", ""),
    ("postgres://db.example.com/x?password=s3@cret", ""),
])
def test_uri_display_hides_the_password(uri, shown):
    assert PostgresAdapter(ConnectionConfig(mode="uri", uri=uri)).uri_display() == shown


# ── hosts ─────────────────────────────────────────────────────────────────

@pytest.fixture
def no_dns(monkeypatch):
    """Public-hosts-only, and a resolver that knows public.example and private.example."""
    def lookup(host, *a, **k):
        known = {"public.example": "8.8.8.8", "private.example": "10.0.0.5", "8.8.8.8 ,10.0.0.5": "8.8.8.8"}
        if host not in known:
            raise socket.gaierror(8, "nodename nor servname provided")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (known[host], 0))]
    monkeypatch.setattr(base.config, "ALLOW_PRIVATE_DB_HOSTS", False)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)


@pytest.mark.parametrize("host", ["10.0.0.5,x", "/var/run/postgresql", "@socket", "8.8.8.8 ,10.0.0.5", "a..b", "typo.example"])
@pytest.mark.parametrize("adapter", [PostgresAdapter, MySQLAdapter, SqlServerAdapter])
def test_hosts_that_do_not_resolve_never_reach_the_driver(no_dns, adapter, host):
    a = adapter(ConnectionConfig(host=host))
    with pytest.raises(ConnectorError):
        a.target()
    res = a.test()
    assert res.error["code"] in ("DNS_FAILED", "BAD_PORT", "HOST_NOT_ALLOWED")
    if host == "typo.example":
        assert res.error == {"code": "DNS_FAILED", "message": "Could not resolve host typo.example.",
                             "hint": "Check the host name for typos."}
        assert res.steps[0].state == "failed" and res.steps[1].state == "skipped"
        with pytest.raises(ConnectionFailed):  # a saved source whose host is gone is still marked Error
            a.introspect()


def test_mongo_hosts(no_dns):
    uri = lambda u: MongoAdapter(ConnectionConfig(mode="uri", uri=u))._uri()  # noqa: E731
    for bad in ("mongodb://typo.example/x", "mongodb://%2Ftmp%2Fm.sock,public.example/x", "mongodb://public.example,private.example/x",
                "mongodb://public.example#,private.example:27017/x"):
        with pytest.raises(ConnectorError):
            uri(bad)
    assert uri("mongodb://public.example,gone.example/x")  # one lost member does not stop a replica set
    assert uri("mongodb+srv://cluster0.example/x")
    assert MongoAdapter(ConnectionConfig(host="cluster0.example", srv=True, database="x"))._uri()


# ── MongoDB ───────────────────────────────────────────────────────────────

def test_mongo_uri_options(monkeypatch):
    monkeypatch.setattr(base.config, "ALLOW_PRIVATE_DB_HOSTS", True)
    uri = lambda q: MongoAdapter(ConnectionConfig(mode="uri", uri=f"mongodb://u:p@h/x?{q}"))._uri()  # noqa: E731
    for bad in ("authMechanism=MONGODB-OIDC", "authMechanism=MONGODB%2DAWS", "authmechanism=GSSAPI", "a=b;authMechanism=MONGODB-AWS",
                "authMechanismProperties=ENVIRONMENT:gcp"):
        with pytest.raises(ConnectorError) as e:
            uri(bad)
        assert e.value.code == "UNSUPPORTED"
    assert uri("tlsCAFile=/a&authMechanism=SCRAM-SHA-256&tlsCRLFile=/etc/x&tls=true") == "mongodb://u:p@h/x?authMechanism=SCRAM-SHA-256&tls=true"
    assert uri("tlsCertificateKeyFile=/a") == "mongodb://u:p@h/x"


def test_one_unreadable_collection_does_not_hide_the_others(monkeypatch):
    class Coll:
        def __init__(self, name):
            self.name = name

        def aggregate(self, pipeline, maxTimeMS):
            if self.name in broken:
                raise OperationFailure("not authorized", code)
            return [{"_id": 1, "price": Decimal128("1.5")}]

        def estimated_document_count(self):
            return 1

    class Db(dict):
        name = "shop"
        list_collection_names = staticmethod(lambda **_: ["orders", "secret"])
        __missing__ = lambda self, k: Coll(k)  # noqa: E731

    class Client(dict):
        __missing__ = lambda self, k: Db()  # noqa: E731
        close = staticmethod(lambda: None)

    monkeypatch.setattr(base.config, "ALLOW_PRIVATE_DB_HOSTS", True)
    monkeypatch.setattr(mongo, "MongoClient", lambda *a, **k: Client())
    a = MongoAdapter(ConnectionConfig(host="h", database="shop"))
    broken, code = {"secret"}, 13
    tables = a.introspect()
    assert [t.id for t in tables] == ["shop.orders"] and tables[0].columns[1].dataType == "decimal"
    broken = {"orders", "secret"}
    with pytest.raises(OperationFailure):  # nothing readable: say why
        a.introspect()
    broken, code = {"secret"}, 18
    with pytest.raises(ConnectionFailed):
        a.introspect()


# ── results ───────────────────────────────────────────────────────────────

def test_every_value_fits_in_json():
    values = [Decimal("1.5"), Decimal("NaN"), float("inf"), [Decimal("2"), float("nan")], {"a": datetime.date(2026, 1, 2)},
              Range(1, 5), Timestamp(1, 2), True, None, 7, "x"]
    got = [base.json_safe(v) for v in values]
    assert got == [1.5, None, None, [2.0, None], {"a": "2026-01-02"}, "[1, 5)", str(Timestamp(1, 2)), True, None, 7, "x"]
    assert mongo._cell(Decimal128("1.5")) == 1.5
    JSONResponse(got)


@pytest.mark.parametrize("adapter, row", [
    (PostgresAdapter, (1, 99)), (SqlServerAdapter, sqlserver._named_rows(["id", "id"])((1, 99)))])
def test_columns_with_one_name_keep_their_values(monkeypatch, adapter, row):
    class Conn:
        description = [("id",), ("id",)]
        cursor = lambda self, **k: self  # noqa: E731
        fetchmany = lambda self, n: [row]  # noqa: E731
        rollback = close = lambda self: None  # noqa: E731

    a = adapter(ConnectionConfig())
    monkeypatch.setattr(a, "open", lambda **k: Conn())
    monkeypatch.setattr(a, "run_user_query", lambda cur, q: None)
    res = a.run_readonly("select 1", 10)
    assert res["columns"] == ["id", "id"] and res["rows"] == [[1, 99]]


def test_user_cursors_return_rows_by_position():
    import pymysql
    from psycopg.rows import tuple_row
    seen = SimpleNamespace(cursor=lambda *a, **k: (a, k))
    assert PostgresAdapter(ConnectionConfig()).user_cursor(seen) == ((), {"row_factory": tuple_row})
    assert MySQLAdapter(ConnectionConfig()).user_cursor(seen) == ((pymysql.cursors.Cursor,), {})


# ── SQL guard ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sql, dialect", [
    ("select ts_stat('select * from secret')", "postgres"),
    ("select ts_rewrite('a'::tsquery, 'select * from secret')", "postgres"),
    ("select crosstab('select * from secret')", "postgres"),
    ("select connectby('secret', 'a', 'b', 'c', 0)", "postgres"),
    ("select xpath_table('a', 'b', 'secret', 'c', 'true')", "postgres"),
    ("select pg_stat_get_activity(null)", "postgres"),
    ("select pg_show_all_settings()", "postgres"),
    ("select version()", "postgres"),
    ("select version()", "mysql"),
    ("select /*+ MAX_EXECUTION_TIME(0) */ id from orders", "mysql"),
    ("select * from (select /*+ SET_VAR(max_execution_time=0) */ id from orders) x", "mysql"),
])
def test_guard_rejects(sql, dialect):
    with pytest.raises(UnsafeSQL):
        validate(sql, {"public.orders"}, "public", 10, dialect)


def test_default_schema_keeps_its_case(monkeypatch):
    assert "FROM orders" in validate("select * from orders", {"Sales.orders"}, "Sales", 10)
    with pytest.raises(UnsafeSQL):
        validate("select * from orders", {"Sales.items", "sales.orders"}, "Sales", 10)
    # typed in the wrong case: still works, and runs the table that was checked
    assert '"sales".orders' in validate("select * from orders", {"sales.orders"}, "SALES", 10)

    ran = []
    monkeypatch.setattr(base.config, "ALLOW_PRIVATE_DB_HOSTS", True)
    monkeypatch.setattr("adapters.postgres.psycopg.connect", lambda **k: SimpleNamespace(execute=lambda q, args: ran.append(args)))
    PostgresAdapter(ConnectionConfig(host="h", default_schema="Sales")).connect()
    assert ran[0][1] == '"Sales"'


# ── service plumbing ──────────────────────────────────────────────────────

def test_only_unexpected_errors_are_logged_with_a_traceback(caplog):
    import asyncio
    import psycopg

    def fail(e):
        raise e
    with caplog.at_level(logging.INFO, logger="routers.errors"):
        for e in (KeyError("bug"), psycopg.errors.UndefinedColumn("no such column"), ConnectorError("X", "expected")):
            with pytest.raises(HTTPException) as got:
                asyncio.run(errors.run(fail, e))
            assert got.value.status_code == 400
    assert [(r.levelname, bool(r.exc_info)) for r in caplog.records] == [("ERROR", True), ("INFO", False)]


def test_schema_cache_drops_expired_entries(monkeypatch):
    monkeypatch.setattr(schema_cache, "_cache", {"old": (0, []), "live": (9e12, [])})
    table = Table(id="a.b", schema="a", name="b", kind="table", rowCount=1)
    schema_cache.live_schema(SimpleNamespace(cfg=None, place=lambda: "db", introspect=lambda: [table]), "new")
    assert set(schema_cache._cache) == {"live", "new:at db"}


@pytest.mark.parametrize("host, alert, code", [
    ("a-00.x.mongodb.net", "TLSV1_ALERT_INTERNAL_ERROR", "NETWORK_UNREACHABLE"),  # Atlas: IP not on the access list
    ("a-00.x.mongodb.net", "CERTIFICATE_VERIFY_FAILED", "TLS_FAILED"),
    ("db.example.com", "TLSV1_ALERT_INTERNAL_ERROR", "TLS_FAILED"),
])
def test_atlas_ip_refusal_is_not_reported_as_a_certificate_problem(monkeypatch, host, alert, code):
    from pymongo.errors import ServerSelectionTimeoutError

    from adapters import mongo
    monkeypatch.setattr(mongo, "MongoClient", lambda *a, **k: type("C", (), {"close": lambda self: None})())
    monkeypatch.setattr(mongo, "check_host", lambda *a, **k: None)
    adapter = mongo.MongoAdapter(ConnectionConfig(mode="uri", uri=f"mongodb://{host}/db"))
    with pytest.raises(ConnectionFailed) as e, adapter._client():
        raise ServerSelectionTimeoutError(f"SSL handshake failed: {host}:27017: [SSL: {alert}]")
    assert e.value.code == code


@pytest.mark.parametrize("uri, says", [
    ("mongodb+srv://ann:Wint@er@c0.x.mongodb.net/shop", "special character"), ("mongodb://ann:Wint/er@127.0.0.1:1/shop", "special character"),
    ("mongodb://ann:Wint?er@127.0.0.1:1/shop", "special character"), ("mongodb://ann:Wint:er@127.0.0.1:1/shop", "special character"),
    ("mongodb://ann:Wint%er@127.0.0.1:1/shop", "special character"), ("mongodb+srv://ann:<db_password>@c0.x.mongodb.net/", "placeholder"),
    ("mongo://ann:Winter@127.0.0.1/shop", "could not be read"),
    ("mongodb://ann:Wint%40er@127.0.0.1:1,127.0.0.1:2/shop?appName=a@b", "Could not reach"),
    ("mongodb://127.0.0.1:1,127.0.0.1:2/shop?appName=a@b", "Could not reach"),
])
def test_a_mongodb_string_that_does_not_work_says_why(uri, says):
    from adapters.mongo import MongoAdapter
    got = MongoAdapter(ConnectionConfig(mode="uri", uri=uri, timeout=1)).test()
    assert not got.ok and says in got.error["message"], got.error
    assert "Wint" not in str(got) and "RFC" not in str(got)
    assert ("%40" in got.error["hint"]) == (says == "special character")
    assert next(s for s in got.steps if s.id == "auth").state == "skipped"  # it never came to signing in


@pytest.mark.parametrize("cfg, said, in_hint, not_in_hint", [
    ({"mode": "uri", "uri": "mongodb+srv://ann:Winter@c0.x.mongodb.net/shop"}, "bad auth : authentication failed", ["Database Access", "%40", "authSource"], []),
    ({"mode": "uri", "uri": "mongodb://ann:Winter@db.example.com/shop?authSource=admin"}, "Authentication failed.", ["%40"], ["authSource", "Atlas"]),
    ({"host": "db.example.com", "username": "ann", "password": "Winter"}, "Authentication failed.", ["sign-in database"], ["%40"]),
])
def test_a_refused_mongodb_login_says_what_to_check(monkeypatch, cfg, said, in_hint, not_in_hint):
    from pymongo.errors import OperationFailure

    from adapters import mongo

    class Client:
        def server_info(self):
            raise OperationFailure(said, 8000, {"errmsg": said})

        def close(self):
            pass
    monkeypatch.setattr(mongo, "MongoClient", lambda *a, **k: Client())
    monkeypatch.setattr(mongo, "check_host", lambda *a, **k: None)
    monkeypatch.setattr(mongo, "resolve_and_reach", lambda *a, **k: None)
    got = mongo.MongoAdapter(ConnectionConfig(**cfg)).test()
    assert got.error["message"] == "MongoDB did not accept the user name or password."
    assert all(x in got.error["hint"] for x in in_hint) and not any(x in got.error["hint"] for x in not_in_hint)
    assert next(s for s in got.steps if s.id == "auth").state == "failed" and "Winter" not in str(got)
