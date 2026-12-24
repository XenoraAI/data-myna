"""The one way DataMyna writes to a database: a transaction for statements the person has just confirmed in the
SQL Editor. Only service/editor_service.py uses it; every other query goes through run_readonly."""
import time

from adapters.base import SqlAdapter, json_safe
from common import cancel, config
from domain.errors import ConnectorError

CHECK = "Look at the data before you run it again."


class ResultUnknown(ConnectorError):
    def __init__(self, message: str):
        super().__init__("RESULT_UNKNOWN", message, CHECK)


class Changes:
    """Nothing is saved until commit(). close() without it undoes everything the database can undo."""

    def __init__(self, adapter: SqlAdapter, timeout_ms: int = config.CHANGE_TIMEOUT_MS):
        self.adapter = adapter
        self.saved = False  # the last statement saved itself and all before it (MySQL: a table change)
        self.conn = adapter.open(readonly=False, timeout_ms=timeout_ms)
        try:
            self.cur = adapter.user_cursor(self.conn)
            adapter.begin_changes(self.cur, timeout_ms)
        except Exception:
            self.close()
            raise

    def run(self, sql: str, params=None, structure: bool = False, max_rows: int = config.SQL_MAX_ROWS) -> dict:
        t0, cur, a = time.perf_counter(), self.cur, self.adapter
        try:
            with cancel.stoppable(lambda: a.stop_query(self.conn)):
                a.run_user_query(cur, sql, params)
                columns = [d[0] or f"column{i}" for i, d in enumerate(cur.description or [], 1)]
                fetched = cur.fetchmany(max_rows + 1) if columns else []
                affected = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 and not structure else None
                while cur.nextset():  # an error can come after the first result
                    pass
        except Exception as e:
            cause = e.__cause__ if isinstance(e, cancel.Cancelled) else e
            if structure and a.saves_structure_at_once and (cause is None or a.connection_lost(cause)):
                raise ResultUnknown("The statement was interrupted. This database saves such changes at once, so it may or may not "
                                    "have been saved.") from e
            self.saved = self._ended(failed=True)
            raise
        self.saved = self._ended(failed=False)
        rows = [[json_safe(v) for v in (r.values() if isinstance(r, dict) else r)] for r in fetched[:max_rows]]
        return {"columns": columns, "rows": rows, "rowCount": len(rows), "truncated": len(fetched) > max_rows, "affected": affected,
                "elapsedMs": round((time.perf_counter() - t0) * 1000)}

    def _ended(self, failed: bool) -> bool:
        try:
            return self.adapter.transaction_ended(self.conn, self.cur, failed)
        except Exception:
            if failed:  # the connection is gone, and with it what was not saved
                return False
            raise

    def commit(self) -> None:
        cancel.check()  # the last moment to stop: from here on the answer is the server's
        try:
            self.conn.commit()
        except Exception as e:
            if self.adapter.connection_lost(e):
                raise ResultUnknown("The connection was lost while the changes were being saved. They may or may not have been saved.") from e
            raise

    def close(self) -> None:
        """Closing makes the server undo what was not committed."""
        try:
            self.conn.rollback()
        except Exception:  # already gone
            pass
        try:
            self.conn.close()
        except Exception:
            pass
