"""Editing rows of one table in the SQL Editor's grid: reads them as exact text, and builds one INSERT, UPDATE or
DELETE per changed row. Names come from the catalog and are quoted; values are always bound parameters."""
import re
from dataclasses import dataclass, field
from decimal import Decimal

from adapters.base import SqlAdapter
from adapters.structure import structure
from domain.errors import ConnectorError


@dataclass
class Edit:
    kind: str                       # INSERT | UPDATE | DELETE
    parts: list = field(default_factory=list)  # SQL text, and values as one-item tuples

    def sql(self) -> str:
        return "".join("%s" if isinstance(p, tuple) else p.replace("%", "%%") for p in self.parts)

    def params(self) -> tuple:
        return tuple(p[0] for p in self.parts if isinstance(p, tuple))

    def shown(self, backslash: bool) -> str:
        """The same statement with its values in place, for people."""
        def value(v):
            if v is None:
                return "NULL"
            text = str(v).replace("\\", "\\\\") if backslash else str(v)
            return text if isinstance(v, (int, Decimal)) else "'" + text.replace("'", "''") + "'"
        return "".join(value(p[0]) if isinstance(p, tuple) else p for p in self.parts)


_MYSQL_BINARY = re.compile(r"^(bit|binary|varbinary|\w*blob|geometry|point|linestring|polygon|multi\w+|geom\w+|vector)\b", re.I)
_MSSQL_FIXED = re.compile(r"^(timestamp|rowversion|image|text|ntext|sql_variant|geometry|geography|hierarchyid)\b", re.I)
# DuckDB: lists, structs and the like, and bytes
_DUCKDB_PARTS = re.compile(r"\]$|^(struct|map|union|variant|blob|bit|geometry)\b", re.I)
_ROW = re.compile(r"(\d+):([0-9a-f]{32})")
_CHARS = re.compile(r"^n?(var)?char\b", re.I)


