"""DatasourceService: connecting databases and files, and the life cycle of saved data sources.

Engine work goes through adapters, semantic work through semantic/, persistence through the repository."""
import json
import re
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from common import cancel
from common.logger import get_logger
from domain.errors import ConnectionFailed, ConnectorError, NotFound, WouldLose
from domain.models import WRITABLE, ConnectionConfig, Table, currency_of, read_only
from domain.ports import DatabaseAdapter
from files import store
from llm.client import LlmClient, LLMOutputError
from llm.consent import own_model
from repository import datasource_repo, place_repo, quality_repo
from security import crypto, statements
from security.personal import level
from semantic import catalog, editing, old_marks, terms
from semantic.enricher import SemanticEnricher
from service import schema_cache
from service.schema_cache import live_schema
from service.sql_query_service import NO_TABLES, WHERE, SqlQueryService, allowed_tables, checked, guarded, verified_of, with_fields

MOST_TERMS = 8  # suggested at a time
logger = get_logger(__name__)
NAME = re.compile(r"^[^\x00-\x1f]{1,80}$")
# What a loaded table remembers about its file, so "Refresh" can read it again.
READ_ONLY_KEYS = ("readOnly", "allowChanges")  # the second: an earlier version (domain/models.py, read_only)
FILE_KEYS = ("path", "file", "sheet", "delimiter", "encoding", "table", "add", "hash", "key")


def _text(v) -> str:
    """What the AI wrote for one field, on one line. JSON for MongoDB may come as JSON instead of as text."""
    return " ".join((v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) if v else "").split())[:2000]


