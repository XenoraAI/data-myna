"""SQL Editor: runs what a person wrote, and lets the AI write, change, explain or fix a query. The AI only
returns text for the editor; it never runs anything.

Reads go through the read-only guard and connection, like everywhere else. Whatever the guard refuses is a change,
except SHOW, DESCRIBE and EXPLAIN of a read, which use the read-only connection too.
A change runs only if nobody made the database Read-only AND the person confirmed these exact statements: the first
request gets a summary and a one-time token, the second brings the token back. This file is the only user of
adapters/changes.py."""
import json
import re
import secrets
import time
from contextlib import nullcontext
from dataclasses import dataclass, field

import sqlglot

from adapters import structure as catalog_of
from adapters.changes import Changes, ResultUnknown
from adapters.row_edits import Table
from common import cancel, config
from domain.errors import ConnectorError
from domain.models import WRITABLE, DataSource, read_only
from domain.models import Table as Table_
from files import export
from llm.client import LlmClient, LLMOutputError
from llm.consent import own_model
from llm.prompts import EDIT_SQL, EXPLAIN_SQL, FIX_SQL
from llm.sql_generator import SqlGenerator
from security import sql_guard, statements
from security.personal import without_values
from security.statements import Change
from service import schema_cache
from service.datasource_service import DatasourceService
from service.schema_cache import live_schema
from service.sql_query_service import SqlQueryService, schemas_read, with_fields

MAX_STATEMENTS = 1000
CONFIRM_SECONDS = 300
_READ_ONLY = "Read-only is on for the database {}. Turn it off above the list of tables{}."
_NO_CHANGES = {"mongodb": "This version can only read MongoDB. Change its data with another tool, such as mongosh."}


@dataclass
class Item:
    """One statement of a run. A read has no change."""
    sql: str
    start: int = 0
    end: int = 0
    change: Change | None = None
    params: tuple | None = None
    shown: str = ""
    shows: bool = False  # SHOW, DESCRIBE, EXPLAIN: a read that is no SELECT
    one_row: bool = False  # a row edit: it must hit exactly one row


@dataclass
class _Pending:
    what: tuple
    word: str
    until: float


@dataclass
class _Run:
    results: list[dict] = field(default_factory=list)
    structure: bool = False


