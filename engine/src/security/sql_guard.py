"""AST-level SQL safety guard (sqlglot), per dialect and schema-aware.
Rules: exactly one read-only SELECT/UNION/CTE statement, only selected tables, no dangerous
functions, no INTO / locking reads, LIMIT forced <= max_rows.
Queries a person wrote in the SQL Editor (allowed=None) may read every table their login can read."""
import sqlglot
from sqlglot import exp
from sqlglot.dialects.tsql import TSQL


# sqlglot translates these for other databases and changes their meaning on the way back:
# DATENAME(quarter, d) became FORMAT(d, 'quarter'). Unknown functions pass through as written.
for _name in ("DATENAME", "FORMAT", "APPROX_COUNT_DISTINCT", "SQUARE"):
    TSQL.Parser.FUNCTIONS.pop(_name, None)


class UnsafeSQL(ValueError):
    pass


_FORBIDDEN_NODES = tuple(getattr(exp, n) for n in (
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "TruncateTable",
    "Command", "Set", "Into", "Lock", "Grant", "Use", "Transaction", "Commit", "Rollback",
    "LoadData", "Copy", "NextValueFor", "Execute",
) if hasattr(exp, n))

_FORBIDDEN_FUNCS = {
    # MySQL / MariaDB
    "SLEEP", "BENCHMARK", "LOAD_FILE", "GET_LOCK", "RELEASE_LOCK", "RELEASE_ALL_LOCKS",
    "IS_FREE_LOCK", "IS_USED_LOCK", "SYS_EXEC", "SYS_EVAL", "USER", "CURRENT_USER",
    "SESSION_USER", "SYSTEM_USER", "VERSION", "CURRENT_VERSION", "DATABASE", "SCHEMA", "CONNECTION_ID",
    # Postgres
    "PG_SLEEP", "PG_SLEEP_FOR", "PG_SLEEP_UNTIL", "PG_READ_FILE", "PG_READ_BINARY_FILE", "PG_LS_DIR",
    "PG_STAT_FILE", "LO_IMPORT", "LO_EXPORT", "DBLINK", "DBLINK_EXEC", "PG_TERMINATE_BACKEND",
    "PG_CANCEL_BACKEND", "PG_RELOAD_CONF", "SET_CONFIG", "CURRENT_SETTING", "PG_ADVISORY_LOCK",
    "PG_ADVISORY_XACT_LOCK", "TXID_CURRENT", "INET_SERVER_ADDR", "CURRENT_DATABASE", "CURRENT_SCHEMA",
    # SQL Server: other servers and files, server details
    "OPENROWSET", "OPENQUERY", "OPENDATASOURCE", "OPENXML", "SERVERPROPERTY", "LOGINPROPERTY", "HOST_NAME",
    "SUSER_NAME", "SUSER_SNAME", "SUSER_ID", "SUSER_SID", "ORIGINAL_LOGIN", "USER_NAME", "DB_NAME", "APP_NAME",
    "OBJECT_DEFINITION", "CONNECTIONPROPERTY",
}
# Say who and where you are. The AI has no use for them; a person writing SQL does.
_HARMLESS = {"USER", "CURRENT_USER", "SESSION_USER", "SYSTEM_USER", "VERSION", "CURRENT_VERSION", "DATABASE", "SCHEMA",
             "CURRENT_DATABASE", "CURRENT_SCHEMA", "CURRENT_SETTING", "DB_NAME", "USER_NAME", "SUSER_NAME", "SUSER_SNAME"}
# SQL Server: CROSS APPLY may call only these. Any other table function can read tables the guard cannot see.
_TSQL_APPLY = {"STRING_SPLIT", "OPENJSON", "GENERATE_SERIES"}
_TSQL_HINTS = {"NOLOCK", "READUNCOMMITTED", "READPAST"}  # the others take locks that block writers

