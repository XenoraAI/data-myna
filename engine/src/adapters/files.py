"""Loaded files: one DuckDB database per data source. files/store.py fills it, and the SQL Editor may change it. Every
connection is locked down, so a statement can never reach another file, the network, or change its own settings.
Reads run one checked statement in a read-only transaction; only Writer, opened by adapters/changes.py, can write."""
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import duckdb

from adapters.base import SqlAdapter, data_type, json_safe
from common import cancel, config
from domain.errors import ConnectorError
from domain.models import Column, Step, Table, TestResult

LOCKED = {"enable_external_access": "false", "autoinstall_known_extensions": "false",
          "autoload_known_extensions": "false", "lock_configuration": "true"}
WAIT_SECONDS = 120
_READS = {duckdb.StatementType.SELECT, duckdb.StatementType.EXPLAIN, duckdb.StatementType.MULTI}  # MULTI: a PIVOT
_ROWS = {duckdb.StatementType.INSERT, duckdb.StatementType.UPDATE, duckdb.StatementType.DELETE, duckdb.StatementType.MERGE_INTO}
_CHANGES = {*_ROWS, duckdb.StatementType.SELECT, duckdb.StatementType.CREATE, duckdb.StatementType.ALTER, duckdb.StatementType.DROP}


class _Gate:
    """Who may open one database file now. In one process DuckDB opens a file either read-only or for writing, so
    readers that come while somebody writes open it like the writer, and only their transaction is read-only."""

    def __init__(self):
        self.changed, self.users, self.mode, self.writing = threading.Condition(), 0, "read", False

    def _free(self, how: str) -> bool:
        if how == "read":
            return not self.users or self.mode != "alone"
        return not self.users or (how == "write" and self.mode == "write" and not self.writing)

    @contextmanager
    def use(self, how: str):
        """how: read (beside anybody), write (one at a time, beside readers), alone. Gives the mode to open the file in."""
        until = time.monotonic() + WAIT_SECONDS
        with self.changed:
            while not self._free(how):
                cancel.check()
                if time.monotonic() > until:
                    raise ConnectorError("BUSY", "Another question or change is still using this data.", "Wait until it is done, then try again.")
                self.changed.wait(0.2)
            self.mode = self.mode if self.users and how == "read" else how
            self.users += 1
            self.writing = self.writing or how == "write"
            mode = self.mode
        try:
            yield mode
        finally:
            with self.changed:
                self.users -= 1
                self.writing = self.writing and how != "write"
                self.changed.notify_all()


_gates: dict[str, _Gate] = {}


def gate(path: str) -> _Gate:
    return _gates.setdefault(path, _Gate())


def _one(conn, query: str, kinds: set):
    """The query as one statement of these kinds. DuckDB would run several, and a COMMIT ends the read-only transaction."""
    found = conn.extract_statements(query)
    if len(found) != 1 or found[0].type not in kinds:
        raise ConnectorError("UNSAFE_SQL", "This statement is not allowed here.")
    return found[0]


@contextmanager
def _time_limit(conn, timeout_ms: int):
    timed_out = threading.Event()

    def expire():
        timed_out.set()
        conn.interrupt()

    timer = threading.Timer(timeout_ms / 1000, expire)
    timer.start()
    try:
        yield
    except duckdb.Error as e:
        if timed_out.is_set():
            raise ConnectorError("TIMEOUT", f"The query took longer than {timeout_ms // 1000} seconds and was stopped.") from e
        raise
    finally:
        timer.cancel()


class Writer:
    """Connection and cursor in one, as adapters/changes.py uses them: one transaction, one checked statement at a time."""

    def __init__(self, path: str, timeout_ms: int):
        self.timeout_ms, self.description, self.rowcount = timeout_ms, None, -1
        self._turn = gate(path).use("write")
        self._turn.__enter__()
        try:
            self.conn = duckdb.connect(path, config=LOCKED)
            self.conn.execute("begin")
        except BaseException:
            self.close()
            raise

    def execute(self, sql: str, params=()) -> None:
        one = _one(self.conn, sql, _CHANGES)
        with _time_limit(self.conn, self.timeout_ms):
            res = self.conn.execute(one, list(params))
        self.rowcount = res.rowcount
        # DuckDB answers a change with a row that holds the count: only a query and RETURNING have rows of their own.
        shows = one.type == duckdb.StatementType.SELECT or (one.type in _ROWS and re.search(r"\breturning\b", sql, re.I))
        self.description = res.description if shows else None

    def fetchmany(self, n: int) -> list:
        return self.conn.fetchmany(n)

    def nextset(self) -> None:
        return None

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def close(self) -> None:
        if self._turn:
            turn, self._turn = self._turn, None
            try:
                if conn := getattr(self, "conn", None):
                    conn.close()
            finally:
                turn.__exit__(None, None, None)


def _guess_links(tables: list[Table]) -> None:
    """Files have no keys. When exactly one table starts with customer_id, that column elsewhere points at it."""
    first = [t.columns[0].name for t in tables if t.columns]
    owners = {t.columns[0].name: t for t in tables if t.columns and t.columns[0].name.endswith("_id") and first.count(t.columns[0].name) == 1}
    for t in tables:
        for c in t.columns:
            owner = owners.get(c.name)
            if owner is t:
                c.isPrimaryKey = True
            elif owner:
                c.foreignKey = {"table": owner.id, "column": c.name}