class Table:
    def __init__(self, a: SqlAdapter, schema: str, name: str):
        self.a, self.s = a, structure(a, schema, name)
        self.name = f"{a.quoted(schema)}.{a.quoted(name)}"
        self.columns = {c["name"]: c for c in self.s["columns"]}
        self.files = a.connector == "files"
        # Loaded files have no primary key. A row is named by its place in the table and a hash of all its values:
        # DuckDB may use a place again, and then the values must be the same too.
        self.key = ["_row"] if self.files else self.s["primaryKey"]

    def why_not(self) -> str | None:
        """Why its rows cannot be edited, or None."""
        if self.files:
            if self.s["view"]:
                return "This is a view. Edit the rows of the table it reads."
            if {"rowid", "_row"} & {n.lower() for n in self.columns}:
                return "A column of this table is called rowid or _row, a name that DataMyna needs to tell rows apart. Change it with SQL."
            return None
        if not self.key:
            return "This table has no primary key, so DataMyna cannot tell its rows apart. It can only be read."
        if any(self._opaque(self.columns[k]) for k in self.key):
            return "The primary key of this table has a type that cannot be edited here."
        return None

    def _opaque(self, c: dict) -> bool:
        return bool((self.a.connector == "sqlserver" and _MSSQL_FIXED.match(c["type"]))
                    or (self.files and _DUCKDB_PARTS.search(c["type"]))
                    or (self.a.saves_structure_at_once and _MYSQL_BINARY.match(c["type"])))

    def editable(self, c: dict) -> bool:
        return not self._opaque(c) and c["auto"] not in ("generated", "identity always")

    # ── one column as text and back, exactly ──
    def _style(self, c: dict) -> int:
        t = c["type"].lower()
        return 3 if t in ("float", "real") else 2 if "money" in t else 1 if "binary" in t else 121

    def _text(self, c: dict) -> str:
        q = self.a.quoted(c["name"])
        if self.files:
            return f"cast({q} as varchar)"
        if self._opaque(c):
            return f"case when {q} is null then null else '(binary)' end"
        if self.a.connector == "postgres":
            return f"{q}::text"
        if self.a.connector == "sqlserver":
            return f"convert(nvarchar(max), {q}, {self._style(c)})"
        return f"cast({q} as char)"

    def _value(self, c: dict, v: str | None, key: bool = False) -> list:
        if self.a.connector == "sqlserver" and v is not None and (key or not _CHARS.match(c["type"])):
            t = "varbinary(max)" if "binary" in c["type"] else c["type"]
            return [f"convert({t}, ", (v,), f", {self._style(c)})"]
        if self.files:
            return ["cast(", (v,), f" as {c['type']})"]
        if key and self.a.saves_structure_at_once and v is not None:  # MySQL compares a number with text as floats
            if re.search(r"int\b", c["type"], re.I):
                return [(int(v),)]
            if c["type"].lower().startswith("decimal"):
                return [(Decimal(v),)]
        return [(v,)]

    def _unchanged(self, c: dict, was: str | None) -> list:
        text = self._text(c)
        if self.a.connector == "postgres":
            return [f"{text} is not distinct from ", (was,)]
        if self.a.connector == "sqlserver":
            exact = "collate Latin1_General_BIN2"
            return [f"exists (select {text} {exact} intersect select cast(", (was,), f" as nvarchar(max)) {exact})"]
        return [f"cast({text} as binary) <=> cast(", (was,), " as binary)"]

    # ── what the editor needs ──
    def select(self, limit: int) -> str:
        cols = ", ".join(f"{self._text(c)} as {self.a.quoted(n)}" for n, c in self.columns.items())
        if self.files:
            row = "" if self.why_not() else ", rowid || ':' || md5(cast(_row as varchar)) as _row"
            return f"select {cols}{row} from {self.name} as _row{' order by rowid' if row else ''} limit {int(limit)}"
        order = f" order by {', '.join(self.a.quoted(k) for k in self.key)}" if self.key else ""
        top, end = (f"top {int(limit)} ", "") if self.a.connector == "sqlserver" else ("", f" limit {int(limit)}")
        return f"select {top}{cols} from {self.name}{order}{end}"

    def edit(self, e: dict) -> Edit:
        """e: {type, key: {column: text}, set: {column: text or None}, was: {column: text or None}}"""
        kind, sets = e["type"].upper(), e.get("set") or {}
        q = self.a.quoted
        for n in sets:
            if n not in self.columns or not self.editable(self.columns[n]):
                raise ConnectorError("NOT_EDITABLE", f"The column {n} cannot be changed here.")
        if kind == "INSERT":
            if not sets:
                return Edit(kind, [f"INSERT INTO {self.name} " + ("() VALUES ()" if self.a.saves_structure_at_once else "DEFAULT VALUES")])
            parts: list = [f"INSERT INTO {self.name} ({', '.join(q(n) for n in sets)}) VALUES ("]
            for i, (n, v) in enumerate(sets.items()):
                parts += [", " if i else "", *self._value(self.columns[n], v)]
            return Edit(kind, [*parts, ")"])
        key, was = e.get("key") or {}, e.get("was") or {}
        if set(key) != set(self.key) or any(v is None for v in key.values()):
            raise ConnectorError("NOT_EDITABLE", "The row to change is not named by its primary key.")
        where: list = []
        if self.files:
            if not (row := _ROW.fullmatch(key["_row"])):
                raise ConnectorError("NOT_EDITABLE", "The row to change is not named.")
            where = [" AS _row WHERE rowid = ", (int(row[1]),), " AND md5(cast(_row as varchar)) = ", (row[2],)]
            if kind == "UPDATE":
                where[0] = where[0].removeprefix(" AS _row")
        for k in [] if self.files else self.key:
            where += [" AND " if where else " WHERE ", f"{q(k)} = ", *self._value(self.columns[k], key[k], key=True)]
        if kind == "DELETE":
            return Edit(kind, [f"DELETE FROM {self.name}", *where])
        if not sets or set(was) != set(sets):
            raise ConnectorError("NOT_EDITABLE", "There is nothing to change in this row.")
        parts = [f"UPDATE {self.name}{' AS _row' if self.files else ''} SET "]
        for i, (n, v) in enumerate(sets.items()):
            parts += [", " if i else "", f"{q(n)} = ", *self._value(self.columns[n], v)]
        parts += where
        for n in [] if self.files else sets:
            if n not in self.key:  # the key itself is already compared
                parts += [" AND ", *self._unchanged(self.columns[n], was[n])]
        return Edit(kind, parts)
