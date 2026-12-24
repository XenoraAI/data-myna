import json, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
import pytest
from security.sql_guard import validate, UnsafeSQL

ALLOWED = {"public.orders", "public.customers"}

def test_select_gets_limit():
    out = validate("select * from orders", ALLOWED, "public", 100, "postgres")
    assert "LIMIT 100" in out.upper()

@pytest.mark.parametrize("sql", [
    "delete from orders",
    "select * from pg_catalog.pg_user",
    "select * from secret_table",
    "select 1; drop table orders",
    "select pg_sleep(10)",
])
def test_rejects(sql):
    with pytest.raises(UnsafeSQL):
        validate(sql, ALLOWED, "public", 100, "postgres")


def test_mongo_guard():
    from adapters.mongo import guard
    from domain.errors import ConnectorError
    allowed = {"hr.employees", "hr.departments"}
    q = {"collection": "employees", "pipeline": [
        {"$lookup": {"from": "departments", "localField": "dept", "foreignField": "_id", "as": "d"}}, {"$count": "n"}]}
    assert '"collection": "employees"' in guard(q, allowed, "hr")
    assert guard(json.dumps(q), allowed, "hr") == guard(q, allowed, "hr")
    for bad in ({"collection": "salaries", "pipeline": []},
                {"collection": "employees", "pipeline": [{"$lookup": {"from": "salaries", "as": "s", "pipeline": []}}]},
                {"collection": "employees", "pipeline": [{"$out": "x"}]},
                {"collection": "employees", "pipeline": [{"$facet": {"a": [{"$merge": "x"}]}}]},
                "not json"):
        with pytest.raises(ConnectorError):
            guard(bad, allowed, "hr")


@pytest.mark.parametrize("dialect", ["postgres", "mysql"])
@pytest.mark.parametrize("sql", [
    "with secret as (select * from secret) select * from secret",
    "with a as (select * from secret), secret as (select 1 as x) select * from a",
    "select * from (with secret as (select 1 as x) select * from secret) t join secret s on 1 = 1",
])
def test_a_cte_name_does_not_hide_a_real_table(dialect, sql):
    with pytest.raises(UnsafeSQL):
        validate(sql, ALLOWED, "public", 100, dialect)


def test_ctes_still_work():
    for sql in ["with a as (select * from orders), b as (select * from a) select * from b join a on true",
                "with recursive r as (select 1 as n union all select n + 1 from r where n < 5) select * from r",
                "with a as (select * from orders) select * from (select * from a) t",
                "with a as (select id from orders) select id from a union all select id from a"]:
        assert validate(sql, ALLOWED, "public", 100, "postgres")


TS = {"dbo.Orders", "sales.Payments", "dbo.Order Lines"}


@pytest.mark.parametrize("sql,want", [
    ("select * from orders", "SELECT TOP 100 * FROM dbo.Orders"),                 # exact stored name and schema
    ("select top 5 id from dbo.ORDERS order by id", "SELECT TOP 5 id FROM dbo.Orders ORDER BY id"),
    ("select id from orders limit 5", "SELECT TOP 5 id FROM dbo.Orders"),
    ("select DATENAME(quarter, d), DATENAME(weekday, d), FORMAT(d, 'MMM yy'), FORMAT(n, 'N0') from orders",
     "SELECT TOP 100 DATENAME(quarter, d), DATENAME(weekday, d), FORMAT(d, 'MMM yy'), FORMAT(n, 'N0') FROM dbo.Orders"),
    ("select top 5000 id from orders", "SELECT TOP 100 id FROM dbo.Orders"),
    ("select id from [order lines] with (nolock)", "SELECT TOP 100 id FROM dbo.[Order Lines] WITH (nolock)"),
    ("with X as (select id from orders) select * from x", "WITH X AS (SELECT id AS id FROM dbo.Orders) SELECT TOP 100 * FROM x"),
    ("select id from orders order by id offset 5 rows fetch next 10 rows only",
     "SELECT id FROM dbo.Orders ORDER BY id OFFSET 5 ROWS FETCH NEXT 10 ROWS ONLY"),
    ("select id from orders union all select id from sales.payments order by id",
     "SELECT id FROM dbo.Orders UNION ALL SELECT id FROM [sales].Payments ORDER BY id"),
])
def test_tsql_is_rewritten(sql, want):
    assert validate(sql, TS, "dbo", 100, "tsql") == want


@pytest.mark.parametrize("sql", [
    "select 1 drop table orders", "select * from orders; exec xp_cmdshell 'dir'", "exec sp_who", "select * into #t from orders",
    "select * from orders with (tablockx)", "select next value for dbo.seq", "select @@version", "select suser_sname()",
    "select * from openrowset('a','b','c')", "select * from openquery(srv, 'delete from t')", "select * from sys.objects",
    "select * from sys.dm_os_file_exists('c:')", "select sys.fn_varbintohexstr(0x1)", "select * from master.dbo.orders",
    "select * from srv.db.dbo.orders", "select * from orders cross apply dbo.leak(id)",
    "select * from orders cross apply sys.dm_exec_sql_text(id) x", "select * from payments",
    "with a as (select * from payments), payments as (select 1 as x) select * from a",
    "update orders set id = 1", "merge orders using x on 1=1 when matched then delete;",
])
def test_tsql_rejects(sql):
    with pytest.raises(UnsafeSQL):
        validate(sql, TS, "dbo", 100, "tsql")