# Whole families: server files, other sessions/servers, large objects, SQL-in-a-string (query_to_xml
# runs any query and so skips the table check). ponytail: deny-list, swap for an allow-list of
# functions a SELECT may call if new extensions keep adding risky ones.
_FORBIDDEN_PREFIXES = ("PG_FILE_", "PG_LS_", "PG_READ_", "PG_STAT_FILE", "PG_ADVISORY", "PG_LOGDIR",
                       "PG_PROMOTE", "PG_ROTATE", "PG_SWITCH", "PG_CREATE_", "PG_DROP_", "PG_REPLICATION",
                       "PG_NOTIFY", "DBLINK", "LO_", "QUERY_TO_", "CURSOR_TO_", "TABLE_TO_", "SCHEMA_TO_",
                       "DATABASE_TO_", "PG_STAT_", "PG_SHOW_", "TS_STAT", "TS_REWRITE", "CROSSTAB", "CONNECTBY",
                       "XPATH_TABLE")


def _func_name(f: exp.Func) -> str:
    return (f.name if isinstance(f, exp.Anonymous) else f.sql_name()).upper()


def _forbidden(name: str) -> bool:
    return name in _FORBIDDEN_FUNCS or name.startswith(_FORBIDDEN_PREFIXES)


def _eff(ident, dialect: str) -> str:
    """Name as the server resolves it: Postgres folds unquoted names to lower case and keeps quoted
    ones exact; MySQL table names are case-sensitive on Linux whether quoted or not."""
    if ident is None:
        return ""
    name = ident.this if isinstance(ident, exp.Identifier) else str(ident)
    if dialect == "duckdb":  # never case-sensitive, and the app gives every loaded table a lower-case name
        return name.lower()
    return name.lower() if dialect == "postgres" and not getattr(ident, "quoted", False) else name


def _is_cte(t: exp.Table, name: str, dialect: str) -> bool:
    """Does this bare name mean a CTE here? Inside a CTE only the earlier ones count (and itself when recursive):
    in "with x as (select * from x)" the inner x is the real table."""
    same = (lambda a: a.lower() == name.lower()) if dialect == "tsql" else (lambda a: a == name)
    node, inside = t, None
    while node := node.parent:
        if isinstance(node, exp.CTE):
            inside = node
        elif isinstance(node, exp.With):
            for c in node.expressions:
                if c is inside:
                    if (node.args.get("recursive") or dialect == "tsql") and same(_eff(c.args["alias"].this, dialect)):
                        return True
                    break
                if same(_eff(c.args["alias"].this, dialect)):
                    return True
        else:
            w = node.args.get("with_") or node.args.get("with")
            if w and inside not in w.expressions and any(same(_eff(c.args["alias"].this, dialect)) for c in w.expressions):
                return True
    return False


def _check_tsql(node) -> None:
    if isinstance(node, exp.WithTableHint):
        bad = [h.sql("tsql") for h in node.expressions if h.name.upper() not in _TSQL_HINTS]
        if bad:
            raise UnsafeSQL(f"Table hint not allowed: {', '.join(bad)}")
    if isinstance(node, (exp.Parameter, exp.SessionParameter)):
        raise UnsafeSQL(f"Variables are not allowed: {node.sql('tsql')}")
    if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func) and node.this.sql("tsql").strip('[]"').lower() == "sys":
        raise UnsafeSQL(f"Function not allowed: {node.sql('tsql')}")
    if isinstance(node, exp.Lateral) and not isinstance(node.this, exp.Subquery):
        name = _func_name(node.this) if isinstance(node.this, exp.Func) else node.this.sql("tsql")
        if name not in _TSQL_APPLY:
            raise UnsafeSQL(f"APPLY can only use a subquery or {', '.join(sorted(_TSQL_APPLY))}, not {name}")


