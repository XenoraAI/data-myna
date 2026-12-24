"""MariaDB adapter: MySQL wire protocol, different timeout setting and version string."""
from adapters.mysql import MySQLAdapter


class MariaDBAdapter(MySQLAdapter):
    connector = "mariadb"
    dialect_name = "MariaDB"

    def begin_readonly(self, cur, timeout_ms: int) -> None:
        cur.execute(f"SET SESSION max_statement_time = {timeout_ms / 1000:.1f}")
        cur.execute("SET SESSION TRANSACTION READ ONLY")  # see mysql.py
        cur.execute("START TRANSACTION READ ONLY")

    def begin_changes(self, cur, timeout_ms: int) -> None:
        cur.execute(f"SET SESSION max_statement_time = {timeout_ms / 1000:.1f}")
        super().begin_changes(cur, timeout_ms)

    def pretty_version(self, raw: str) -> str:
        return "MariaDB " + raw.split("-")[0]