class EditorService:
    def __init__(self, queries: SqlQueryService, llm: LlmClient, sources: DatasourceService):
        self.sources = sources
        self.queries, self.llm, self.generator = queries, llm, SqlGenerator(llm)
        self._pending: dict[str, _Pending] = {}

    def _open(self, tenant_id: str, ds_id: str, database: str = "", schema: str = ""):
        """The source and its adapter. database, schema: another place on the same server. Only names that the server
        lists for this login are taken; host, login and encryption are always the saved ones."""
        ds = self.queries.get_database(tenant_id, ds_id)
        adapter = self.queries.get_connection(ds.connector, ds.connection)
        if database:
            known = self._pick(database, lambda fresh: self._databases(ds, adapter, fresh))
            if not known:
                raise ConnectorError("NO_DATABASE", f"The server lists no database {database} for this login.", "Refresh the list of databases.")
            adapter.database = "" if known["own"] else database
        if schema and schema != adapter.default_schema():
            if ds.connector != "postgres" or not self._pick(schema, lambda fresh: self._schemas(ds, adapter, fresh)):
                raise ConnectorError("NO_SCHEMA", f"The database lists no schema {schema} for this login.", "Refresh the list of schemas.")
            adapter.schema = schema
        ds.place = (adapter.database, adapter.schema)
        return ds, adapter

    @staticmethod
    def _pick(name: str, listed) -> dict | None:
        """The entry with exactly this name. It may be newer than the cached list."""
        return next((x for fresh in (False, True) for x in listed(fresh) if x["name"] == name), None)

    def _databases(self, ds: DataSource, adapter, fresh: bool = False) -> list[dict]:
        def load():
            own = self.queries.get_connection(ds.connector, ds.connection)  # the adapter may be somewhere else already
            with self.queries.watch(ds):
                return own.databases()
        return schema_cache.cached(f"{ds.tenant_id}:{ds.id}:databases", load, fresh)

    def _schemas(self, ds: DataSource, adapter, fresh: bool = False) -> list[dict]:
        return schema_cache.cached(f"{ds.tenant_id}:{ds.id}:schemas:{adapter.database}", adapter.schemas, fresh)

    def _watch(self, ds: DataSource, adapter):
        """Another database that does not answer says nothing about the source."""
        return nullcontext() if adapter.database else self.queries.watch(ds)

    def _sql(self, tenant_id: str, ds_id: str, database: str = "", schema: str = ""):
        ds, adapter = self._open(tenant_id, ds_id, database, schema)
        if not adapter.sqlglot_dialect:
            raise ConnectorError("UNSUPPORTED", "This works for SQL databases and files only.")
        return ds, adapter

    # ── the object tree ───────────────────────────────────────────────────

    def databases(self, tenant_id: str, ds_id: str, refresh: bool = False) -> list[dict]:
        """[{name, system, own}]: every database this login may open. Empty for files."""
        ds, adapter = self._open(tenant_id, ds_id)
        return self._databases(ds, adapter, refresh)

    def schema(self, tenant_id: str, ds_id: str, refresh: bool = False, database: str = "", system: str = "") -> dict:
        """Every table the login can read in one database, for the tree and autocomplete, and its schemas.
        system: only the tables of this system schema."""
        ds, adapter = self._open(tenant_id, ds_id, database)
        key = f"{tenant_id}:{ds_id}" + (f":tables:{adapter.database}" if adapter.database else "")
        with self._watch(ds, adapter):
            schemas = self._schemas(ds, adapter, refresh)
            if system:
                if not any(s["system"] and s["name"] == system for s in schemas):
                    raise ConnectorError("NO_SCHEMA", f"The database lists no system schema {system} for this login.")
                live = adapter.system_tables(system)
            else:
                live = live_schema(adapter, key, fresh=refresh)
                if not adapter.database:
                    with_fields(adapter, live, ds.semantic_yaml)
        return {"dialect": adapter.sqlglot_dialect or "mongodb", "defaultSchema": adapter.default_schema(), "schemas": schemas, "tables": live}

    def fields(self, tenant_id: str, ds_id: str, table: str, database: str = "") -> Table_:
        """One collection with its fields, for those that schema() only named."""
        ds, adapter = self._open(tenant_id, ds_id, database)
        with self._watch(ds, adapter):
            live = live_schema(adapter, f"{tenant_id}:{ds_id}" + (f":tables:{adapter.database}" if adapter.database else ""))
            found = next((t for t in with_fields(adapter, live, tables={table}) if t.id == table), None)
        if not found:
            raise ConnectorError("NO_FIELDS", f"The fields of {table} could not be read.", "This login may not read it, or it is gone. Refresh the list.")
        return found

    def objects(self, tenant_id: str, ds_id: str, kind: str, database: str = "") -> list[dict]:
        ds, adapter = self._sql(tenant_id, ds_id, database)
        with self._watch(ds, adapter):
            return catalog_of.indexes(adapter) if kind == "indexes" else catalog_of.routines(adapter)

    def structure(self, tenant_id: str, ds_id: str, schema: str, name: str, database: str = "") -> dict:
        ds, adapter = self._sql(tenant_id, ds_id, database)
        with self._watch(ds, adapter):
            return catalog_of.structure(adapter, schema, name)

    def definition(self, tenant_id: str, ds_id: str, routine: str, database: str = "") -> dict:
        ds, adapter = self._sql(tenant_id, ds_id, database)
        with self._watch(ds, adapter):
            return {"create": catalog_of.definition(adapter, routine)}

    # ── where changes may run ─────────────────────────────────────────────

    def set_read_only(self, tenant_id: str, ds_id: str, database: str, on: bool) -> dict:
        """One database at a time. "" or its name: the source's own."""
        ds, adapter = self._open(tenant_id, ds_id, database)
        if ds.connector not in WRITABLE:
            raise ConnectorError("UNSUPPORTED", _NO_CHANGES[ds.connector])
        now = [d for d in read_only(ds.connector, ds.settings) if d.lower() != adapter.database.lower()] + ([adapter.database] if on else [])
        settings = {k: v for k, v in ds.settings.items() if k != "allowChanges"}
        return self.queries.repo.update(tenant_id, ds_id, {"settings": {**settings, "readOnly": sorted(now)}})

    def _own(self, ds: DataSource) -> str:
        """The name of its database. Loaded files are one database, called like the source."""
        return ds.name if ds.connector == "files" else self.queries.get_connection(ds.connector, ds.connection).target()[2]

    @staticmethod
    def _read_only_hint(ds: DataSource, name: str) -> str:
        return _READ_ONLY.format(name, "" if ds.connector == "files" else ", or in Data sources on the Connection tab")

    def _protected(self, ds: DataSource) -> set[str]:
        """The databases that are Read-only, in lower case: some servers take a name in any case."""
        return {(d or self._own(ds)).lower() for d in read_only(ds.connector, ds.settings)}

    def _off(self, ds: DataSource, adapter) -> str | None:
        """Why this place can only be read, or None."""
        if ds.connector not in WRITABLE:
            return _NO_CHANGES[ds.connector]
        name = adapter.database or self._own(ds)
        return self._read_only_hint(ds, name) if name.lower() in self._protected(ds) else None

    def _check_databases(self, ds: DataSource, adapter, sql: str) -> None:
        """A change may not name a database that is Read-only, wherever it is started."""
        known, protected = self._databases(ds, adapter, fresh=True), self._protected(ds)
        for name in statements.databases_named(sql, adapter.sqlglot_dialect, [d["name"] for d in known]):
            if name.lower() in protected:
                raise ConnectorError("DATABASE_READ_ONLY", f"This change names the database {name}, which is Read-only.", self._read_only_hint(ds, name))

    # ── run ───────────────────────────────────────────────────────────────

    def run(self, tenant_id: str, ds_id: str, sql: str, max_rows: int, at: int | None = None,
            confirm: str | None = None, typed: str = "", database: str = "", schema: str = "") -> dict:
        """{results: one per statement, confirm, structureChanged}. at: only the statement at this place.
        With `confirm` set in the answer nothing ran: the person has to agree first."""
        ds, adapter = self._open(tenant_id, ds_id, database, schema)
        if not adapter.sqlglot_dialect:  # MongoDB: one pipeline
            items = [Item(sql, 0, len(sql))]
        else:
            items = self._items(adapter, sql, at)
            refused = self._refused(ds, adapter, items)
            if refused:
                return {"results": refused, "confirm": None, "structureChanged": False}
        return self._confirmed(tenant_id, ds, adapter, items, max_rows, ("run", sql, at), confirm, typed)

    @staticmethod
    def _items(adapter, sql: str, at: int | None) -> list[Item]:
        found = statements.split(sql, adapter.sqlglot_dialect)
        if at is not None and found:
            found = [next((s for s in reversed(found) if s.start <= at), found[0])]
        if not found:
            raise ConnectorError("EMPTY", "There is no statement to run.")
        if len(found) > MAX_STATEMENTS:
            raise ConnectorError("TOO_MANY", f"One run can have up to {MAX_STATEMENTS} statements. This has {len(found)}.")
        return [Item(s.text, s.start, s.end, shown=s.text) for s in found]

    @staticmethod
    def _why_no_read(adapter, sql: str) -> sql_guard.UnsafeSQL | None:
        """The read-only guard's reason to refuse this statement, or None."""
        try:
            sql_guard.validate(sql, None, adapter.default_schema(), 1, adapter.sqlglot_dialect)
        except sql_guard.UnsafeSQL as e:
            return e
        except ValueError:  # SQL Server: fine so far; the tables are checked when it runs
            pass
        return None

    @staticmethod
    def _sent(adapter, sql: str, max_rows: int) -> str:
        """A read as the guard sends it."""
        try:
            return sql_guard.validate(sql, None, adapter.default_schema(), max_rows, adapter.sqlglot_dialect)
        except ValueError:
            return sql

    def _refused(self, ds: DataSource, adapter, items: list[Item]) -> list[dict] | None:
        """Finds the changes. If a statement may not run, nothing does: results that say which and why."""
        off = self._off(ds, adapter)
        for i, item in enumerate(items):
            why = self._why_no_read(adapter, item.sql)
            if not why:
                continue
            explained = statements.only_shows(item.sql, adapter.sqlglot_dialect)
            if explained is not None and not (explained and self._why_no_read(adapter, explained)):
                item.shows = True
                continue
            unread = str(why).startswith("SQL does not parse")
            if not off and not (unread and statements.misspelled_read(item.sql, adapter.sqlglot_dialect)):
                try:
                    item.change = statements.inspect(item.sql, adapter.sqlglot_dialect)
                    self._check_databases(ds, adapter, item.sql)
                    continue
                except (sql_guard.UnsafeSQL, ConnectorError) as e:
                    error: Exception = e
            else:
                error = ConnectorError("UNSAFE_SQL", str(why), None if unread else off)
            self._log(ds, item, "failed")
            place = _place(why.__context__, str(error), item.sql, item.sql, adapter)
            return [_result(x, "error" if x is item else "skipped", **({"error": error, "position": place and place + item.start} if x is item else {}))
                    for x in (items if len(items) > 1 else [item])]
        return None

    def _confirmed(self, tenant_id: str, ds: DataSource, adapter, items: list[Item], max_rows: int, what: tuple,
                   token: str | None, typed: str) -> dict:
        changes = [i for i in items if i.change]
        if changes:
            what = (ds.id, ds.connection, ds.place, *what)
            if not token:
                return {"results": [], "confirm": self._ask(ds, adapter, items, what), "structureChanged": False}
            pending = self._pending.pop(token, None)  # good for one try
            if not pending or pending.until < time.monotonic() or pending.what != what or pending.word != typed.strip():
                raise ConnectorError("CONFIRM_AGAIN", "This confirmation is no longer valid. Nothing was run.", "Run it again.")
        if changes and ds.connector == "files":
            done = self.sources.change_files(tenant_id, ds.id, adapter, [(i.sql, i.change) for i in changes],
                                             lambda: self._execute(ds, adapter, items, max_rows))
            done.structure |= any(r["kind"] and r["status"] == "ok" for r in done.results)  # the tree shows row counts too
        else:
            done = self._execute(ds, adapter, items, max_rows)
        if done.structure:
            schema_cache.forget(f"{tenant_id}:{ds.id}")
        return {"results": done.results, "confirm": None, "structureChanged": done.structure}

    def _ask(self, ds: DataSource, adapter, items: list[Item], what: tuple) -> dict:
        """What the person must agree to, with the token that proves they did."""
        now = time.monotonic()
        self._pending = {k: p for k, p in self._pending.items() if p.until > now}
        changes = [i.change for i in items if i.change]
        strong = [c for c in changes if c.strong]
        names = {t for c in strong for t in c.tables}
        word = "" if not strong else names.pop() if len(names) == 1 and all(c.tables for c in strong) else ds.name
        token = secrets.token_urlsafe(24)
        self._pending[token] = _Pending(what, word, now + CONFIRM_SECONDS)
        notes, together = [], True
        if adapter.saves_structure_at_once and any(c.structure for c in changes):
            together = False
            notes.append(f"{adapter.dialect_name.split()[0]} saves table changes (CREATE, ALTER, DROP, TRUNCATE) at once, with everything before "
                         "them in this run. They cannot be undone if a later statement fails.")
        if any(c.kind in ("CALL", "EXEC", "EXECUTE", "DO") for c in changes):
            together = False
            notes.append("Code in the database can save its own changes, also when this run is stopped.")
        last = max(i for i, x in enumerate(items) if x.change)
        if any(not x.change for x in items[next(i for i, x in enumerate(items) if x.change):last]):
            notes.append("Queries between the changes show the data as it was before this run.")
        own = next((d["name"] for d in self._databases(ds, adapter) if d["own"]), "")
        copy = ""
        if ds.connector == "files" and not (ds.row["config"] or {}).get("told"):
            files = {s["file"].lower().rpartition(".")[2] for s in ds.row["config"].get("sources") or []}
            copy = "Changes are saved in DataMyna. " + ("Your Excel file stays as it is." if files == {"xlsx"} else "Your files stay as they are.")
        return {"token": token, "copy": copy, "shared": ds.connector != "files", "source": ds.name, "database": adapter.database or own, "typeToConfirm": word, "notes": notes, "together": together, "reads": len(items) - len(changes),
                "statements": [{"sql": i.shown, "kind": i.change.kind, "tables": i.change.tables, "strong": i.change.strong, "why": i.change.why}
                               for i in items if i.change]}

    def _execute(self, ds: DataSource, adapter, items: list[Item], max_rows: int) -> _Run:
        """In order, up to the first error. The changes are one transaction: saved after the last one, or undone.
        Reads use their own read-only connection, also between changes."""
        out, tx, unsaved = _Run(), None, []
        left = sum(1 for i in items if i.change)
        try:
            for i, item in enumerate(items):
                try:
                    with self._watch(ds, adapter):
                        cancel.check()
                        if not item.change:
                            # One row more than asked for: the guard puts a LIMIT on the query, which would hide that there are more.
                            res = adapter.run_readonly(item.sql, max_rows + 1) if item.shows else self.queries.check_sql(adapter, item.sql, None, True, max_rows + 1)
                            rows = res["rows"][:max_rows]
                            res = {**res, "rows": rows, "rowCount": len(rows), "truncated": len(res["rows"]) > max_rows}
                            out.results.append(_result(item, "ok", **res))
                            self._log(ds, item, "ok", res["rowCount"], res["elapsedMs"])
                            continue
                        tx = tx or Changes(adapter)
                        res = tx.run(item.sql, item.params, item.change.structure, max_rows)
                        out.structure |= item.change.structure
                        out.results.append(_result(item, "ok", **res))
                        unsaved.append((item, out.results[-1]))
                        if item.one_row and res["affected"] != 1:
                            raise ConnectorError("ROW_CHANGED", "This row was changed or deleted by someone else meanwhile. Nothing was saved.",
                                                 "Load the rows again.")
                        if tx.saved:
                            self._settle(ds, unsaved, "ok")
                        left -= 1
                        if not left:
                            if not tx.saved:
                                tx.commit()
                            self._settle(ds, unsaved, "ok")
                            tx.close()
                            tx = None
                except Exception as e:
                    own = out.results.pop() if len(out.results) > i else None  # it ran, but could not be saved
                    if own:
                        unsaved = [u for u in unsaved if u[0] is not item]
                    unknown = isinstance(e, ResultUnknown)
                    if not adapter.sqlglot_dialect and getattr(e, "code", "") in ("UNSAFE", "BAD_JSON", "BAD_PIPELINE"):
                        e.hint = e.hint or _NO_CHANGES[ds.connector]
                    if tx and tx.saved:
                        self._settle(ds, unsaved, "ok")
                    self._settle(ds, unsaved, "unknown" if unknown else "undone")
                    out.structure |= unknown
                    place = None if item.one_row or not adapter.sqlglot_dialect else _place(
                        e, getattr(e, "text", None) or adapter.error_text(e), item.sql if item.change else self._sent(adapter, item.sql, max_rows + 1), item.sql, adapter)
                    out.results.append(_result(item, "unknown" if unknown else "error", error=e, position=None if place is None else place + item.start))
                    self._log(ds, item, "unknown" if unknown else "failed")
                    out.results += [_result(x, "skipped") for x in items[i + 1:]]
                    return out
            if not adapter.database:
                self.queries.answered(ds)
            return out
        finally:
            if tx:
                tx.close()

    def _settle(self, ds: DataSource, unsaved: list, status: str) -> None:
        for item, result in unsaved:
            result["status"] = status
            self._log(ds, item, "changed" if status == "ok" else status, result["affected"], result["elapsedMs"])
        unsaved.clear()

    def _log(self, ds: DataSource, item: Item, status: str, rows: int | None = None, ms: int | None = None) -> None:
        """status: ok, failed; for changes: changed, undone, unknown. No column of its own, so that an older
        version of the app can still open the data."""
        self.queries.repo.log_query(ds.tenant_id, ds.id, None, None, item.shown or item.sql, status, rows, ms, ds.place)

    # ── edit rows ─────────────────────────────────────────────────────────

    def _table(self, tenant_id: str, ds_id: str, schema: str, database: str):
        """MySQL: the schema of a table is its database, so that is the place whose rules count."""
        ds, adapter = self._sql(tenant_id, ds_id, database)
        return self._sql(tenant_id, ds_id, schema) if adapter.sqlglot_dialect == "mysql" else (ds, adapter)

    def table_rows(self, tenant_id: str, ds_id: str, schema: str, name: str, max_rows: int, database: str = "") -> dict:
        """The first rows of a table as exact text, ready for editing. `reason`: why they cannot be edited."""
        ds, adapter = self._table(tenant_id, ds_id, schema, database)
        with self._watch(ds, adapter):
            t = Table(adapter, schema, name)
            res = adapter.run_readonly(t.select(max_rows + 1), max_rows)
        reason, columns = t.why_not() or self._off(ds, adapter), [
            {"name": n, "type": c["type"], "nullable": c["nullable"], "editable": t.editable(c), "key": n in t.key,
             "auto": bool(c["auto"] or c["default"])} for n, c in t.columns.items()]
        if len(res["columns"]) > len(columns):  # loaded files: what names the row
            columns.append({"name": "_row", "type": "", "nullable": False, "editable": False, "key": True, "auto": True, "hidden": True})
        return {"columns": columns,
                "rows": res["rows"], "truncated": res["truncated"], "reason": reason}

    def edit_rows(self, tenant_id: str, ds_id: str, schema: str, name: str, edits: list[dict], confirm: str | None, typed: str = "",
                  database: str = "") -> dict:
        ds, adapter = self._table(tenant_id, ds_id, schema, database)
        if off := self._off(ds, adapter):
            raise ConnectorError("READ_ONLY", off)
        with self._watch(ds, adapter):
            t = Table(adapter, schema, name)
        if reason := t.why_not():
            raise ConnectorError("NO_KEY", reason)
        built = [t.edit(e) for e in edits]
        items = [Item(e.sql(), change=Change(e.kind, [name]), params=e.params(), shown=e.shown(adapter.saves_structure_at_once),
                      one_row=True) for e in built]
        return self._confirmed(tenant_id, ds, adapter, items, 1, ("edit", schema, name, json.dumps(edits, sort_keys=True)), confirm, typed)

    # ── plan, format, export ──────────────────────────────────────────────

    def plan(self, tenant_id: str, ds_id: str, sql: str, at: int | None = None, database: str = "", schema: str = "") -> dict:
        """The database's plan for one read. EXPLAIN without ANALYZE: the statement does not run."""
        ds, adapter = self._sql(tenant_id, ds_id, database, schema)
        [item] = self._items(adapter, sql, at if at is not None else 0)
        allowed = {t.id for t in live_schema(adapter)} if adapter.sqlglot_dialect == "tsql" else None
        safe = sql_guard.validate(item.sql, allowed, adapter.default_schema(), config.SQL_MAX_ROWS, adapter.sqlglot_dialect)
        with self._watch(ds, adapter):
            return {"sql": safe, **adapter.plan(safe)}

    def format(self, tenant_id: str, ds_id: str, sql: str) -> dict:
        """{sql, skipped}: each statement laid out, or left as it was when that could change it or lose a comment."""
        _, adapter = self._sql(tenant_id, ds_id)
        d = adapter.sqlglot_dialect
        out, at, skipped = [], 0, 0
        for s in statements.split(sql, d):
            out.append(sql[at:s.start])
            pretty = _pretty(s.text, d)
            skipped += pretty is None
            out.append(s.text if pretty is None else pretty)
            at = s.end
        return {"sql": "".join(out) + sql[at:], "skipped": skipped}

    def export(self, tenant_id: str, ds_id: str, path: str, sql: str | None, at: int | None, columns: list[str], rows: list[list],
               database: str = "", schema: str = ""):
        """Writes a file and yields {"rows": n} on the way. With sql: every row of that read, not only those loaded."""
        if sql is None:
            yield from export.write(path, iter([columns, rows]))
            return
        ds, adapter = self._sql(tenant_id, ds_id, database, schema)
        [item] = self._items(adapter, sql, at if at is not None else 0)
        allowed = {t.id for t in live_schema(adapter)} if adapter.sqlglot_dialect == "tsql" else None
        safe = sql_guard.validate(item.sql, allowed, adapter.default_schema(), export.MAX_ROWS, adapter.sqlglot_dialect)
        with self._watch(ds, adapter):
            yield from export.write(path, adapter.stream(safe))

    # ── AI help ───────────────────────────────────────────────────────────

    def assist(self, tenant_id: str, ds_id: str, action: str, sql: str, prompt: str, error: str, schemas: list[str] | None = None) -> dict:
        """{sql, text}: a query for the editor, or an explanation. An explanation sends only the query. For a fix, the
        schemas that the query names count as chosen."""
        ds, adapter = self._open(tenant_id, ds_id)
        model = own_model(ds.name, ds.settings)
        if action == "explain":
            return {"sql": None, "text": self.llm.complete(tenant_id, [{"role": "user", "content": EXPLAIN_SQL.format(
                dialect=adapter.dialect_name, sql=sql)}], max_tokens=1200, llm_config_id=model).strip()}
        if action == "fix":
            there = {t.partition(".")[0] for t in ds.tables}
            try:
                schemas = sorted({*(schemas or []), *(there & set(schemas_read(adapter, [sql])))})
            except Exception:  # it does not parse: the person says which
                pass
        ctx = self.queries.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds_id}", schemas)
        ask = (FIX_SQL.format(sql=sql, error=without_values(error, sql, ctx.personal.names())) if action == "fix"
               else EDIT_SQL.format(sql=sql, prompt=prompt) if sql.strip() else prompt)
        try:
            _, out = self.generator.ask(tenant_id, self.generator.start(ctx, adapter.dialect_name, ds.instructions, ask, []), model)
        except LLMOutputError as e:
            raise ConnectorError("LLM_OUTPUT", "The AI's reply could not be read.", "Try again, or choose another model.") from e
        text = out["sql"] if isinstance(out.get("sql"), str) else json.dumps(out["sql"], indent=2) if out.get("sql") else None
        if (hidden := ctx.personal.mentions(text)) and not ctx.personal.mentions(sql):  # the person may use it, and then the AI may keep it
            raise ConnectorError("PERSONAL_DATA", f"The AI wrote a query with {hidden}, a column that is kept from it.", "Ask in another way, or write the query yourself.")
        return {"sql": text, "text": out.get("clarification") or out.get("explanation") or ""}


