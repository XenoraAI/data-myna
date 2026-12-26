"""Ports: what the application layer needs from the outside world. Adapters implement them."""
from abc import ABC, abstractmethod

from domain.models import ConnectionConfig, Table, TestResult


class DatabaseAdapter(ABC):
    """One engine (Postgres, MySQL, MariaDB, SQL Server, MongoDB, uploaded files). Every query is read-only."""

    connector: str = ""          # id used in the API: postgres | mysql | mariadb | sqlserver | mongodb | files
    dialect_name: str = ""       # shown to the LLM, e.g. "PostgreSQL"
    sqlglot_dialect: str = ""    # parser dialect for the SQL guard ("" = not SQL)
    supports_nl_sql: bool = True
    # Another place on the same server, only for the SQL Editor. EditorService sets it, to names the server listed.
    # Empty: the source's own. Everything else about the connection stays as saved.
    database: str = ""
    schema: str = ""

    def __init__(self, cfg: ConnectionConfig):
        self.cfg = cfg

    @abstractmethod
    def test(self) -> TestResult:
        """Step-by-step connection check (DNS, network, TLS, auth, permissions, catalog)."""

    @abstractmethod
    def introspect(self) -> list[Table]:
        """Tables/collections with columns, keys and row counts."""

    def read_fields(self, live: list[Table], ids: set[str]) -> None:
        """Fills in, in place, the tables of `live` with these ids that introspect() only named (read=False). One that
        cannot be read leaves the list."""

    @abstractmethod
    def run_readonly(self, query: str, max_rows: int, timeout_ms: int | None = None) -> dict:
        """{columns, rows, rowCount, truncated, elapsedMs}. Must never write."""

    @abstractmethod
    def default_schema(self) -> str:
        """Schema (or database) that bare table names resolve to."""

    def place(self) -> str:
        """Which database this is, without the login: the same text for the same server, database and default schema."""
        return self.default_schema()

    def nameless(self) -> bool:
        """No database is named, so there is nothing to read yet. test() and databases() still work."""
        return False

    def databases(self) -> list[dict]:
        """[{name, system, own}] that this login may open. Default: the idea does not exist here (files)."""
        return []

    def schemas(self) -> list[dict]:
        """[{name, system}] of the open database. Empty where a database has no schemas inside."""
        return []

    def uri_display(self) -> str:
        """The connection string without its secrets. Stored in plain text and shown in the UI."""
        rest, _, query = self.cfg.uri.split("://", 1)[-1].partition("?")
        if "@" in query:  # an unescaped "?" in the password looks the same: show nothing ("connection string")
            return ""
        shown = rest.rsplit("@", 1)[-1]
        return f"{shown.split('/')[0]}/{self.cfg.chosen_database}" if self.cfg.chosen_database else shown

    def explain(self, query: str) -> None:
        """Plan the query without running it; raise on error. Default: no-op."""

    def distinct_values(self, schema: str, table: str, column: str, limit: int = 12) -> list[str] | None:
        """Up to `limit` distinct values when the column has few, else None. Default: unknown."""
        return None