class DatasourceService:
    def __init__(self, queries: SqlQueryService, llm: LlmClient | None = None, repo=datasource_repo):
        self.queries = queries
        self.repo = repo
        self.enricher = SemanticEnricher(llm or LlmClient())

    # ── before a source is saved ──────────────────────────────────────────

    def resolve(self, tenant_id: str, connector: str, raw: dict | None, ds_id: str | None = None) -> DatabaseAdapter:
        """Adapter for a connection typed in the form, or (with ds_id) for a saved source, whose stored secrets fill the blanks."""
        row = self.repo.get(tenant_id, ds_id) if ds_id else None
        if connector == "files":
            if not row or row["connector"] != "files":
                raise ConnectorError("FILES_MISSING", "Add the files first.")
            return self.queries.get_connection("files", store.connection(ds_id))
        cfg = ConnectionConfig.model_validate(raw or {})
        if row:
            cfg = with_saved_secrets(row, connector, cfg)
        if cfg.mode == "uri" and not cfg.uri.strip():  # the adapters would use what is left in Fields
            raise ConnectorError("MISSING_URI", "Enter the connection string.", "Or choose Fields, and enter the host and the user name.")
        return self.queries.get_connection(connector, cfg)

    def typed(self, tenant_id: str, connector: str, raw: dict | None, ds_id: str | None = None) -> DatabaseAdapter:
        """resolve() for a connection from the form, and not one that is saved as it was."""
        return self.resolve(tenant_id, connector, {**(raw or {}), "adminSignsIn": True}, ds_id)

    @staticmethod
    def test(adapter: DatabaseAdapter) -> dict:
        return asdict(adapter.test())

    @staticmethod
    def databases(adapter: DatabaseAdapter) -> list[dict]:
        """[{name, system}] for choosing one, before a source is saved or when its database changes."""
        try:
            return [{"name": d["name"], "system": d["system"]} for d in adapter.databases()]
        except ConnectorError as e:
            if e.code != "AUTH_FAILED":
                raise
            reason: Exception = e
        except Exception as e:
            reason = e
        logger.info("the login may not list databases: %s", type(reason).__name__)
        raise ConnectorError("CANNOT_LIST", "This login may not list the databases.", "Enter the database name.") from reason

    @staticmethod
    def read_schema(adapter: DatabaseAdapter, cache_key: str | None = None, refresh: bool = False) -> dict:
        _needs_name(adapter)
        live = live_schema(adapter, cache_key, refresh)
        return {"defaultSchema": adapter.default_schema(), "tables": [asdict(t) for t in live]}

    @staticmethod
    def _draft(adapter: DatabaseAdapter, live: list[Table], tables: list[str], with_: list[str] = ()) -> dict:
        ds = adapter.default_schema()
        with_fields(adapter, live, tables={*tables, *with_})

        def values_for(t: Table, col: str):
            if t.kind == "view" or (t.rowCount or 0) > 5_000_000:
                return None
            vals = adapter.distinct_values(t.schema, t.name, col)
            return None if vals and t.rowCount and len(vals) > t.rowCount * 0.5 else vals  # near-unique: not a code list

        return catalog.draft(live, tables, ds, adapter.cfg.database or ds, values_for if adapter.sqlglot_dialect else None, with_)

    def _semantic(self, tenant_id: str, adapter: DatabaseAdapter, live: list[Table], tables: list[str], enrich: bool,
                  name: str, settings: dict | None, old_yaml: str | None = None, unselected: dict | None = None) -> tuple[str, str | None]:
        """(semantic layer YAML for these tables, why the AI descriptions are missing or None). What `old_yaml`
        says about them is kept."""
        ds = adapter.default_schema()
        cat = self._draft(adapter, live, tables)
        if not cat["tables"]:
            raise ConnectorError("NO_TABLES", "Select at least one table.")
        if old_yaml:
            old = catalog.parse(old_yaml)
            cat = catalog.merge(cat, {**old, "tables": {**(unselected or {}), **old["tables"]}})
        error = None
        if enrich:
            try:
                cat = self.enricher.enrich(tenant_id, cat, live, ds, adapter.dialect_name, own_model(name, settings))
            except Exception as e:  # the source works without descriptions
                error = getattr(e, "message", None) or (str(e).splitlines() or [type(e).__name__])[0]
                logger.warning("AI descriptions failed: %s", error)
        return editing.edited(old_yaml, cat) if old_yaml else catalog.dump(cat), error

    # ── saved data sources ────────────────────────────────────────────────

    def list_all(self, tenant_id: str) -> list[dict]:
        q7 = self.repo.queries_7d(tenant_id)
        return [to_api(r, q7) for r in self.repo.list_(tenant_id)]

    def get(self, tenant_id: str, ds_id: str) -> dict:
        return to_api(self._row(tenant_id, ds_id), detail=True)

    def create(self, tenant_id: str, b) -> dict:
        """Tests the connection, documents the chosen tables and saves the source. Without tables it waits for a choice."""
        name = self._name(tenant_id, b.name)
        settings = {k: v for k, v in b.settings.items() if k not in READ_ONLY_KEYS}  # only later, and on its own
        if b.readOnly and b.connector in WRITABLE:
            settings["readOnly"] = [""]
        return self._save_new(tenant_id, self.repo.new_id(), name, self.typed(tenant_id, b.connector, b.connection),
                              b.tables, b.enrich, settings)

    def create_from_files(self, tenant_id: str, name: str, items: list[dict], enrich: bool, settings: dict) -> dict:
        name, ds_id, items = self._name(tenant_id, name), self.repo.new_id(), _marked(items)
        try:
            store.load(ds_id, items)
            adapter = self.queries.get_connection("files", store.connection(ds_id))
            return self._save_new(tenant_id, ds_id, name, adapter, None, enrich, settings, items)
        except Exception:
            store.drop(ds_id)
            raise

    def _save_new(self, tenant_id: str, ds_id: str, name: str, adapter: DatabaseAdapter, tables: list[str] | None,
                  enrich: bool, settings: dict, items: list[dict] = ()) -> dict:
        _needs_name(adapter)
        test = self._must_connect(adapter)
        live = live_schema(adapter)
        tables = [t.id for t in live] if tables is None else tables
        text, enrich_error = self._semantic(tenant_id, adapter, live, tables, enrich, name, settings) if tables else ("", None)
        self.repo.insert({
            "id": ds_id, "tenant_id": tenant_id, "name": name, "connector": adapter.connector,
            "config": self._stored_config(adapter, items), "secret": crypto.seal(adapter.cfg.secrets()),
            "tables": tables, "semantic_yaml": text, "settings": settings,
            "status": "Connected" if text else "Needs attention",
            "status_message": None if text else f"Not finished yet. Select {'tables' if adapter.sqlglot_dialect else 'collections'} to ask questions about",
            "stats": stats(catalog_or_none(text), live, adapter.default_schema()), "server_version": test.serverVersion})
        if adapter.connector != "files":
            place_repo.saw(ds_id, adapter.place(), seen(live))
        return {**to_api(self.repo.update(tenant_id, ds_id, {}, synced=True)), "enrichError": enrich_error}

    def update(self, tenant_id: str, ds_id: str, b) -> dict:
        """Changes only the fields that are set. A new connection must work before it is saved. If it leads to another
        database, nothing about the old one stays in use: see _moved()."""
        row = self._row(tenant_id, ds_id)
        patch: dict = {}
        if b.name is not None:
            patch["name"] = self._name(tenant_id, b.name, ds_id)
        if b.settings is not None:
            # Read-only has its own way in, one database at a time: EditorService.set_read_only().
            kept = {k: v for k, v in (row["settings"] or {}).items() if k in READ_ONLY_KEYS}
            patch["settings"] = {**{k: v for k, v in b.settings.items() if k not in READ_ONLY_KEYS}, **kept}
        connect = b.connection is not None and row["connector"] != "files"
        raw = {**(row["config"] or {}), **(b.connection or {})}  # fields left out keep their saved values
        adapter = None
        if connect or b.tables is not None or b.semanticYaml is not None:
            adapter = (self.typed if connect else self.resolve)(tenant_id, row["connector"], raw, ds_id)
        if connect:
            _needs_name(adapter)
            schema_cache.forget(f"{tenant_id}:{ds_id}")  # maybe another server
            patch.update(config=self._stored_config(adapter, []), secret=crypto.seal(adapter.cfg.secrets()), status="Connected",
                         status_message=None, server_version=self._must_connect(adapter).serverVersion)
            if row["connector"] in WRITABLE:
                settings = patch.get("settings", row["settings"]) or {}
                names = read_only(row["connector"], settings)
                if not crypto.is_locked(row["secret"]):  # otherwise it is not known which database it was: all stay read-only
                    saved = self.queries.get_connection(row["connector"], self.queries.get_database(tenant_id, ds_id).connection)
                    names = _still_read_only(names, saved.target()[2], adapter.target()[2])
                patch["settings"] = {**{k: v for k, v in settings.items() if k not in READ_ONLY_KEYS}, "readOnly": names}
        enrich_error = moved = None
        if adapter:
            live, text = live_schema(adapter, f"{tenant_id}:{ds_id}", fresh=connect), row["semantic_yaml"]
            if connect and (was := self._place_before(row, adapter)) != adapter.place():
                more, moved = self._moved(row, adapter, live, was, b.leave)
                patch.update(more)
                text = patch["semantic_yaml"]
            if b.semanticYaml is not None:
                text = b.semanticYaml
            if b.tables is not None:
                patch["tables"] = b.tables
                text, enrich_error = self._semantic(tenant_id, adapter, live, b.tables, b.enrich, patch.get("name", row["name"]),
                                                    b.settings or row["settings"], text, self._unselected(ds_id, adapter))
            if b.tables is not None or b.semanticYaml is not None:
                patch.update(self._checked(text, adapter, live))
                patch.update(self._state(text, adapter, live))
            elif connect and text and not moved:  # like a refresh, because what is seen now counts as known below
                text = catalog.grown(text, place_repo.get(ds_id, adapter.place())["seen"] or {}, live, adapter.default_schema())
                patch.update(semantic_yaml=text, **self._state(text, adapter, live))
            if b.tables is None and text:  # the list shows what questions use, also after the text was edited by hand
                kept = catalog.allowed_ids(catalog.parse(text), adapter.default_schema())
                patch["tables"] = [t.id for t in live if t.id in kept]
        saved = self.repo.update(tenant_id, ds_id, patch, synced=connect)
        if connect:
            place_repo.saw(ds_id, adapter.place(), seen(live))
        if moved:
            if row["semantic_yaml"]:
                place_repo.keep(ds_id, was, row["semantic_yaml"])
            quality_repo.forget_tests(ds_id)  # they compared rows of the other database
        elif "semantic_yaml" in patch:
            self._keep_unselected(ds_id, adapter, row["semantic_yaml"], patch["semantic_yaml"])
        return {**to_api(saved, detail=True), "enrichError": enrich_error, "moved": moved}

    # ── tables and what they mean, in a form ──────────────────────────────

    def context(self, tenant_id: str, ds_id: str) -> dict:
        """{text, context: the same for the form, kept: what was written about tables that are not selected}."""
        row = self._row(tenant_id, ds_id)
        try:
            kept = self._unselected(ds_id, self.resolve(tenant_id, row["connector"], row["config"], ds_id))
        except ConnectorError:  # its password does not open: the text can still be read
            kept = {}
        return {"text": row["semantic_yaml"], "context": editing.plain(catalog_or_none(row["semantic_yaml"])), "kept": editing.plain(kept)}

    def schema_facts(self, tenant_id: str, ds_id: str) -> dict:
        """What is described and linked, for the person who chooses schemas. Reads neither the database nor the AI."""
        ds = self.queries.get_database(tenant_id, ds_id)
        return catalog.facts(catalog_or_none(ds.semantic_yaml), self.queries.get_connection(ds.connector, ds.connection).default_schema())

    def context_form(self, tenant_id: str, ds_id: str, text: str) -> dict:
        """Text that somebody typed, for the form. What is wrong in it has to be put right in the text."""
        row = self._row(tenant_id, ds_id)
        adapter = self.resolve(tenant_id, row["connector"], row["config"], ds_id)
        self._checked(text, adapter, live_schema(adapter, f"{tenant_id}:{ds_id}"))
        return {"text": text, "context": editing.plain(catalog.parse(text))}

    def context_text(self, tenant_id: str, ds_id: str, base: str, context: dict, lose: bool = False) -> dict:
        row = self._row(tenant_id, ds_id)
        adapter = self.resolve(tenant_id, row["connector"], row["config"], ds_id)
        return {"text": self._from_form(ds_id, adapter, live_schema(adapter, f"{tenant_id}:{ds_id}"), base, context, lose)}

    def save_context(self, tenant_id: str, ds_id: str, saved: str, base: str, context: dict | None = None, lose: bool = False) -> dict:
        """saved: the text that the person started from. base: the text to save, or, with `context`, the one that the
        form was filled from. lose: they agreed that comments in it are lost."""
        row = self._row(tenant_id, ds_id)
        adapter = self.resolve(tenant_id, row["connector"], row["config"], ds_id)
        live, text = live_schema(adapter, f"{tenant_id}:{ds_id}"), base
        if row["semantic_yaml"] != saved:
            raise ConnectorError("CONFLICT", "This was changed somewhere else meanwhile, so your changes are not saved yet.")
        if context is not None:
            text = self._from_form(ds_id, adapter, live, base, context, lose)
        patch = {**self._checked(text, adapter, live), **self._state(text, adapter, live)}
        if len(catalog.parse(text)["tables"]) > 500:
            raise ConnectorError("TOO_MANY_TABLES", "Select at most 500 tables.")
        used = catalog.allowed_ids(catalog.parse(text), adapter.default_schema())
        if not self.repo.replace_yaml(tenant_id, ds_id, saved, text, patch["stats"]):
            raise ConnectorError("CONFLICT", "This was changed somewhere else meanwhile, so your changes are not saved yet.")
        out = self.repo.update(tenant_id, ds_id, {"status": patch["status"], "status_message": patch["status_message"], "tables": [t.id for t in live if t.id in used]})
        self._keep_unselected(ds_id, adapter, saved, text)
        return to_api(out, detail=True)

    def _from_form(self, ds_id: str, adapter: DatabaseAdapter, live: list[Table], base: str, context: dict, lose: bool) -> str:
        if not context.get("tables"):
            raise ConnectorError("NO_TABLES", "Select at least one table.")
        ds, old = adapter.default_schema(), catalog_or_none(base)
        cat, ids = editing.adopt(old, context), {catalog.table_key(t, ds): t.id for t in live}
        kept = self._unselected(ds_id, adapter)
        if new := [k for k in cat["tables"] if k not in old["tables"] and k in ids]:
            draft = self._draft(adapter, live, [ids[k] for k in new], [ids[k] for k in cat["tables"] if k in ids])
            if lost := [k for k in new if k not in draft["tables"]]:  # only its name was known until now
                raise ConnectorError("NO_FIELDS", f"The fields of {', '.join(lost[:5])} could not be read.", "This login may not read it, or it is gone. Unselect it, or refresh the list.")
            cat = {**draft, **cat, "tables": dict(cat["tables"])}
            for k in new:
                spec, fresh = editing.adopt(kept.get(k) or {}, cat["tables"][k] or {}), draft["tables"][k]
                cols = spec.get("columns") or {}
                # A column that was left out before, to keep it from the AI, stays out.
                names = [c for c in fresh["columns"] if c in cols or k not in kept]
                cat["tables"][k] = {**fresh, **spec, "columns": {c: {**fresh["columns"][c], **(cols.get(c) or {})} for c in names}}
            catalog.join_new(cat, live, ds, new)
        text = editing.edited(base, cat) if old["tables"] else catalog.dump(cat)
        if not lose and base and (gone := [c for c in editing.comments(base) if c not in text]):
            raise ConnectorError("LOSES_COMMENTS", f"Comments that you wrote in the text are lost with this change: {' '.join(gone[:3])}")
        return text

    @staticmethod
    def _unselected(ds_id: str, adapter: DatabaseAdapter) -> dict:
        return catalog_or_none(place_repo.unselected(ds_id, adapter.place()))["tables"]

    def _keep_unselected(self, ds_id: str, adapter: DatabaseAdapter, old: str, new: str) -> None:
        """What was written about a table outlives unselecting it. It is not part of the business context then, so
        neither the AI nor a check sees it."""
        was, now, kept = catalog_or_none(old)["tables"], catalog_or_none(new)["tables"], self._unselected(ds_id, adapter)
        after = {k: s for k, s in {**kept, **was}.items() if k not in now}
        if after != kept:
            place_repo.keep_unselected(ds_id, adapter.place(), catalog.dump({"tables": after}) if after else "")

    # ── another database ──────────────────────────────────────────────────

    def _place_before(self, row: dict, now: DatabaseAdapter) -> str:
        if crypto.is_locked(row["secret"]) and (row["config"] or {}).get("mode") == "uri":  # it is only known how it was shown
            same = row["config"].get("uriDisplay") == self._stored_config(now, []).get("uriDisplay")
            return now.place() if same else f"{row['config'].get('uriDisplay')}"
        return self._before(row).place()

    def _before(self, row: dict) -> DatabaseAdapter:
        """As it is saved, also when its password does not open."""
        cfg = ConnectionConfig.model_validate(row["config"])
        if not crypto.is_locked(row["secret"]):
            cfg = cfg.with_secrets(crypto.open_(row["secret"]))
        return self.queries.get_connection(row["connector"], cfg)

    def _moved(self, row: dict, adapter: DatabaseAdapter, live: list[Table], was: str, leave: bool) -> tuple[dict, dict]:
        """(patch, what to tell the person) when a source leads to another database now. What was written about tables
        that both have goes on; the rest is kept for the old database and comes back with it. So does here what was
        written for this database before."""
        ds, name = adapter.default_schema(), adapter.target()[2] if adapter.sqlglot_dialect else adapter.default_schema() or "all databases"
        if not live and not adapter.sqlglot_dialect:  # MongoDB opens any name, also one with a typing error
            raise ConnectorError("DB_NOT_FOUND", f"There is no database {name}, or this login sees no collections in it.", "Check the database name.")
        there = place_repo.get(row["id"], adapter.place())
        old, kept = catalog_or_none(row["semantic_yaml"]), catalog_or_none(there["semantic_yaml"])
        if not adapter.sqlglot_dialect and not (crypto.is_locked(row["secret"]) and row["config"].get("mode") == "uri"):
            old = catalog.rehomed(old, self._before(row).default_schema(), ds)
        cat = self._carried(old, adapter, live)
        left = catalog.left_out(old, cat)
        if left and not leave:
            raise ConnectorError("LEAVES_TEXT", f"{name} is another database. Not used there: {'; '.join(left)}." if ds else f"Not used with {name}: {'; '.join(left)}.",
                                 "They are kept and come back when you connect to the old database again.")
        stayed = len(cat["tables"])
        if kept["tables"]:
            # As it was, like after a refresh: what names a column that is gone since then is said, and not dropped.
            with_fields(adapter, live, kept)
            cat = catalog.together(cat, catalog.parse(catalog.grown(there["semantic_yaml"], there["seen"] or {}, live, ds)))
        text = catalog.dump(cat) if cat["tables"] else ""
        patch = {"semantic_yaml": text, "tables": [t.id for t in live if catalog.table_key(t, ds) in cat["tables"]], "stats": stats(cat, live, ds),
                 "status": "Connected" if text else "Needs attention",
                 "status_message": None if text else f"{f'You changed the database to {name}' if ds else 'This data source uses all databases now'}. Select {'tables' if adapter.sqlglot_dialect else 'collections'} to ask questions about"}
        if kept["tables"]:
            patch.update(self._state(text, adapter, live))
        return patch, {"database": name, "stayed": stayed, "back": len(patch["tables"]) - stayed}

    def _carried(self, old: dict, adapter: DatabaseAdapter, live: list[Table]) -> dict:
        with_fields(adapter, live, old)
        both = catalog.same_tables(old, live, adapter.default_schema(), loose=not adapter.sqlglot_dialect)
        if not both:
            return {"tables": {}}
        cat = catalog.carry(old, self._draft(adapter, live, both))
        cat["verified_queries"] = [v for v in verified_of(cat) if self._works(adapter, v["sql"], allowed_tables(adapter, cat))]
        return {k: v for k, v in cat.items() if v}

    @staticmethod
    def _works(adapter: DatabaseAdapter, sql: str, allowed: set[str]) -> bool:
        try:
            adapter.explain(guarded(sql, allowed, adapter.default_schema(), adapter.sqlglot_dialect))
            return True
        except Exception:
            return False

    # ── loaded files ──────────────────────────────────────────────────────
    # config of a file source: sources (FILE_KEYS), and since the SQL Editor can change the tables:
    #   edited  loaded tables that no longer are what their file says: a load would lose that
    #   since   every table changed after the last load: undoing that load would lose that
    #   told    the person has read that their files stay as they are
    #   undo    there is a copy from before the last load

    def update_files(self, tenant_id: str, ds_id: str, items: list[dict], remove: list[str], enrich: bool = False, lose: list[str] = ()) -> dict:
        """Adds tables and rows, replaces the tables of items without a mode, removes the ones in `remove`. Tables that a person made in
        the SQL Editor stay. lose: the changed tables that the person agreed to lose."""
        with store.changing(ds_id):
            row = self._row(tenant_id, ds_id)
            if row["connector"] != "files":
                raise ConnectorError("UNSUPPORTED", "Files can only be added to a file source.")
            cfg, adapter = row["config"] or {}, self.queries.get_connection("files", store.connection(ds_id))
            sources, edited = cfg.get("sources") or [], cfg.get("edited") or []
            there, loaded = {t.name.lower() for t in adapter.introspect()}, {s["table"] for s in sources}
            items = _marked(items)
            touched = {*remove, *(i["table"] for i in items if not i["add"])}
            _agreed(sorted(t for t in touched if t in edited or (t in there and t not in loaded)), lose)
            store.load(ds_id, items, remove, keep={**{k: row[k] for k in _KEPT}, "config": {**cfg, "ownMarks": True}})
            try:
                live = live_schema(adapter, f"{tenant_id}:{ds_id}", fresh=True)
                new = {f"main.{i['table']}" for i in items if i["table"] not in loaded or i["table"] not in there}
                tables = [t.id for t in live if t.id in new or t.id in (row["tables"] or [])]
                text, enrich_error = self._semantic(tenant_id, adapter, live, tables, enrich, row["name"], row["settings"], row["semantic_yaml"])
                config = {**cfg, **self._stored_config(adapter, [*(s for s in sources if s["table"] not in touched), *items]),
                          # a table that no file made, and that now has rows of a file, is still more than its file says
                          "edited": sorted({*(t for t in edited if t not in touched), *(i["table"] for i in items if i["add"] and i["table"] in there - loaded - touched)}),
                          "since": [], "undo": True}
                patch = {"tables": tables, "config": config, "semantic_yaml": text, **self._state(text, adapter, live)}
                saved = self.repo.update(tenant_id, ds_id, patch, synced=True)
            except Exception:
                store.undo(ds_id)
                schema_cache.forget(f"{tenant_id}:{ds_id}")
                raise
            return {**to_api(saved, detail=True), "enrichError": enrich_error}

    def undo_load(self, tenant_id: str, ds_id: str, lose: list[str] = ()) -> dict:
        """One step back: the tables as they were before files were last loaded, added or removed."""
        with store.changing(ds_id):
            row = self._row(tenant_id, ds_id)
            cfg = row["config"] or {}
            if row["connector"] != "files" or not cfg.get("undo"):
                raise ConnectorError("NOTHING_TO_UNDO", "There is no earlier load to go back to.")
            _agreed(cfg.get("since") or [], lose)
            was = store.undo(ds_id)
            was["config"] = {**was["config"], "undo": False, "told": cfg.get("told", False)}
            by_hand = was["config"].pop("ownMarks", False)
            try:  # what was written about the tables since then stays
                if not by_hand:  # a copy that version 1.2.0 or an older one made
                    was["semantic_yaml"] = old_marks.without(was["semantic_yaml"])
                was["semantic_yaml"] = catalog.dump(catalog.merge(catalog.parse(was["semantic_yaml"]), catalog.parse(row["semantic_yaml"])))
            except ValueError:
                pass
            schema_cache.forget(f"{tenant_id}:{ds_id}")
            return to_api(self.repo.update(tenant_id, ds_id, was, synced=True), detail=True)

    def change_files(self, tenant_id: str, ds_id: str, adapter: DatabaseAdapter, changes: list[tuple[str, statements.Change]], run):
        """run() makes changes that the person confirmed in the SQL Editor. Which tables they touch is written down
        first, so that a later load never loses a change without asking; then everything that names them follows."""
        with store.changing(ds_id):
            cfg = self._row(tenant_id, ds_id)["config"] or {}
            loaded = [s["table"] for s in cfg.get("sources") or []]
            touched = {t.lower() for _, c in changes for t in (c.tables or loaded)}
            marked = {**cfg, "edited": sorted({*(cfg.get("edited") or []), *(t for t in loaded if t in touched)}),
                      "since": sorted({*(cfg.get("since") or []), *touched}) if cfg.get("undo") else [], "told": True}
            before = adapter.introspect()
            self.repo.update(tenant_id, ds_id, {"config": marked})
            done = run()
            if any(r["kind"] and r["status"] in ("ok", "unknown") for r in done.results):
                try:
                    self._follow(tenant_id, ds_id, adapter, before, changes)
                except Exception:  # the change itself is saved
                    logger.exception("the business context could not follow a change")
                    self.repo.update(tenant_id, ds_id, {"status": "Needs attention", "status_message": _CHANGED + "check the business context."})
            else:
                self.repo.update(tenant_id, ds_id, {"config": cfg})
            return done

    def _follow(self, tenant_id: str, ds_id: str, adapter: DatabaseAdapter, before: list[Table], changes: list) -> None:
        row, live = self._row(tenant_id, ds_id), live_schema(adapter, f"{tenant_id}:{ds_id}", fresh=True)
        cfg, tables, text = row["config"], row["tables"] or [], row["semantic_yaml"]
        renames = [r for sql, c in changes if c.structure and (r := statements.renamed(sql, "duckdb"))]
        for table, column, new in renames:
            if column:
                continue
            tables = [f"main.{new}" if t.lower() == f"main.{table}".lower() else t for t in tables]
            named = [s for s in cfg["sources"] if s["table"] == table.lower()]
            if named and store.may_be_table(new) and not any(s["table"] == new for s in cfg["sources"]):
                for source in named:
                    source["table"] = new  # its files belong to the new name now
                cfg["edited"] = sorted({new, *cfg["edited"]} - {table.lower()})
            if cfg.get("undo"):
                cfg["since"] = sorted({*cfg["since"], new.lower()})
        names = {t.id for t in live}
        patch = {"config": cfg, "tables": list(dict.fromkeys(t for t in tables if t in names))}
        if any(c.structure for _, c in changes):
            text = patch["semantic_yaml"] = catalog.follow(text, renames, before, live, adapter.default_schema())
            patch.update(self._state(text, adapter, live))
            if not patch["tables"]:
                patch.update(status="Needs attention", status_message="Select tables for questions: the ones that were selected are gone.")
        else:
            patch["stats"] = stats(catalog.parse(text), live, adapter.default_schema())
        self.repo.update(tenant_id, ds_id, patch)

    def describe(self, tenant_id: str, ds_id: str, tables: list[str] | None = None) -> dict:
        """The AI writes the descriptions that are empty, and they are saved. {…source, described, complete}.
        tables: only these, as the business context names them. One request, so at most 40."""
        row = first = _with_tables(self._row(tenant_id, ds_id))
        empty = catalog.undescribed(catalog.parse(row["semantic_yaml"]))
        todo = {k: s for k, s in empty.items() if tables is None or k in tables}
        if not todo:
            return {**to_api(row, detail=True), "described": [], "complete": not empty}
        model = own_model(row["name"], row["settings"])
        adapter = self.resolve(tenant_id, row["connector"], row["config"], ds_id)
        live, ds = with_fields(adapter, live_schema(adapter, f"{tenant_id}:{ds_id}"), row["semantic_yaml"]), adapter.default_schema()
        written = self.enricher.enrich(tenant_id, {"tables": todo}, live, ds, adapter.dialect_name, model)["tables"]
        for _ in range(5):  # somebody may have edited the text meanwhile: always fill the newest
            cancel.check()
            row = self._row(tenant_id, ds_id)
            if row["config"] != first["config"] and row["connector"] != "files":
                raise ConnectorError("CONFLICT", "The connection was changed meanwhile, so these descriptions were not saved.", "Start again.")
            cat = catalog.parse(_with_tables(row)["semantic_yaml"])
            added = catalog.fill(cat, written)
            if not added or self.repo.replace_yaml(tenant_id, ds_id, row["semantic_yaml"], editing.edited(row["semantic_yaml"], cat), stats(cat, live, ds)):
                return {**to_api(self._row(tenant_id, ds_id), detail=True), "described": added, "complete": not catalog.undescribed(cat)}
        raise ConnectorError("CONFLICT", "The business context keeps changing. Try again.")

    def suggest_terms(self, tenant_id: str, ds_id: str, schemas: list[str] | None = None) -> dict:
        """The AI proposes business terms, in one request. {terms: [{name, description, sql, tables, check}], dropped}. Nothing is
        saved. A calculation that does not work is not shown. check: what the person should look at, or ""."""
        ds = self.queries.get_database(tenant_id, ds_id)
        model = own_model(ds.name, ds.settings)
        adapter = self.queries.get_connection(ds.connector, ds.connection)
        with self.queries.watch(ds):
            ctx = self.queries.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds_id}", schemas)
        try:
            found = self.enricher.suggest_terms(tenant_id, ctx, adapter.dialect_name, MOST_TERMS, model)
        except LLMOutputError as e:
            raise ConnectorError("LLM_OUTPUT", "The AI's reply could not be read.", "Try again, or choose another model.") from e
        there, out, dropped = {catalog.same(k) for k in ctx.catalog.get("metrics") or {}}, [], 0
        for t in found:
            cancel.check()
            name, meaning, formula = (_text(t.get(k)) for k in ("name", "meaning", "calculation"))
            tables = [x for x in t["tables"] if isinstance(x, str)] if isinstance(t.get("tables"), list) else []
            if not name or not (meaning or formula) or catalog.same(name) in there or len(out) == MOST_TERMS:
                continue
            check = _text(t.get("unsure"))
            try:
                if formula:
                    compared = terms.check(adapter, ctx, formula, tables, lambda q: checked(ctx, adapter, q).run)
                    known = {str(v) for k in tables for cs in catalog.visible_columns(ctx.catalog["tables"][k] or {}).values() if not level(cs) for v in cs.get("values") or {}}
                    if new := [v for v in compared if v not in known]:
                        check = " ".join(filter(None, [f"The app does not know whether {' and '.join(new[:4])} fits your data.", check]))
                elif set(tables) - set(ctx.catalog["tables"]):
                    raise ConnectorError("TERM", "It uses a table that is not selected.")
            except (cancel.Cancelled, ConnectionFailed):
                raise
            except Exception as e:  # what the database says about it varies by driver
                logger.info("a suggested term does not work: %s", type(e).__name__)
                dropped += 1
                continue
            there.add(catalog.same(name))
            out.append({"name": name, "description": meaning, "sql": formula, "tables": tables, "check": check or ("" if formula else "It has no calculation, so nothing could be checked.")})
        return {"terms": out, "dropped": dropped}

    def set_term(self, tenant_id: str, ds_id: str, name: str, description: str, sql: str, tables: list[str], replaces: str = "") -> None:
        """One term of the business context, new or changed."""
        def change(text: str) -> str:
            cat = catalog.parse(text)
            term = {"description": description.strip(), "sql": sql.strip(), "tables": [t for t in tables if t in cat["tables"]]}
            return editing.edited(text, catalog.with_term(cat, name, {k: v for k, v in term.items() if v}, replaces))

        self._change_context(tenant_id, ds_id, change)

    def add_verified(self, tenant_id: str, ds_id: str, question: str, sql: str, replaces: str = "") -> None:
        """Add a known-correct question/SQL pair to the semantic layer. The SQL must pass the guard and run."""
        self.queries.validate(tenant_id, ds_id, sql, execute=True)
        self._change_context(tenant_id, ds_id, lambda text: catalog.add_verified(text, question, sql, replaces))
        if replaces and not catalog.same_question(replaces, question):
            quality_repo.forget_test(ds_id, catalog.same(replaces))

    def remove_verified(self, tenant_id: str, ds_id: str, question: str) -> None:
        def without(text: str) -> str:
            if (new := catalog.remove_verified(text, question)) == text:
                raise NotFound("Verified question")
            return new

        self._change_context(tenant_id, ds_id, without)
        quality_repo.forget_test(ds_id, catalog.same(question))

    def add_hint(self, tenant_id: str, ds_id: str, hint: str) -> None:
        self._change_context(tenant_id, ds_id, lambda text: catalog.add_rule(text, hint))

    def _change_context(self, tenant_id: str, ds_id: str, change) -> None:
        row = _with_tables(self._row(tenant_id, ds_id))
        text = change(row["semantic_yaml"])
        adapter = self.resolve(tenant_id, row["connector"], row["config"], ds_id)
        checked = self._checked(text, adapter, live_schema(adapter, f"{tenant_id}:{ds_id}"))
        if not self.repo.replace_yaml(tenant_id, ds_id, row["semantic_yaml"], text, checked["stats"]):
            raise ConnectorError("CONFLICT", "The business context was just changed. Try again.")

    def delete(self, tenant_id: str, ds_id: str) -> None:
        row = self._row(tenant_id, ds_id)
        if row["connector"] == "files":
            store.drop(ds_id)  # first: a failure keeps the row, so delete can be retried
        self.repo.delete(tenant_id, ds_id)
        schema_cache.forget(f"{tenant_id}:{ds_id}")

    def refresh(self, tenant_id: str, ds_id: str, lose: list[str] = ()) -> dict:
        """Databases: read the schema again. "changes": the tables that are new and gone since it was last read, and those
        with other columns. New columns of a selected table are used from now on.
        Files: load the original files again."""
        ds = self.queries.get_database(tenant_id, ds_id)
        if ds.connector == "mongodb" and not ds.connection.admin_signs_in and self.typed(tenant_id, "mongodb", ds.row["config"], ds_id).place() != \
                self.queries.get_connection("mongodb", ds.connection).place():
            try:
                return self.update(tenant_id, ds_id, SimpleNamespace(name=None, connection={}, tables=None, semanticYaml=None, settings=None, enrich=False, leave=False))
            except Exception as e:  # nothing was changed; it goes on with the one database
                logger.warning("still only the database admin: %s", getattr(e, "code", type(e).__name__))
        if ds.connector == "files":
            items = ds.row["config"].get("sources") or []
            missing = sorted({i["file"] for i in items if not Path(i["path"]).exists()})
            if missing:
                raise ConnectorError("FILES_MOVED", f"Not where it was: {', '.join(missing)}.",
                                     "Add the file again to replace its table. The rows already loaded are still here.")
            first = {i["table"]: n for n, i in reversed(list(enumerate(items)))}  # it makes the table anew, the others add to it
            return self.update_files(tenant_id, ds_id, [{**i, "mode": "" if first[i["table"]] == n else "add"} for n, i in enumerate(items)], [], lose=lose)
        adapter = self.queries.get_connection(ds.connector, ds.connection)
        try:
            live = with_fields(adapter, live_schema(adapter, f"{tenant_id}:{ds_id}", fresh=True), ds.semantic_yaml)
        except Exception as e:
            msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            return to_api(self.repo.update(tenant_id, ds_id, {"status": "Error", "status_message": msg}), detail=True)
        now, before, text = seen(live), place_repo.get(ds_id, adapter.place())["seen"], ds.semantic_yaml
        patch: dict = {}
        if text:
            text = catalog.grown(text, before or {}, live, adapter.default_schema())
            patch = {"semantic_yaml": text, **self._state(text, adapter, live)}
        before = now if before is None else before
        changes = {"new": [t for t in now if t not in before], "gone": [t for t in before if t not in now],
                   "columns": [{"table": t, "new": new, "gone": gone} for t in now if now[t] is not None and before.get(t) is not None
                               for new, gone in [([c for c in now[t] if c not in before[t]], [c for c in before[t] if c not in now[t]])] if new or gone]}
        saved = self.repo.update(tenant_id, ds_id, patch, synced=True)
        place_repo.saw(ds_id, adapter.place(), now)
        return {**to_api(saved, detail=True), "changes": changes}

    # ── helpers ───────────────────────────────────────────────────────────

    def _row(self, tenant_id: str, ds_id: str) -> dict:
        row = self.repo.get(tenant_id, ds_id)
        if not row:
            raise NotFound()
        return row

    def _name(self, tenant_id: str, name: str, ds_id: str | None = None) -> str:
        name = name.strip()
        if not NAME.match(name):
            raise ConnectorError("BAD_NAME", "Enter a name of up to 80 characters.")
        if self.repo.name_taken(tenant_id, name, ds_id):
            raise ConnectorError("NAME_TAKEN", f'A data source called "{name}" already exists.')
        return name

    @staticmethod
    def _must_connect(adapter: DatabaseAdapter):
        test = adapter.test()
        if not test.ok:
            raise ConnectorError(test.error["code"], test.error["message"], test.error.get("hint"))
        return test

    @staticmethod
    def _checked(text: str, adapter: DatabaseAdapter, live: list[Table]) -> dict:
        check = catalog.validate(text, with_fields(adapter, live, text), adapter.default_schema())
        if not check["ok"]:
            raise ConnectorError("SEMANTIC_INVALID", "The business context has errors: " + "; ".join(check["errors"][:5]))
        return {"semantic_yaml": text, "stats": stats(catalog.parse(text), live, adapter.default_schema())}

    @staticmethod
    def _drift(text: str, adapter: DatabaseAdapter, live: list[Table], what: str) -> dict:
        """The status of a source whose database may no longer have what its business context names."""
        check = catalog.validate(text, with_fields(adapter, live, text), adapter.default_schema())
        return {"status": "Connected" if check["ok"] else "Needs attention",
                "status_message": None if check["ok"] else what + "; ".join(check["errors"][:3]),
                "stats": stats(catalog.parse(text), live, adapter.default_schema())}

    def _state(self, text: str, adapter: DatabaseAdapter, live: list[Table]) -> dict:
        """_drift(), which also tries the questions marked as correct."""
        out = self._drift(text, adapter, live, _CHANGED)
        if out["status"] == "Connected":
            there = {t.id.lower() if adapter.sqlglot_dialect == "duckdb" else t.id for t in live}
            broken = [f'"{v["question"]}" no longer works' for v in verified_of(catalog.parse(text)) if not self._works(adapter, v["sql"], there)]
            if broken:
                out.update(status="Needs attention", status_message=_CHANGED + "; ".join(broken[:3]))
        return out

    @staticmethod
    def _stored_config(adapter: DatabaseAdapter, items: list[dict]) -> dict:
        if adapter.connector == "files":
            return {"sources": [{k: i.get(k) for k in FILE_KEYS} for i in items]}
        cfg = adapter.cfg
        public = cfg.public()
        if cfg.mode == "uri" and cfg.uri:
            public["uriDisplay"] = adapter.uri_display()
        return public