def validate(sql: str, allowed: set[str] | None, default_schema: str, max_rows: int, dialect: str = "postgres") -> str:
    """allowed: "schema.table" ids, in the catalog's own case. Bare names resolve to default_schema.
    None: any table, for SQL a person wrote. The database's own permissions and read-only transaction decide.
    dialect: sqlglot dialect of the adapter (postgres | mysql | duckdb | tsql).
    Returns the LIMIT-capped SQL to run, or raises UnsafeSQL with a reason the LLM can act on."""
    try:
        stmts = [s for s in sqlglot.parse(sql.strip().rstrip(";"), read=dialect) if s is not None]
    except sqlglot.errors.SqlglotError as e:
        raise UnsafeSQL(f"SQL does not parse: {str(e).splitlines()[0]}")
    if len(stmts) != 1:
        raise UnsafeSQL("Exactly one SQL statement is allowed")
    tree = stmts[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise UnsafeSQL(f"Only SELECT queries are allowed, got {tree.key.upper()}")

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise UnsafeSQL(f"Forbidden construct: {node.key.upper()}")
        if isinstance(node, exp.Select) and node.args.get("locks"):
            raise UnsafeSQL("Locking reads (FOR UPDATE / FOR SHARE) are not allowed")
        if isinstance(node, exp.Func) and _forbidden(_func_name(node)) and not (
                allowed is None and _func_name(node) in _HARMLESS):
            raise UnsafeSQL(f"Function not allowed: {_func_name(node)}")
        if dialect == "mysql" and isinstance(node, exp.Hint):  # MAX_EXECUTION_TIME(0) would lift our time limit
            raise UnsafeSQL("Optimizer hints are not allowed")
        if dialect == "tsql":
            _check_tsql(node)

    if allowed is None:
        if dialect == "tsql":  # no read-only transaction there: the table list is part of what keeps it safe
            raise ValueError("SQL Server queries need the list of tables")
        return _capped(tree, max_rows, dialect)
    any_case = {a.lower(): a for a in allowed} if dialect == "tsql" else {}
    default_schema = default_schema or ""  # a name from the config, not SQL: never folded
    # A default schema typed in the wrong case ("Sales" for sales) keeps working: bare names get the real one.
    folded = dialect == "postgres" and not any(a.startswith(f"{default_schema}.") for a in allowed)
    if folded:
        default_schema = default_schema.lower()
    for t in list(tree.find_all(exp.Table)):
        name, schema = _eff(t.this, dialect), _eff(t.args.get("db"), dialect)
        if t.catalog:
            raise UnsafeSQL(f"Cross-database access not allowed: {t.catalog}.{schema}.{name}")
        if not isinstance(t.this, exp.Identifier):
            raise UnsafeSQL(f"Unknown or disallowed table: {t.sql(dialect=dialect)}")
        if not schema and _is_cte(t, name, dialect):
            continue
        full = f"{schema or default_schema}.{name}"
        if full not in allowed and full.lower() in any_case:
            full = any_case[full.lower()]
        if full not in allowed:
            raise UnsafeSQL(f"Unknown or disallowed table: {schema + '.' if schema else ''}{name}")
        if folded and not schema:
            t.set("db", exp.to_identifier(default_schema, quoted=True))
        if dialect == "tsql":
            # Whether case matters depends on the database, and a bare name can mean the login's own schema:
            # send the exact table that was checked.
            schema, _, name = full.partition(".")
            t.this.set("this", name)
            t.set("db", exp.to_identifier(schema, quoted=schema != "dbo"))

    return _capped(tree, max_rows, dialect)


def schemas_of(sql: str, default_schema: str, dialect: str) -> set[str]:
    """The schemas whose tables a query reads. What does not parse raises."""
    found = [(_eff(t.args.get("db"), dialect), _eff(t.this, dialect), t) for t in sqlglot.parse_one(sql, read=dialect).find_all(exp.Table)
             if isinstance(t.this, exp.Identifier)]
    return {schema or default_schema for schema, name, t in found if schema or not _is_cte(t, name, dialect)}


def one_more(sql: str, max_rows: int, dialect: str) -> str:
    """What validate() returned, asking for one row more than is kept, so that a cut result shows.
    Also where the query itself has this limit: a saved query got it from us."""
    tree = sqlglot.parse_one(sql, read=dialect)
    return tree.limit(max_rows + 1).sql(dialect=dialect) if _limit(tree) == max_rows else sql


def _limit(tree) -> int | None:
    limit = tree.args.get("limit")
    lit = limit.args.get("count") if isinstance(limit, exp.Fetch) else limit.expression if limit is not None else None
    return int(lit.this) if isinstance(lit, exp.Literal) and lit.is_int else None


def _capped(tree, max_rows: int, dialect: str) -> str:
    limit, current = tree.args.get("limit"), _limit(tree)
    if dialect == "tsql" and (not isinstance(tree, exp.Select) or tree.args.get("offset") or isinstance(limit, exp.Fetch)):
        pass  # TOP does not combine with these; the adapter stops reading at max_rows
    elif isinstance(limit, exp.Fetch) and (o := limit.args.get("limit_options")) and (o.args.get("with_ties") or o.args.get("percent")):
        raise UnsafeSQL("FETCH FIRST ... WITH TIES or PERCENT is not supported here. Use LIMIT with a number")
    elif current is None or current > max_rows:
        tree = tree.limit(max_rows)
    return tree.sql(dialect=dialect)


if __name__ == "__main__":
    A = {"public.orders", "public.customers", "sales.payments"}
    ok = lambda s, c="postgres": validate(s, A, "public", 100, c)

    def bad(s, c="postgres"):
        try:
            ok(s, c)
        except UnsafeSQL:
            return
        raise AssertionError(f"should reject: {s}")

    assert ok("SELECT * FROM orders").endswith("LIMIT 100")
    assert ok("select id from orders limit 5").endswith("LIMIT 5")
    assert ok("select id from orders limit 500").endswith("LIMIT 100")
    assert ok("select * from sales.payments")
    assert ok("SELECT 1 FROM public.orders o JOIN customers c ON c.id=o.customer_id")
    assert "LIMIT 100" in ok("WITH x AS (SELECT customer_id FROM orders) SELECT * FROM x")
    for s in ["DELETE FROM orders", "SELECT 1; DROP TABLE orders", "UPDATE orders SET status='x'",
              "SELECT * FROM payments", "SELECT * FROM pg_catalog.pg_user", "SELECT pg_sleep(10) FROM orders",
              "SELECT * FROM orders FOR UPDATE", "SELECT * FROM information_schema.tables",
              "SELECT pg_read_file('/etc/passwd')", "SELECT * FROM (SELECT * FROM payments) p",
              "INSERT INTO orders SELECT * FROM orders", "COPY orders TO '/tmp/x'",
              'SELECT * FROM "Orders"', 'SELECT * FROM "PUBLIC".orders', "SELECT pg_file_write('/x','y',false)",
              "SELECT dblink_connect('host=x')", "SELECT lo_get(1)", "SELECT * FROM pg_ls_logdir()",
              "SELECT query_to_xml('select * from sales.payments', true, true, '')", "SELECT 'abc"]:
        bad(s)
    assert ok('SELECT * FROM "orders"') and ok("SELECT * FROM ORDERS")
    assert validate('SELECT * FROM "Orders"', {"public.Orders"}, "public", 5)  # real mixed-case table
    B = {"shop.orders"}
    assert validate("select * from orders", B, "shop", 10, "mysql").endswith("LIMIT 10")
    for s in ["SELECT SLEEP(10) FROM orders", "SELECT * FROM Orders", "SELECT * FROM orders INTO OUTFILE '/tmp/x'", "SELECT * FROM mysql.user"]:
        try:
            validate(s, B, "shop", 10, "mysql")
            raise AssertionError(s)
        except UnsafeSQL:
            pass
    print("sql_guard self-check OK")
