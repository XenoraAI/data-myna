"""PostgreSQL adapter (psycopg 3)."""
import re

import certifi
import psycopg
from psycopg.rows import dict_row, tuple_row

from adapters.base import SqlAdapter, data_type, tls_files
from common import config
from domain.errors import ConnectorError
from domain.models import Column, Table

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")


class PostgresAdapter(SqlAdapter):
    connector = "postgres"
    dialect_name = "PostgreSQL"
    sqlglot_dialect = "postgres"
    default_port = 5432
    connect_errors = (psycopg.OperationalError,)

    sign_in_databases = ("postgres", "<user>", "template1")
    databases_sql = """select datname as name, datistemplate as system, datname = current_database() as own from pg_database
        where datallowconn and has_database_privilege(datname, 'CONNECT') order by 1"""
    schemas_sql = """select nspname as name, nspname like 'pg\\_%' or nspname = 'information_schema' as system from pg_namespace
        where has_schema_privilege(oid, 'USAGE') and nspname !~ '^pg_(toast|temp)' order by 1"""

    def default_schema(self) -> str:
        if self.schema or self.database:
            return self.schema or "public"
        return self.cfg.default_schema or "public"

    def connect(self, readonly: bool = True, timeout_ms: int | None = None):
        host, port, db, user, pw, params = self.target()
        # Bare table names must resolve where the guard resolved them (default_schema). search_path is a
        # list, so only one plain identifier passes.
        schema = self.default_schema()
        if not self.schema and not _IDENT.match(schema):
            raise ConnectorError("BAD_SCHEMA", f"Default schema '{schema}' must be a plain identifier.")
        mode = self.ssl_mode(params)
        with tls_files(self.cfg) as (cert, ca):
            tls = {"sslcert": cert, "sslkey": cert} if cert else {}
            if mode.startswith("verify"):
                tls["sslrootcert"] = ca or certifi.where()
            # No prepared statements: a pooler may hand the next transaction another server connection.
            conn = psycopg.connect(host=host, port=port, dbname=db, user=user, password=pw, sslmode=mode, **tls,
                                   connect_timeout=self.cfg.timeout, application_name="datamyna",
                                   row_factory=dict_row, autocommit=False, prepare_threshold=None)
        # Limits belong to the transaction, not the session or startup options: cloud poolers (Neon,
        # Supabase, PgBouncer, RDS Proxy) drop those or carry them over to other clients.
        # One connection = one transaction, so they hold until the caller's rollback.
        try:
            conn.read_only = readonly
            conn.execute("select set_config('statement_timeout', %s, true), set_config('search_path', %s, true)",
                         (str(int(timeout_ms or config.SQL_TIMEOUT_MS)), self.quoted(schema)))  # quoted: keeps its case
        except Exception:
            conn.close()
            raise
        return conn

    def user_cursor(self, conn):
        return conn.cursor(row_factory=tuple_row)

    def run_user_query(self, cur, query: str, params=None) -> None:
        # Pipeline mode uses the extended protocol: the server refuses "rollback; delete ..." in one string,
        # which would otherwise leave the read-only transaction if the SQL guard ever missed it.
        with cur.connection.pipeline():
            cur.execute(query, params)

    def begin_changes(self, cur, timeout_ms: int) -> None:
        cur.execute("select set_config('standard_conforming_strings', 'on', true)")  # as the app reads the statements

    def connection_lost(self, e: Exception) -> bool:
        return not isinstance(e, psycopg.Error) or not e.sqlstate or e.sqlstate.startswith(("08", "57P", "40003"))

    def error_place(self, e: Exception) -> int | None:
        place = e.diag.statement_position if isinstance(e, psycopg.Error) else None
        return int(place) - 1 if place else None

    def stream_cursor(self, conn):
        return conn.cursor("datamyna", row_factory=tuple_row)

    def stop_query(self, conn) -> None:
        conn.cancel_safe(timeout=5)

    def tls_in_use(self, conn, cur) -> bool:
        return bool(conn.pgconn.ssl_in_use)

    def pretty_version(self, raw: str) -> str:
        return " ".join(raw.split()[:2])

    def write_privileges(self, cur, user: str, db: str) -> str:
        cur.execute("select rolsuper from pg_roles where rolname = current_user")
        if (cur.fetchone() or {}).get("rolsuper"):
            return "change any data (superuser)"
        cur.execute("""select string_agg(distinct privilege_type, ', ') as p
                       from information_schema.role_table_grants
                       where grantee = current_user and privilege_type in ('INSERT','UPDATE','DELETE','TRUNCATE')""")
        p = (cur.fetchone() or {}).get("p")
        return f"{p.lower()} rows" if p else ""

    def count_tables(self, cur, db: str) -> int:
        cur.execute("""select count(*) as n from information_schema.tables
                       where table_schema not in ('pg_catalog','information_schema')""")
        return int((cur.fetchone() or {}).get("n") or 0)

    def system_tables(self, schema: str) -> list[Table]:
        """What introspect() leaves out: the tables of one system schema."""
        conn = self.open(readonly=True, timeout_ms=30000)
        try:
            return self.introspect_catalog(conn.cursor(), schema)
        finally:
            conn.close()

    def introspect_catalog(self, cur, system: str = "") -> list[Table]:
        cur.execute("""
            select n.nspname as schema, c.relname as name, c.relkind as kind, c.reltuples::bigint as est,
                   coalesce(obj_description(c.oid, 'pg_class'), '') as comment,
                   pg_total_relation_size(c.oid) as size, c.oid as oid
            from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where c.relkind in ('r','v','m','p','f') and not c.relispartition
              and case when %s <> '' then n.nspname = %s else n.nspname not in ('pg_catalog','information_schema')
                  and n.nspname not like 'pg_toast%%' and n.nspname not like 'pg_temp%%' end and has_schema_privilege(n.oid, 'USAGE')
            order by 1, 2""", (system, system))
        rels = cur.fetchall()
        if not rels:
            return []
        oids = [r["oid"] for r in rels]
        cur.execute("""
            select a.attrelid as oid, a.attname as name, format_type(a.atttypid, a.atttypmod) as type,
                   not a.attnotnull as nullable, coalesce(col_description(a.attrelid, a.attnum), '') as comment
            from pg_attribute a
            where a.attrelid = any(%s) and a.attnum > 0 and not a.attisdropped
            order by a.attrelid, a.attnum""", (oids,))
        cols = cur.fetchall()
        cur.execute("""
            select con.conrelid as oid, con.contype as t, a.attname as col,
                   fn.nspname as fschema, fc.relname as ftable, fa.attname as fcol
            from pg_constraint con
            cross join lateral unnest(con.conkey) with ordinality as k(attnum, ord)
            join pg_attribute a on a.attrelid = con.conrelid and a.attnum = k.attnum
            left join pg_class fc on fc.oid = con.confrelid
            left join pg_namespace fn on fn.oid = fc.relnamespace
            left join pg_attribute fa on fa.attrelid = con.confrelid and fa.attnum = con.confkey[k.ord]
            where con.conrelid = any(%s) and con.contype in ('p','f') and array_length(con.conkey, 1) = 1
            """, (oids,))
        keys = cur.fetchall()
        pk = {(k["oid"], k["col"]) for k in keys if k["t"] == "p"}
        fk = {(k["oid"], k["col"]): {"table": f"{k['fschema']}.{k['ftable']}", "column": k["fcol"]}
              for k in keys if k["t"] == "f"}
        by_oid: dict[int, Table] = {}
        out = []
        for r in rels:
            kind = "view" if r["kind"] in ("v", "m") else "table"
            t = Table(id=f"{r['schema']}.{r['name']}", schema=r["schema"], name=r["name"], kind=kind,
                      rowCount=int(r["est"]) if r["est"] is not None and r["est"] >= 0 else None,
                      sizeBytes=int(r["size"] or 0), comment=r["comment"])
            by_oid[r["oid"]] = t
            out.append(t)
        for c in cols:
            t = by_oid.get(c["oid"])
            if t:
                t.columns.append(Column(name=c["name"], nativeType=c["type"], dataType=data_type(c["type"]),
                                        nullable=c["nullable"], isPrimaryKey=(c["oid"], c["name"]) in pk,
                                        foreignKey=fk.get((c["oid"], c["name"])), comment=c["comment"]))
        # Never-analyzed small tables report -1 rows: count those exactly (cheap, capped).
        for t in [] if system or self.database else out:  # not while someone looks around on the server
            if t.rowCount is None and t.kind == "table" and (t.sizeBytes or 0) < 50 * 1024 * 1024:
                try:
                    with cur.connection.transaction():  # savepoint: an error must not end the read-only transaction
                        cur.execute(f'select count(*) as n from "{t.schema}"."{t.name}"')
                        t.rowCount = int(cur.fetchone()["n"])
                except psycopg.Error:
                    pass
        return out
