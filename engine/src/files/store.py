"""File to SQL: reads CSV, Excel and JSON files from this computer into the data source's own DuckDB database.

preview() -> the tables a file would become; load() -> all of them in one transaction, or none.
Several files can fill one table: the first makes it, the others (item["add"]) add their rows."""
import csv
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

import duckdb

from adapters.files import gate
from common import cancel, config
from domain.models import ConnectionConfig
from files.errors import FileError
from files.readers import open_table
from files.types import TypeGuess, convert, fits, is_ident

PREVIEW_ROWS, GUESS_ROWS = 50, 1000
_DS_ID = re.compile(r"ds_[0-9a-f]{16}")
_BASE_TYPE = {"integer": "BIGINT", "boolean": "BOOLEAN", "date": "DATE", "timestamp": "TIMESTAMP", "text": "VARCHAR"}
_RESERVED = {r[0] for r in duckdb.connect().execute(
    "select keyword_name from duckdb_keywords() where keyword_category <> 'unreserved'").fetchall()}


def db_path(ds_id: str) -> Path:
    if not _DS_ID.fullmatch(ds_id or ""):
        raise ValueError(f"Invalid data source id: {ds_id!r}")
    return config.FILES_DIR / f"{ds_id}.duckdb"


def connection(ds_id: str) -> ConnectionConfig:
    return ConnectionConfig(file_path=str(db_path(ds_id)))


def _beside(ds_id: str) -> tuple[Path, Path]:
    """The one step back: the database as it was before the last load, and what the app knew about it."""
    return config.FILES_DIR / f"{ds_id}.before.duckdb", config.FILES_DIR / f"{ds_id}.before.json"


def drop(ds_id: str) -> None:
    path = db_path(ds_id)
    with gate(str(path)).use("alone"):
        for p in (path, path.with_name(path.name + ".wal"), *_beside(ds_id)):
            p.unlink(missing_ok=True)


_changing: dict[str, threading.Lock] = {}


@contextmanager
def changing(ds_id: str):
    """One change or load of a source at a time, with what the app writes down about it. Questions go on meanwhile."""
    lock = _changing.setdefault(ds_id, threading.Lock())
    while not lock.acquire(timeout=0.2):
        cancel.check()
    try:
        yield
    finally:
        lock.release()


def undo(ds_id: str) -> dict:
    """Puts the database back as it was before the last load. Returns what load() was given to keep."""
    path, (before, known) = db_path(ds_id), _beside(ds_id)
    with gate(str(path)).use("alone"):
        if not before.exists() or not known.exists():
            raise FileError("There is no copy from before the last load.")
        kept = json.loads(known.read_text("utf-8"))
        path.with_name(path.name + ".wal").unlink(missing_ok=True)
        os.replace(before, path)
        known.unlink()
    return kept


def to_ident(text: str, taken: set[str] = frozenset(), fallback: str = "column") -> str:
    """'Order Date (UTC)' -> order_date_utc. Always a name SQL takes without quotes, and never one of `taken`."""
    name = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:50] or fallback
    if name[0].isdigit():
        name = f"{fallback[0]}_{name}"
    if name in _RESERVED:
        name += "_"
    base, n = name, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def may_be_table(name: str) -> bool:
    return bool(is_ident(name)) and name not in _RESERVED


def column_names(header: list[str]) -> list[str]:
    out: list[str] = []
    for h in header:
        out.append(to_ident(h, set(out)))
    return out


def columns_key(header: list[str]) -> str | None:
    """The same for two headers with the same names, whatever their order, case and spaces. None: these are no real names
    (blank, repeated, without a Latin letter or digit, or the first row of a file without a header), so column_names() can't
    tell the columns apart by what they hold."""
    names, short = [], [to_ident(h) if re.search("[a-z0-9]", h.lower()) else "" for h in header]
    if not all(short) or len(set(short)) < len(short):
        return None
    for i, h in enumerate(header, 1):
        given = h == f"column_{i}" or (h.endswith(f"_{i}") and h.removesuffix(f"_{i}") in header[:i - 1])  # by unique_header()
        name = " ".join(re.sub(r"[^\w₹$€£¥%]+|_", " ", h.casefold()).split())
        if given or not re.search(r"[^\W\d]", name) or any(fits(h, t) for t in ("decimal", "timestamp")):
            return None
        names.append(name)
    return "\n".join(sorted(names)) if len(set(names)) == len(names) else None


