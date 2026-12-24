"""MySQL adapter (PyMySQL)."""
import ssl as ssl_lib
from urllib.parse import urlparse

import certifi
import pymysql
from pymysql.constants import CLIENT, SERVER_STATUS

from adapters.base import SqlAdapter, data_type, tls_files
from common import config
from domain.models import Column, Table


class MySQLAdapter(SqlAdapter):
    connector = "mysql"
    dialect_name = "MySQL 8"
    sqlglot_dialect = "mysql"
    default_port = 3306
    connect_errors = (pymysql.err.OperationalError,)
    quote_char = "`"

    databases_sql = """select SCHEMA_NAME as name, SCHEMA_NAME in ('information_schema', 'mysql', 'performance_schema', 'sys') as `system`,
        SCHEMA_NAME <=> database() as own from information_schema.SCHEMATA order by 1"""

    def default_schema(self) -> str:
        if self.database:
            return self.database
        if self.cfg.mode == "uri" and self.cfg.uri:
            return self.cfg.chosen_database or urlparse(self.cfg.uri).path.lstrip("/")
        return self.cfg.database

    def connect(self, readonly: bool = True, timeout_ms: int | None = None):
        host, port, db, user, pw, params = self.target()
        timeout_ms = timeout_ms or config.SQL_TIMEOUT_MS
        mode = self.ssl_mode(params)
        ssl_ctx = None
        if mode != "disable":
            with tls_files(self.cfg) as (cert, ca):
                ssl_ctx = ssl_lib.create_default_context(cafile=ca or certifi.where())
                if cert:
                    ssl_ctx.load_cert_chain(cert)
            ssl_ctx.check_hostname = mode == "verify-full"
            if mode in ("require", "prefer"):
                ssl_ctx.verify_mode = ssl_lib.CERT_NONE
        kwargs = dict(host=host, port=port, database=db or None, user=user, password=pw, charset="utf8mb4",
                      connect_timeout=self.cfg.timeout, read_timeout=timeout_ms // 1000 + 5,
                      cursorclass=pymysql.cursors.DictCursor, autocommit=False,
                      client_flag=0 if readonly else CLIENT.FOUND_ROWS)  # an update to the same value still counts its row
        try:
            return pymysql.connect(**kwargs, ssl=ssl_ctx) if ssl_ctx else pymysql.connect(**kwargs)
        except pymysql.err.OperationalError as e:
            # "prefer": server without TLS -> retry in plain text, like libpq does
            if mode == "prefer" and ssl_ctx and "SSL" in str(e).upper():
                return pymysql.connect(**kwargs)
            raise

    def user_cursor(self, conn):
        return conn.cursor(pymysql.cursors.Cursor)

    def stop_query(self, conn) -> None:
        other = self.open(timeout_ms=5000)
        try:
            other.cursor().execute(f"KILL QUERY {int(conn.thread_id())}")
        finally:
            other.close()

    def begin_readonly(self, cur, timeout_ms: int) -> None:
        try:
            cur.execute(f"SET SESSION MAX_EXECUTION_TIME = {int(timeout_ms)}")
        except pymysql.MySQLError:  # a MariaDB server added as "MySQL"
            cur.execute(f"SET SESSION max_statement_time = {timeout_ms / 1000:.1f}")
        cur.execute("SET SESSION TRANSACTION READ ONLY")  # CREATE and DROP end a transaction; this holds after it
        cur.execute("START TRANSACTION READ ONLY")

    # ── the SQL Editor ─────────────────────────────────────────────────────
    saves_structure_at_once = True

    def begin_changes(self, cur, timeout_ms: int) -> None:
        # As the app reads the statements: a backslash escapes the next character.
        cur.execute("SET SESSION sql_mode = REPLACE(@@sql_mode, 'NO_BACKSLASH_ESCAPES', '')")
        cur.execute("START TRANSACTION")

    def connection_lost(self, e: Exception) -> bool:
        code = e.args[0] if isinstance(e, pymysql.MySQLError) and e.args else 0
        return not isinstance(code, int) or not 1000 <= code < 2000 or code in (1053, 1927)  # shutdown, killed

    def transaction_ended(self, conn, cur, failed: bool) -> bool:
        if failed:  # an error does not say it, the next answer does
            cur.execute("DO 0")
        return not conn.server_status & SERVER_STATUS.SERVER_STATUS_IN_TRANS

    def stream_cursor(self, conn):
        return conn.cursor(pymysql.cursors.SSCursor)

    def table_ref(self, schema: str, table: str) -> str:
        return f"`{table}`"  # one database per connection

    def tls_in_use(self, conn, cur) -> bool:
        cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        r = cur.fetchone()
        return bool(r and r.get("Value"))

    def pretty_version(self, raw: str) -> str:
        return "MySQL " + raw.split("-")[0]

    def write_privileges(self, cur, user: str, db: str) -> str:
        cur.execute("SHOW GRANTS")
        grants = " ".join(str(list(r.values())[0]) for r in cur.fetchall()).upper()
        if "ALL PRIVILEGES" in grants:
            return "change any data (ALL PRIVILEGES)"
        found = [p for p in ("INSERT", "UPDATE", "DELETE", "DROP") if f"{p}," in grants or f"{p} ON" in grants]
        return f"{', '.join(found).lower()} data" if found else ""

    def count_tables(self, cur, db: str) -> int:
        cur.execute("select count(*) as n from information_schema.TABLES where TABLE_SCHEMA = %s", (db,))
        return int((cur.fetchone() or {}).get("n") or 0)

    def introspect_catalog(self, cur) -> list[Table]:
        _h, _p, db, _u, _pw, _ = self.target()
        cur.execute("""SELECT TABLE_NAME AS name, TABLE_TYPE AS type, TABLE_COMMENT AS comment,
                              TABLE_ROWS AS est, DATA_LENGTH + INDEX_LENGTH AS size
                       FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME""", (db,))
        rels = cur.fetchall()
        cur.execute("""SELECT TABLE_NAME AS t, COLUMN_NAME AS c, COLUMN_TYPE AS type, COLUMN_KEY AS k,
                              IS_NULLABLE AS nullable, COLUMN_COMMENT AS comment
                       FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s
                       ORDER BY TABLE_NAME, ORDINAL_POSITION""", (db,))
        cols = cur.fetchall()
        cur.execute("""SELECT TABLE_NAME AS t, COLUMN_NAME AS c, REFERENCED_TABLE_NAME AS rt,
                              REFERENCED_COLUMN_NAME AS rc
                       FROM information_schema.KEY_COLUMN_USAGE
                       WHERE TABLE_SCHEMA=%s AND REFERENCED_TABLE_NAME IS NOT NULL""", (db,))
        fk = {(f["t"], f["c"]): {"table": f"{db}.{f['rt']}", "column": f["rc"]} for f in cur.fetchall()}
        tables = {}
        for r in rels:
            is_view = r["type"] == "VIEW"
            tables[r["name"]] = Table(id=f"{db}.{r['name']}", schema=db, name=r["name"],
                                      kind="view" if is_view else "table",
                                      rowCount=None if is_view or r["est"] is None else int(r["est"]),
                                      sizeBytes=int(r["size"] or 0), comment="" if is_view else (r["comment"] or ""))
        for c in cols:
            t = tables.get(c["t"])
            if t:
                t.columns.append(Column(name=c["c"], nativeType=c["type"], dataType=data_type(c["type"]),
                                        nullable=c["nullable"] == "YES", isPrimaryKey=c["k"] == "PRI",
                                        foreignKey=fk.get((c["t"], c["c"])), comment=c["comment"] or ""))
        return list(tables.values())
