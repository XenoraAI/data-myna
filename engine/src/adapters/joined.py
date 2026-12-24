"""The rows that one question fetched from several sources, side by side in a private DuckDB in memory. It exists only
for that question: nothing is written to disk, and a query here reaches no file, no network and no other table."""
import hashlib
import json
import re
from contextlib import contextmanager

import duckdb

from adapters.files import LOCKED, FilesAdapter
from domain.errors import ConnectorError
from domain.models import ConnectionConfig
from security.personal import HIDDEN

_KINDS = {bool: "BOOLEAN", int: "BIGINT", float: "DOUBLE"}
_MIDNIGHT = re.compile(r"^(\d{4}-\d\d-\d\d)[T ]00:00:00(\.0+)?(Z|\+00(:?00)?)?$")
_DECIMAL = re.compile(r"^-?\d+\.\d+$")


def key(v, hidden: bool = False) -> str | None:
    """A value to match on, the same text whatever type its database gave it: 7, 7.0 and " 7 " are one key, and so are
    a date and that date at midnight. Zeros in front stay: "007" is not 7."""
    if v is None:
        return None
    text = (str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)).strip().casefold()
    if day := _MIDNIGHT.match(text.upper()):
        text = day[1]
    elif _DECIMAL.match(text):
        text = text.rstrip("0").rstrip(".")
    text = text.strip("{}")  # SQL Server and Excel write a UUID in braces
    if not text:
        return None  # blank is not a value: two blanks do not match
    return hashlib.sha256(text.encode()).hexdigest() if hidden else text


def _kind(values: list) -> str:
    kinds = {type(v) for v in values if v is not None}
    if kinds == {int, float}:
        return "DOUBLE"
    if len(kinds) != 1 or (kinds == {int} and any(v is not None and abs(v) >= 2**63 for v in values)):
        return "VARCHAR"
    return _KINDS.get(kinds.pop(), "VARCHAR")


def _text(v):
    return v if v is None or isinstance(v, str) else json.dumps(v, default=str)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class Joined(FilesAdapter):
    """FilesAdapter's checks, timeout and Stop, on a database in memory. Close it when the question is answered."""

    def __init__(self):
        super().__init__(ConnectionConfig())
        # temp_directory "": what does not fit in memory fails. It is never spilled to disk.
        self.conn = duckdb.connect(":memory:", config={**LOCKED, "memory_limit": "1GB", "temp_directory": ""})

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def _open(self):
        try:
            yield self.conn
        finally:
            try:
                self.conn.rollback()
            except duckdb.Error:
                pass  # no transaction was started

    def load(self, table: str, columns: list[str], rows: list[list], keys: dict[str, tuple[str, bool]], personal: set[str] = frozenset()) -> None:
        """keys: {"match_1": (column, personal)}. A match column holds key(value). A personal column (an email, say) is
        there only as a hash, so no query can show it. personal: columns to cover, in lower case."""
        at = {c.lower(): i for i, c in enumerate(columns)}
        if len(at) < len(columns):
            raise ConnectorError("SAME_NAME", f"{table}: two columns have the same name. Give each its own alias.")
        if taken := [c for c in at if c.startswith("match_")]:
            raise ConnectorError("SAME_NAME", f"{table}: rename {taken[0]}; the app adds the match_ columns itself.")
        if missing := [c for c, _ in keys.values() if c.lower() not in at]:
            raise ConnectorError("NO_KEY", f"{table}: the query does not return its match column {missing[0]}.")
        hidden = {c.lower() for c, hide in keys.values() if hide}
        data = [(c, _kind(v := [r[i] for r in rows]), v) for i, c in enumerate(columns) if c.lower() not in hidden]
        data = [(c, "VARCHAR", [x if x is None else HIDDEN for x in v]) if c.lower() in personal else (c, k, v) for c, k, v in data]
        data = [(c, k, [_text(x) for x in v] if k == "VARCHAR" else v) for c, k, v in data]
        data += [(m, "VARCHAR", [key(r[at[c.lower()]], hide) for r in rows]) for m, (c, hide) in keys.items()]
        self.conn.execute(f"create table {_q(table)} ({', '.join(f'{_q(c)} {k}' for c, k, _ in data)})")
        shape = json.dumps([{f"c{i}": k for i, (_, k, _) in enumerate(data)}])
        for start in range(0, len(rows), 20_000):
            part = [{f"c{i}": v[n] for i, (_, _, v) in enumerate(data)} for n in range(start, min(start + 20_000, len(rows)))]
            self.conn.execute(f"insert into {_q(table)} select unnest(from_json(?::json, '{shape}'), recursive := true)", [json.dumps(part)])

    def matched(self, left: str, right: str, on: list[str]) -> dict:
        """How many different keys each side has, how many of them the other side has too, and whether both sides
        repeat a key: joining those counts rows more than once."""
        cols, some = ", ".join(on), " and ".join(f"{m} is not null" for m in on)

        def one(sql: str) -> int:
            return self.conn.execute(sql).fetchone()[0]

        def keys(t: str) -> str:
            return f"select distinct {cols} from {_q(t)} where {some}"

        def repeated(t: str) -> set:
            return {tuple(r) for r in self.conn.execute(f"select {cols} from {_q(t)} where {some} group by {cols} having count(*) > 1").fetchall()}
        return {"found": one(f"select count(*) from ({keys(left)} intersect {keys(right)})"), "left": one(f"select count(*) from ({keys(left)})"),
                "right": one(f"select count(*) from ({keys(right)})"), "repeated": bool(repeated(left) & repeated(right))}