def _hash(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _reading(fn):
    """A broken file reads as a message for the person, not as a fault of the app."""
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except (FileNotFoundError, PermissionError) as e:
            raise FileError(f"{os.path.basename(e.filename or 'The file')} can't be opened: {e.strerror}.",
                            "Check that it still exists and that DataMyna may read that folder.") from e
        except (csv.Error, UnicodeError, zipfile.BadZipFile, KeyError) as e:
            raise FileError(f"The file can't be read: {e}") from e
    return wrap


def _sheets(path: str) -> list[str | None]:
    if not path.lower().endswith(".xlsx"):
        return [None]
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        return [ws.title for ws in wb.worksheets if ws.sheet_state == "visible"] or wb.sheetnames
    finally:
        wb.close()


@_reading
def preview(path: str, delimiter: str | None = None, encoding: str | None = None, taken: set[str] = frozenset()) -> list[dict]:
    """The tables in one file: one, or one per Excel sheet that has rows."""
    file_name, out, before, taken = os.path.basename(path), [], set(taken), set(taken)
    sheets, content = _sheets(path), _hash(path)
    for sheet in sheets:
        try:
            r = open_table(path, file_name, sheet, delimiter, encoding)
        except FileError:
            if len(sheets) == 1:
                raise
            continue  # an empty sheet beside the others
        table = to_ident(sheet or "table", taken, "table")
        taken.add(table)
        width, guess, rows = len(r.header), TypeGuess(len(r.header)), []
        for row in islice(r.rows(), GUESS_ROWS):
            row = (row + [""] * width)[:width]
            guess.add(row)
            if len(rows) < PREVIEW_ROWS:
                rows.append([v or None for v in row])
        out.append({"path": path, "file": file_name, "sheet": sheet, "table": table,
                    "delimiter": getattr(r, "delimiter", None), "encoding": encoding, "rows": rows,
                    "hash": content, "key": columns_key(r.header),
                    "columns": [{"source": h, "name": n, "type": t, "empty": not seen}
                                for h, n, t, seen in zip(r.header, column_names(r.header), guess.types(), guess.seen)]})
    if not out:
        raise FileError(f"{file_name} has no rows")
    if len(out) == 1:  # "Sheet1" says less than the file's own name
        out[0]["table"] = to_ident(os.path.splitext(file_name)[0], before, "table")
    return out


class _Decimals:
    """Keeps money exact: DECIMAL when every value fits 18 digits with up to 4 decimals, else DOUBLE."""

    def __init__(self):
        self.whole = self.scale = 0
        self.exact = True

    def add(self, v: str) -> None:
        d = convert(v, "decimal")
        exp = d.as_tuple().exponent
        self.scale = max(self.scale, -exp)
        self.whole = max(self.whole, d.adjusted() + 1)
        self.exact = self.exact and exp <= 0 and self.scale <= 4 and self.whole + self.scale <= 18

    def type(self) -> str:
        return f"DECIMAL(18,{self.scale})" if self.exact else "DOUBLE"


def _fit(row: list, reader, file_name: str) -> list:
    """The row at the header's width. Values past it must be blank."""
    width = len(reader.header)
    if any(row[width:]):
        raise FileError(f"{file_name}: a row has more values than the header")
    return (row + [""] * width)[:width]


def _sql_types(reader, file_name: str) -> tuple[list[str], list[str]]:
    guess = TypeGuess(len(reader.header))
    for row in reader.rows():
        guess.add(_fit(row, reader, file_name))
    types = guess.types()
    decimals = {i: _Decimals() for i, t in enumerate(types) if t == "decimal"}
    if decimals:
        for row in reader.rows():
            for i, d in decimals.items():
                if i < len(row) and row[i]:
                    d.add(row[i])
    return types, [decimals[i].type() if t == "decimal" else _BASE_TYPE[t] for i, t in enumerate(types)]


def _copy(conn, table: str, names: list[str], types: list[str], reader, file_name: str, stage: str) -> None:
    """Every row of the file into the table, each value converted to its type here."""
    staged = os.path.join(stage, f"{table}.csv")
    with open(staged, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        for row in reader.rows():
            # "\0" can't be stored; a lone empty value would read as a blank line, so it is always quoted
            w.writerow([convert(v.replace("\0", "") if v else v, t) for v, t in zip(_fit(row, reader, file_name), types)])
    conn.execute(f"copy \"{table}\" ({', '.join(map(_quoted, names))}) from '{staged.replace(chr(39), chr(39) * 2)}' "
                 "(format csv, header false, delimiter ',', quote '\"', escape '\"', nullstr '', auto_detect false, new_line '\\n', "
                 "max_line_size 33554432, parallel false)")
    os.unlink(staged)


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _load_one(conn, item: dict, stage: str) -> None:
    """mode: "add" its rows to the table, "new" (never one that is there), or else create or replace the table.
    Writes hash and key into the item, to know the same file and the same columns again."""
    file_name, table = os.path.basename(item["path"]), item["table"]
    if not may_be_table(table):
        raise FileError(f'"{table}" can\'t be a table name.', "Use small letters, digits and _, starting with a letter.")
    there = conn.execute("select comment from duckdb_tables() where table_name = ? union all select comment from duckdb_views() "
                         "where not internal and view_name = ?", [table, table]).fetchone()
    if there and item.get("mode") == "new":
        raise FileError(f"There is already a table called {table}.", "Give the new table another name.")
    reader = open_table(item["path"], file_name, item.get("sheet"), item.get("delimiter"), item.get("encoding"))
    item.update(hash=_hash(item["path"]), key=columns_key(reader.header))
    source = file_name + (f", sheet {item['sheet']}" if item.get("sheet") else "")
    if item.get("add"):
        _add(conn, table, reader, file_name, stage)
        comment = f"{there[0] or 'Loaded from'}; {source}" if there and len(there[0] or "") < 300 else there[0]
    else:
        names = column_names(reader.header)
        types, sql_types = _sql_types(reader, file_name)
        conn.execute(f'create or replace table "{table}" ({", ".join(f"{_quoted(n)} {t}" for n, t in zip(names, sql_types))})')
        _copy(conn, table, names, types, reader, file_name, stage)
        comment = f"Loaded from {source}"
    conn.execute(f"comment on table \"{table}\" is '{comment.replace(chr(39), chr(39) * 2)}'")


_FAMILY = {"BOOLEAN": "boolean", "DATE": "date", "TIMESTAMP": "timestamp", "DOUBLE": "decimal", **dict.fromkeys(
    ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT"), "integer")}
_SAID = {"boolean": "yes or no", "integer": "a whole number", "decimal": "a number", "date": "a date", "timestamp": "a date and time"}


def _add(conn, table: str, reader, file_name: str, stage: str) -> None:
    """Adds the rows of a file with the same columns, in any order. A column grows when that changes no value: whole numbers
    to decimals, dates to dates with a time. Anything else that does not fit is said, and nothing is added."""
    have = {n.lower(): (n, t) for n, t in conn.execute("select column_name, data_type from duckdb_columns() where table_name = ?", [table]).fetchall()}
    names = column_names(reader.header)
    if not have or set(names) != set(have) or not columns_key(reader.header):
        raise FileError(f"{file_name} does not have the same columns as {table}.", "Load it as a table of its own.", "OTHER_COLUMNS")
    guess = TypeGuess(len(names))
    for row in reader.rows():
        guess.add(_fit(row, reader, file_name))
    types, grow, numbers = [], {}, {}
    for i, name in enumerate(names):
        own, native = have[name]
        family, possible = _FAMILY.get(native, "decimal" if native.startswith("DECIMAL") else "text"), guess.left[i]
        if not guess.seen[i] or family == "text" or family in possible:
            types.append(family)
        elif family == "integer" and "decimal" in possible:
            types.append("decimal")
        elif family == "date" and "timestamp" in possible:
            types.append("timestamp")
            grow[own] = "TIMESTAMP"
        else:
            bad = next((r, v) for r, row in enumerate(reader.rows(), 1) if (v := _fit(row, reader, file_name)[i]) and not fits(v, family))
            raise FileError(f'"{bad[1][:60]}" in {name}, row {bad[0]} of {file_name}, is not {_SAID[family]}, and {own} in {table} is.',
                            "Nothing was loaded. Load this file as a table of its own, or correct it.", "OTHER_TYPES")
        if types[-1] == "decimal" and guess.seen[i]:
            numbers[i] = _Decimals()
        elif family == "text" and guess.seen[i] and native == "VARCHAR" and guess.types()[i] != "text" \
                and not conn.execute(f"select count({_quoted(own)}) from {_quoted(table)}").fetchone()[0]:
            types[-1] = guess.types()[i]  # until now the column had no value, so it was text for want of anything better
            if types[-1] == "decimal":
                numbers[i] = _Decimals()
            else:
                grow[own] = _BASE_TYPE[types[-1]]
    if numbers:
        for row in reader.rows():
            for i, d in numbers.items():
                if i < len(row) and row[i]:
                    d.add(row[i])
    for i, d in numbers.items():
        own, native = have[names[i]]
        size = re.fullmatch(r"DECIMAL\((\d+),(\d+)\)", native)
        whole, scale = (int(size[1]) - int(size[2]), int(size[2])) if size else (19 if native != "VARCHAR" else 0, 0)
        if native == "DOUBLE" or (size and d.exact and d.whole <= whole and d.scale <= scale):
            continue
        whole, scale = max(whole, d.whole), max(scale, d.scale)
        grow[own] = d.type() if native == "VARCHAR" else f"DECIMAL({max(18, whole + scale)},{scale})" if d.exact and whole + scale <= 38 else "DOUBLE"
    for own, to in grow.items():
        native = have[own.lower()][1]
        c, t = _quoted(own), _quoted(table)
        if conn.execute(f"select count(*) from {t} where {c} is not null and try_cast(try_cast({c} as {to}) as {native}) is distinct from {c}").fetchone()[0]:
            raise FileError(f"The numbers in {own} of {file_name} need a kind of number that can't hold those in {table} exactly.",
                            "Nothing was loaded. Load this file as a table of its own.", "OTHER_TYPES")
        conn.execute(f"alter table {t} alter {c} type {to}")
    _copy(conn, table, [have[n][0] for n in names], types, reader, file_name, stage)


@_reading
def load(ds_id: str, items: list[dict], remove: list[str] = (), keep: dict | None = None) -> None:
    """Creates or replaces each item's table, and drops the tables in `remove`. All of it, or nothing.
    keep: first copy the database, so that undo() can bring it back, and return this with it."""
    config.FILES_DIR.mkdir(parents=True, exist_ok=True)
    path = str(db_path(ds_id))
    before, known = _beside(ds_id)
    copy = before.with_suffix(".new")
    with gate(path).use("alone"), tempfile.TemporaryDirectory(prefix="datamyna-", ignore_cleanup_errors=True) as stage:
        conn = duckdb.connect(path)
        try:
            if keep is not None:
                conn.execute("checkpoint")  # so that the file has everything
                conn.close()
                shutil.copyfile(path, copy)
                conn = duckdb.connect(path)
            conn.execute("begin")
            for item in items:
                _load_one(conn, item, stage)
            for t in remove:
                if is_ident(t):
                    conn.execute(f'drop table if exists "{t}"')
            conn.execute("commit")
            if keep is not None:
                known.write_text(json.dumps(keep), "utf-8")
                os.replace(copy, before)
        except duckdb.Error as e:
            raise FileError(f"The rows could not be stored: {str(e).splitlines()[0]}") from e
        finally:
            conn.close()
            copy.unlink(missing_ok=True)