_CHANGED = "The tables changed: "
_KEPT = ("config", "tables", "semantic_yaml", "stats", "status", "status_message")  # what undo_load() brings back


def _marked(items: list[dict]) -> list[dict]:
    """add: this file fills a table together with the ones before it."""
    made = [i["table"] for i in items if i.get("mode") != "add"]
    if len(set(made)) < len(made):
        raise ConnectorError("SAME_NAME", "Two of these files would make the same table.", "Give each table its own name.")
    return [{**i, "add": i.get("mode") == "add"} for i in items]


def _agreed(tables: list[str], lose: list[str]) -> None:
    if not set(tables) <= set(lose):
        raise WouldLose(tables)


def _with_tables(row: dict) -> dict:
    if not row["semantic_yaml"]:
        raise ConnectorError("NO_TABLES", NO_TABLES, WHERE)
    return row


def catalog_or_none(text: str | None) -> dict:
    return catalog.parse(text) if text else {"tables": {}}


def seen(live: list[Table]) -> dict[str, list[str] | None]:
    return {t.id: [c.name for c in t.columns] if t.read else None for t in live}


def _needs_name(adapter: DatabaseAdapter) -> None:
    if adapter.nameless():
        raise ConnectorError("DB_MISSING", "Choose a database first.", "Or enter its name.")