class FilesAdapter(SqlAdapter):
    connector = "files"
    dialect_name = "DuckDB"
    sqlglot_dialect = "duckdb"

    @contextmanager
    def _open(self):
        path = self.cfg.file_path
        if not path or not Path(path).exists():
            raise ConnectorError("FILES_MISSING", "This source has no loaded files.", "Add a file to it.")
        with gate(path).use("read") as mode:
            conn = duckdb.connect(path, read_only=mode == "read", config=LOCKED)
            try:
                yield conn
            finally:
                conn.close()

    def default_schema(self) -> str:
        return "main"

    def place(self) -> str:
        return self.cfg.file_path

    def nameless(self) -> bool:
        return False

    def uri_display(self) -> str:
        return ""

    def test(self) -> TestResult:
        step = Step("open", "Open the loaded files")
        try:
            tables = self.introspect()
            step.state, step.detail = "passed", f"{len(tables)} tables"
            return TestResult(ok=True, steps=[step], serverVersion=f"DuckDB {duckdb.__version__}")
        except (ConnectorError, duckdb.Error) as e:
            step.state, step.detail = "failed", str(e)
            return TestResult(ok=False, steps=[step], error={"code": getattr(e, "code", "FILES_UNREADABLE"), "message": str(e),
                                                              "hint": getattr(e, "hint", None) or "Add the files again."})

    def introspect(self) -> list[Table]:
        with self._open() as conn:
            size = Path(self.cfg.file_path).stat().st_size
            tables = {}
            conn.execute("begin transaction read only")
            for name, kind, comment in conn.execute(
                    "select table_name, 'table', comment from duckdb_tables() where not internal union all "
                    "select view_name, 'view', comment from duckdb_views() where not internal order by 1").fetchall():
                tables[name] = Table(id=f"main.{name}", schema="main", name=name, kind=kind, rowCount=None, comment=comment or "")
            stored = [t for t in tables.values() if t.kind == "table"]
            for t in stored:
                t.rowCount = conn.execute(f"select count(*) from main.{self.quoted(t.name)}").fetchone()[0]
                t.sizeBytes = size // len(stored)  # DuckDB keeps no size per table
            for table, col, native, nullable in conn.execute(
                    "select table_name, column_name, data_type, is_nullable from duckdb_columns() where not internal "
                    "order by table_name, column_index").fetchall():
                if table in tables:
                    tables[table].columns.append(Column(name=col, nativeType=native, dataType=data_type(native), nullable=nullable))
            _guess_links(stored)
            return list(tables.values())

    def run_readonly(self, query: str, max_rows: int, timeout_ms: int | None = None) -> dict:
        timeout_ms = timeout_ms or config.SQL_TIMEOUT_MS
        with self._open() as conn:
            t0 = time.perf_counter()
            with _time_limit(conn, timeout_ms), cancel.stoppable(conn.interrupt):
                res = self._read(conn, query)
                columns = [d[0] or f"column{i}" for i, d in enumerate(res.description or [], 1)]
                fetched = res.fetchmany(max_rows + 1)
            rows = [[json_safe(v) for v in r] for r in fetched[:max_rows]]
            return {"columns": columns, "rows": rows, "rowCount": len(rows), "truncated": len(fetched) > max_rows,
                    "elapsedMs": round((time.perf_counter() - t0) * 1000)}

    @staticmethod
    def _read(conn, query: str):
        one = _one(conn, query, _READS)
        conn.execute("begin transaction read only")
        return conn.execute(one)

    def stream(self, query: str, timeout_ms: int = config.EXPORT_TIMEOUT_MS):
        with self._open() as conn, cancel.stoppable(conn.interrupt):
            res = self._read(conn, query)
            yield [d[0] for d in res.description or []]
            while batch := res.fetchmany(2000):
                cancel.check()
                yield [list(r) for r in batch]

    def explain(self, query: str) -> None:
        with self._open() as conn:
            self._read(conn, "explain " + query)

    # ── changes (adapters/changes.py) ──
    def connect(self, readonly=True, timeout_ms=None):
        if readonly:
            raise NotImplementedError  # reads use _open()
        if not Path(self.cfg.file_path or " ").exists():
            raise ConnectorError("FILES_MISSING", "This source has no loaded files.", "Add a file to it.")
        return Writer(self.cfg.file_path, timeout_ms or config.CHANGE_TIMEOUT_MS)

    def user_cursor(self, conn):
        return conn

    def run_user_query(self, cur, query: str, params=None) -> None:
        if params is None:
            cur.execute(query)
        else:  # row_edits.py writes %s for a value and %% for a percent sign
            cur.execute(re.sub("%(.)", lambda m: "?" if m[1] == "s" else "%", query), params)

    def stop_query(self, conn) -> None:
        conn.conn.interrupt()

    def connection_lost(self, e: Exception) -> bool:
        return False

    # Hooks of the network engines; nothing above calls them.
    def tls_in_use(self, conn, cur): raise NotImplementedError
    def pretty_version(self, raw): raise NotImplementedError
    def write_privileges(self, cur, user, db): raise NotImplementedError
    def count_tables(self, cur, db): raise NotImplementedError
    def introspect_catalog(self, cur): raise NotImplementedError