def _result(item: Item, status: str, **more) -> dict:
    """status: ok, error, undone (rolled back), unknown, skipped."""
    more.pop("sql", None)
    if "rows" in more:  # JavaScript would round these
        more["rows"] = [[str(v) if type(v) is int and abs(v) > 2**53 else v for v in r] for r in more["rows"]]
    return {"sql": item.shown or item.sql, "start": item.start, "end": item.end, "status": status,
            "kind": item.change.kind if item.change else None, "affected": None, "elapsedMs": None, "error": None, "position": None, **more}


def _pretty(sql: str, dialect: str) -> str | None:
    try:
        [tree] = sqlglot.parse(sql, read=dialect)
        if tree is None or tree.find(sqlglot.exp.Command):
            return None
        out = tree.sql(dialect=dialect, pretty=True)
        # sqlglot prints comments in its own style, and may drop one or write a function for another database.
        same = sqlglot.parse_one(out, read=dialect) == tree and statements.comments_kept(sql, out, dialect)
        return out if same else None
    except (sqlglot.errors.SqlglotError, sql_guard.UnsafeSQL, ValueError):
        return None


def _place(e: BaseException | None, message: str, sent: str, sql: str, adapter) -> int | None:
    """Where the error is in what the person wrote. The guard lays a read out anew before it is sent, so a place
    in that text is looked up by its word."""
    if isinstance(e, sqlglot.errors.ParseError) and e.errors and e.errors[0].get("line"):
        line, col = e.errors[0]["line"], e.errors[0]["col"]
        start = sum(len(x) + 1 for x in sql.split("\n")[:line - 1])
        word = e.errors[0].get("highlight") or ""
        return min(len(sql), max(0, start + col - len(word)))
    try:
        toks = statements.tokens(sql, adapter.sqlglot_dialect)
        at = adapter.error_place(e) if isinstance(e, Exception) else None
        if at is not None:
            before = statements.tokens(sent, adapter.sqlglot_dialect)
            hit = next((t for t in before if t.start <= at <= t.end), None)
            if hit:
                nth = [t for t in before if t.text.lower() == hit.text.lower()].index(hit)
                mine = [t for t in toks if t.text.lower() == hit.text.lower()]
                if nth < len(mine):
                    return mine[nth].start
        for quoted in re.findall(r"""['"`\[]([^'"`\]]{1,100})['"`\]]""", message):  # Unknown column 'o.citty'
            mine = [t for t in toks if t.text.lower() == quoted.split(".")[-1].lower()]
            if len(mine) == 1:
                return mine[0].start
    except (sql_guard.UnsafeSQL, StopIteration):
        pass
    return None