def _still_read_only(names: list[str], was: str, now: str) -> list[str]:
    """Read-only belongs to a database, and "" means the source's own: name the one before, and find the new one."""
    return sorted({"" if (d or was).lower() == now.lower() else d or was for d in names})


def with_saved_secrets(row: dict, connector: str, cfg: ConnectionConfig) -> ConnectionConfig:
    """Fill blank secrets from the saved source, but only for the server they were saved for: a typo in
    the host must not send the password somewhere else."""
    def server(c: ConnectionConfig):
        return c.uri if c.mode == "uri" and c.uri else (c.host.strip().lower(), c.port, c.srv)

    if crypto.is_locked(row["secret"]) and any(cfg.secrets().values()):
        return cfg  # entered again, because the saved ones do not open
    secrets = crypto.open_(row["secret"])
    filled = cfg.with_secrets(secrets)
    saved = ConnectionConfig.model_validate(row["config"] or {}).with_secrets(secrets)
    if connector == row["connector"] and server(filled) == server(saved):
        return filled
    needed = ["uri"] if cfg.mode == "uri" else [] if cfg.x509 else ["password"]
    if cfg.x509:
        needed.append("client_cert")
    if any(secrets.get(k) and not getattr(cfg, k) for k in needed):
        raise ConnectorError("PASSWORD_REQUIRED", "The server address changed, so the saved credentials cannot be reused.",
                             "Enter the password, connection string or certificate again.")
    return cfg


def stats(cat: dict, live: list[Table], ds: str) -> dict:
    by_key = {catalog.table_key(t, ds): t for t in live}
    keys = [k for k in cat.get("tables", {}) if k in by_key]
    cols = sum(len(catalog.visible_columns(cat["tables"][k] or {})) for k in keys)
    return {"tablesSelected": len(keys), "tablesTotal": len(live), "columnsCount": cols, "schemas": Counter(by_key[k].schema for k in keys),
            "rowsApprox": sum(by_key[k].rowCount or 0 for k in keys),
            "sizeBytes": sum(by_key[k].sizeBytes or 0 for k in keys),
            "semanticCoverage": catalog.coverage(cat),
            "verifiedQueries": len(cat.get("verified_queries") or [])}


def to_api(row: dict, q7: dict[str, int] | None = None, detail: bool = False) -> dict:
    """Row -> the shape the app shows (src/lib/api.ts, Datasource)."""
    cfg = row["config"] or {}
    st = row["stats"] or {}
    if row["connector"] == "files":
        names = sorted({s["file"] for s in cfg.get("sources") or []})
        location = names[0] if len(names) == 1 else f"{len(names)} files"
    elif cfg.get("mode") == "uri":
        location = cfg.get("uriDisplay") or "connection string"
        if row["connector"] == "mongodb" and cfg.get("adminSignsIn") and not cfg.get("chosenDatabase") and not cfg.get("database"):
            location = location.removesuffix("/admin")
    else:
        port = "" if (row["connector"] == "mongodb" and cfg.get("srv")) else f":{cfg.get('port')}" if cfg.get("port") else ""
        location = f"{cfg.get('host', '')}{port}/{cfg.get('database', '')}"
    if row["connector"] == "mongodb" and location != "connection string" and not location.partition("/")[2]:
        location = f"{location.rstrip('/')}, all databases"
    out = {
        "id": row["id"], "name": row["name"], "connector": row["connector"], "status": row["status"],
        "locked": crypto.is_locked(row["secret"]),
        "statusMessage": row["status_message"], "location": location, "currency": currency_of(row["settings"]),
        "llmConfigId": ((row["settings"] or {}).get("answers") or {}).get("llmConfigId"),
        "readOnly": read_only(row["connector"], row["settings"]),
        **{k: st.get(k, 0) for k in ("tablesSelected", "tablesTotal", "columnsCount", "rowsApprox", "semanticCoverage", "verifiedQueries")},
        "schemas": [{"name": n, "tables": c} for n, c in sorted((st.get("schemas") or Counter(t.partition(".")[0] for t in row["tables"] or [])).items())],
        "queries7d": (q7 or {}).get(row["id"], 0), "serverVersion": row["server_version"],
        "lastSyncedAt": row["last_synced_at"].isoformat() if row["last_synced_at"] else None,
        "createdAt": row["created_at"].isoformat(), "updatedAt": row["updated_at"].isoformat(),
    }
    if detail:
        out.update(connection=cfg, changedTables=cfg.get("edited") or [], canUndoLoad=bool(cfg.get("undo")), tables=row["tables"] or [], semanticYaml=row["semantic_yaml"],
                   settings=row["settings"] or {})
    return out
