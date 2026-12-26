"""SqlQueryService: the NL-to-SQL use case for one saved data source.

    question
      -> get_database()        saved data source, secrets decrypted          (repository + security)
      -> get_connection()      right adapter: Postgres / MySQL / MariaDB / SQL Server / Files / Mongo   (adapters.factory)
      -> get_semantic_layer()  YAML catalog checked against the live schema   (semantic)
      -> SqlGenerator          LLM writes SQL from the semantic context        (llm)
      -> sql_guard             one read-only SELECT, allowed tables, LIMIT      (security)
      -> adapter.run_readonly  READ ONLY transaction with a timeout; errors go back to the LLM to fix
      -> SqlGenerator.summarize  short answer from the rows

Routers call this; it never touches HTTP."""
import hashlib
import json
import re
import time
from contextlib import contextmanager

import sqlglot
from sqlglot import exp

from adapters import get_adapter, structure
from adapters.mongo import guard as mongo_guard
from common import config
from common.logger import get_logger
from domain.errors import ConnectionFailed, ConnectorError, NotFound
from domain.models import ConnectionConfig, DataSource, SemanticContext, Table
from domain.ports import DatabaseAdapter
from llm import consent
from llm.client import LlmClient, LLMOutputError, llm_config_id, provider_error
from llm.sql_generator import SqlGenerator
from repository import datasource_repo
from security import crypto, personal, sql_guard
from semantic import catalog, terms
from service.schema_cache import live_schema, marked
from files import store

logger = get_logger(__name__)
def _version(ds: DataSource, schemas: list[str] | None = None) -> str:
    return hashlib.sha1(((ds.semantic_yaml or "") + "".join(f"\n{s}" for s in sorted(schemas or []))).encode()).hexdigest()




def verified_of(cat: dict) -> list[dict]:
    return [v for v in cat.get("verified_queries") or [] if isinstance(v, dict) and v.get("question") and v.get("sql")]


def _first_line(e: Exception) -> str:
    return getattr(e, "message", None) or (str(e).strip().splitlines() or [type(e).__name__])[0]


def limits(ds: DataSource) -> tuple[int, int]:
    """(max rows, timeout in ms) for this source."""
    guard = ds.settings.get("guardrails") or {}
    return (min(int(guard.get("maxRows") or config.SQL_MAX_ROWS), config.SQL_MAX_ROWS),
            min(int(guard.get("timeoutSec") or 60) * 1000, config.SQL_TIMEOUT_MS))


def _or_nothing(adapter: DatabaseAdapter, read, nothing):
    try:
        return read(adapter)
    except ConnectionFailed:
        raise
    except Exception as e:  # what cannot be read counts as personal
        logger.info("%s not readable: %s", read.__name__, type(e).__name__)
        return nothing


def checked(ctx: SemanticContext, adapter: DatabaseAdapter, safe: str) -> personal.Checked:
    """For a query of the AI that passed the guard: what to run, and which columns of the result to cover."""
    if ctx.personal is None:
        return personal.Checked(safe)
    return ctx.personal.check(safe, adapter.sqlglot_dialect) if adapter.sqlglot_dialect else ctx.personal.check_pipeline(safe)


def may_send(ctx: SemanticContext, history: list[dict]) -> list[dict]:
    """Earlier turns, without queries that name a column the AI may not know (it was excluded later, say)."""
    return [{**t, "sql": None} if ctx.personal and ctx.personal.mentions(t.get("sql")) else t for t in history]


def guarded(query, allowed: set[str], default_schema: str, dialect: str, max_rows: int = config.SQL_MAX_ROWS) -> str:
    return sql_guard.validate(query, allowed, default_schema, max_rows, dialect) if dialect else mongo_guard(query, allowed, default_schema)


def fits(ctx: SemanticContext, dialect: str, query) -> bool:
    """Whether an earlier query uses only tables that are selected now, and columns that exist. The selection may have
    changed, or the whole database. ponytail: columns by name, whatever their table."""
    known = {c.name.lower().split(".")[0] for t in ctx.live if t.id in ctx.allowed or t.id.lower() in ctx.allowed for c in t.columns}
    try:
        safe = guarded(query, ctx.allowed, ctx.default_schema, dialect)
        if not dialect:
            made = {k.lower() for k in re.findall(r'"([^"$][^".]*)[^"]*":', safe)}
            return {f.lower() for f in re.findall(r'"\$([^"$.]+)[^"]*"(?!:)', safe)} <= known | made | {"_id"}
        tree = sqlglot.parse_one(safe, read=dialect)
        made = {a.alias.lower() for a in tree.find_all(exp.Alias)} | {c.name.lower() for a in tree.find_all(exp.TableAlias) for c in a.args.get("columns") or ()}
        return {c.name.lower() for c in tree.find_all(exp.Column)} - {"", "*"} <= known | made
    except Exception:  # what cannot be read is no example
        return False


def usable(ctx: SemanticContext, dialect: str, history: list[dict]) -> list[dict]:
    return [t if not t.get("sql") or fits(ctx, dialect, t["sql"]) else {**t, "sql": None} for t in may_send(ctx, history)]


NO_TABLES = "Questions are paused: no tables are selected for this data source."
WHERE = "Select them in the settings of this data source, under Tables and context."


def told(e: Exception, ctx: SemanticContext | None, query) -> str:
    """An error as the AI may read it. A database quotes values of the data in its own; ours only name what the AI wrote."""
    if isinstance(e, (sql_guard.UnsafeSQL, LLMOutputError, ConnectorError)):
        return _first_line(e)
    # PyMySQL: (code, message). python-tds: the server's words are in .text
    said = getattr(e, "text", None) or (e.args[-1] if type(e).__module__.startswith("pymysql") and e.args else None)
    text = (str(said or "").strip().splitlines() or [_first_line(e)])[0]
    return personal.without_values(text, str(query or ""), ctx.personal.names() if ctx and ctx.personal else set())


def choose_model(ds: DataSource, question: str, send_to: dict | None) -> dict | None:
    """Sets the model for this question on `ds`, or returns the result that asks the person first. Nothing was sent then."""
    model, ask = consent.choose([ds], send_to)
    if ask:
        return {"question": question, "status": "model_needed", "attempts": [], **ask}
    ds.settings = {**ds.settings, "answers": {**(ds.settings.get("answers") or {}), "llmConfigId": model}}
    return None


def with_fields(adapter: DatabaseAdapter, live: list[Table], text: str | dict | None = None, tables=()) -> list[Table]:
    """`live`, with the fields of the tables that this business context, or `tables` (ids), names. Only MongoDB with many
    collections leaves them out at first."""
    if all(t.read for t in live):
        return live
    try:
        named = (text if isinstance(text, dict) else catalog.parse(text) if text else {}).get("tables") or {}
    except ValueError:  # whoever uses the text says what is wrong with it
        named = {}
    ds = adapter.default_schema()
    adapter.read_fields(live, {t.id for t in live if t.id in tables or catalog.table_key(t, ds) in named})
    return live


# In front of the schema, when one MongoDB source uses several databases.
SEVERAL = """These collections are in several databases: each is written as database.collection here. EVERY query must name its database, on its own:
{"database": "<database>", "collection": "<collection, without the database>", "pipeline": [...]}. One query reads ONE database: $lookup and
$graphLookup reach only collections of that same database, and "from" is the collection's name alone. If a question needs collections of two
databases together, say so in a clarification and offer what one of them can answer.
"""


def allowed_tables(adapter: DatabaseAdapter, cat: dict) -> set[str]:
    """What the guard compares names with. For loaded files it folds them to lower case, as DuckDB takes any case."""
    ids = catalog.allowed_ids(cat, adapter.default_schema())
    return {i.lower() for i in ids} if adapter.sqlglot_dialect == "duckdb" else ids


def run_capped(adapter: DatabaseAdapter, safe: str, max_rows: int, timeout_ms: int) -> dict:
    """Runs a checked query. "truncated" is true when there are more than max_rows rows."""
    if adapter.sqlglot_dialect:  # the others ask for the extra row themselves
        safe = sql_guard.one_more(safe, max_rows, adapter.sqlglot_dialect)
    return adapter.run_readonly(safe, max_rows, timeout_ms)


EVERY = ("*",)  # instead of a person's choice, where nothing goes to the AI


def _chosen(tables: list[Table], schemas, what: str) -> set[str]:
    """The schemas (MongoDB: databases) that the person chose for this question. Nothing goes to the AI before they did."""
    there = {t.schema for t in tables}
    if schemas is EVERY or (not schemas and len(there) < 2):
        return there
    if not schemas:
        raise ConnectorError("CHOOSE_SCHEMAS", f"Choose the {what}s that this question may use.", "Nothing was sent to the AI yet.")
    if gone := sorted(set(schemas) - there):
        raise ConnectorError("CHOOSE_SCHEMAS", f"{' and '.join(gone)} {'has' if len(gone) == 1 else 'have'} no selected tables any more.",
                             f"Choose the {what}s again. Nothing was sent to the AI yet.")
    return set(schemas)


def schemas_read(adapter: DatabaseAdapter, queries) -> list[str]:
    """The schemas (MongoDB: databases) that these queries read."""
    out: set[str] = set()
    for q in queries:
        if adapter.sqlglot_dialect:
            out |= sql_guard.schemas_of(q, adapter.default_schema(), adapter.sqlglot_dialect)
        else:
            out.add(json.loads(q).get("database") or adapter.default_schema())
    return sorted(out)


def used_schemas(ctx: SemanticContext, adapter: DatabaseAdapter, queries) -> dict:
    """For an answer: {"used": [...]}, when the source has several schemas."""
    return {"used": schemas_read(adapter, queries)} if ctx.several else {}


def explained(ctx: SemanticContext, adapter: DatabaseAdapter, question: str, sql: str, named=None) -> dict:
    """For an answer: which terms of the business context it uses, and what it calculated, for a person who defines it otherwise."""
    return {"terms": terms.used(ctx.catalog, named, sql),
            "calculation": terms.calculation(sql, question, ctx.catalog, ctx.default_schema, adapter.sqlglot_dialect)}


class SqlQueryService:
    def __init__(self, repo=datasource_repo, llm: LlmClient | None = None):
        self.repo = repo
        self.generator = SqlGenerator(llm or LlmClient())

    # ── data source and connection ────────────────────────────────────────

    def get_database(self, tenant_id: str, ds_id: str) -> DataSource:
        """Saved data source for this tenant with its connection ready to use."""
        row = self.repo.get(tenant_id, ds_id)
        if not row:
            raise NotFound()
        if row["connector"] == "files":
            cfg = store.connection(row["id"])
        else:
            cfg = ConnectionConfig.model_validate(row["config"]).with_secrets(crypto.open_(row["secret"]))
        return DataSource(id=row["id"], tenant_id=tenant_id, name=row["name"], connector=row["connector"],
                          status=row["status"], connection=cfg, semantic_yaml=row["semantic_yaml"] or "",
                          tables=row["tables"] or [], settings=row["settings"] or {}, row=row)

    @staticmethod
    def get_connection(connector: str, cfg: ConnectionConfig) -> DatabaseAdapter:
        """The adapter for this engine (PostgresAdapter, MySQLAdapter, MariaDBAdapter, SqlServerAdapter, FilesAdapter, MongoAdapter)."""
        return get_adapter(connector, cfg)

    @contextmanager
    def watch(self, ds: DataSource):
        """A saved source whose database cannot be reached becomes Error, so the UI stops offering it."""
        try:
            yield
        except ConnectionFailed as e:
            if (ds.connector != "files" and e.code not in ("DB_BUSY", "CANCELLED")
                    and ds.status in ("Connected", "Syncing", "Needs attention")):
                self._set_status(ds, "Error", e.message)
            raise

    def answered(self, ds: DataSource) -> None:
        """A query ran, so an earlier connection error is over."""
        if ds.status == "Error":
            self._set_status(ds, "Connected", None)

    def _set_status(self, ds: DataSource, status: str, message: str | None) -> None:
        try:
            self.repo.update(ds.tenant_id, ds.id, {"status": status, "status_message": message})
        except Exception as e:  # must not hide the answer or the real error
            logger.warning("could not mark %s as %s: %s", ds.id, status, e)

    # ── semantic layer ────────────────────────────────────────────────────

    @staticmethod
    def get_semantic_layer(adapter: DatabaseAdapter, yaml_text: str, cache_key: str | None = None, schemas=None) -> SemanticContext:
        """schemas: the person's choice. A source with several needs one, so no way to the AI can leave it out."""
        live = with_fields(adapter, live_schema(adapter, cache_key), yaml_text)
        ds = adapter.default_schema()
        if not yaml_text or not (cat := catalog.present(catalog.parse(yaml_text), live, ds))["tables"]:
            raise ConnectorError("NO_TABLES", NO_TABLES, WHERE)
        p = marked(cache_key, live, yaml_text, lambda: personal.marks(
            cat, live, ds, lambda: _or_nothing(adapter, structure.views, {}), adapter.sqlglot_dialect,
            lambda: {r["name"] for r in _or_nothing(adapter, structure.routines, [])} if adapter.sqlglot_dialect else set()))
        cat = personal.with_marks(cat, p)
        tables = [t for t in live if catalog.table_key(t, ds) in cat["tables"]]
        chosen, several = _chosen(tables, schemas, "schema" if adapter.sqlglot_dialect else "database"), len({t.schema for t in tables}) > 1
        if len(keys := {catalog.table_key(t, ds) for t in tables if t.schema in chosen}) < len(cat["tables"]):
            cat = catalog.within(cat, keys)
        ctx = SemanticContext(personal=p, several=several, catalog=cat, live=live, default_schema=ds, allowed=allowed_tables(adapter, cat),
                              schema_text=("" if ds or adapter.sqlglot_dialect else SEVERAL) + catalog.render(cat, live, ds), glossary_text=catalog.glossary(cat))
        if cat.get("verified_queries"):  # one on a table that is not selected, or on what is gone, is no example
            ctx.catalog = {**cat, "verified_queries": [v for v in verified_of(cat) if fits(ctx, adapter.sqlglot_dialect, v["sql"])]}
        return ctx

    # ── SQL check (shared by the wizard and saved sources) ───────────────

    @staticmethod
    def check_sql(adapter: DatabaseAdapter, query: str, allowed: set[str] | None, execute: bool = True,
                  max_rows: int = 100) -> dict:
        """Guard + run (or EXPLAIN) one query. allowed=None: SQL a person wrote, on any table their login can read."""
        if not adapter.sqlglot_dialect:  # Mongo: read-only stages, allowed collections; run what was checked
            safe = mongo_guard(query, allowed, adapter.default_schema())
            return {"sql": query, **(adapter.run_readonly(safe, max_rows) if execute else {})}
        ds = adapter.default_schema()
        if allowed is None and adapter.sqlglot_dialect == "tsql":
            allowed = {t.id for t in live_schema(adapter)}
        safe = sql_guard.validate(query, allowed, ds, max_rows, adapter.sqlglot_dialect)
        if not execute:
            adapter.explain(safe)
            return {"sql": safe}
        return {"sql": safe, **run_capped(adapter, safe, max_rows, config.SQL_TIMEOUT_MS)}

    # ── use cases ─────────────────────────────────────────────────────────

    def query(self, tenant_id: str, ds_id: str, question: str, history: list[dict] | None = None,
              execute: bool = True, summarize: bool = True, user: str | None = None, send_to: dict | None = None,
              schemas: list[str] | None = None) -> dict:
        """Plain-English question -> SQL -> rows -> short answer."""
        ds, adapter = self.ready(tenant_id, ds_id)
        if ask := choose_model(ds, question, send_to):
            return ask
        with self.watch(ds):
            ctx = self.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds_id}", schemas)
            res = self.answer(tenant_id, ds, adapter, ctx, question, history or [], execute, summarize)
        if res["status"] == "ok":
            self.answered(ds)
        self.repo.log_query(tenant_id, ds_id, user, question, res.get("sql"), res["status"], res.get("rowCount"), res.get("elapsedMs"))
        return res

    def ready(self, tenant_id: str, ds_id: str) -> tuple[DataSource, DatabaseAdapter]:
        """The source and its adapter, if questions can be asked on it."""
        ds = self.get_database(tenant_id, ds_id)
        if ds.status in ("Paused", "Draft"):
            raise ConnectorError("NOT_READY", f"This data source is {ds.status.lower()}.")
        adapter = self.get_connection(ds.connector, ds.connection)
        if not adapter.supports_nl_sql:
            raise ConnectorError("UNSUPPORTED", f"Questions over {adapter.dialect_name} are coming next. Use Check query for now.")
        if not ds.semantic_yaml:
            raise ConnectorError("NO_TABLES", NO_TABLES, WHERE)
        return ds, adapter

    def validate(self, tenant_id: str, ds_id: str, query: str, execute: bool = False, max_rows: int = 100,
                 user: str | None = None) -> dict:
        """Guard + EXPLAIN (or run) a hand-written query against the saved source's semantic layer."""
        ds = self.get_database(tenant_id, ds_id)
        adapter = self.get_connection(ds.connector, ds.connection)
        if not ds.semantic_yaml:
            raise ConnectorError("NO_TABLES", NO_TABLES, WHERE)
        allowed = allowed_tables(adapter, catalog.parse(ds.semantic_yaml))
        with self.watch(ds):
            res = self.check_sql(adapter, query, allowed, execute, max_rows)
        if execute:
            self.answered(ds)
            self.repo.log_query(tenant_id, ds_id, user, None, res.get("sql"), "ok", res.get("rowCount"), res.get("elapsedMs"))
        return res

    def suggestions(self, tenant_id: str, ds_id: str, schemas: list[str] | None = None) -> dict:
        """Starter questions without the AI and without the database: verified ones, those the AI suggested earlier, and
        some made here from the names of the tables and columns. schemas: only about these."""
        ds = self.get_database(tenant_id, ds_id)
        cat = catalog.parse(ds.semantic_yaml) if ds.semantic_yaml else {}
        if schemas and cat:
            adapter = self.get_connection(ds.connector, ds.connection)
            cat = catalog.within(cat, {k for k in cat["tables"] if catalog.schema_of(k, adapter.default_schema()) in schemas})
            cat["verified_queries"] = [v for v in verified_of(cat) if self._reads_only(adapter, v["sql"], schemas)]
        verified = [v["question"] for v in verified_of(cat)]
        topics = [{"name": "Verified", "questions": verified[:4]}] if verified else []
        kept = datasource_repo.suggestions(ds_id, _version(ds, schemas))
        return {"topics": topics + (kept or catalog.starters(cat)), "fromAi": bool(kept)}

    @staticmethod
    def _reads_only(adapter: DatabaseAdapter, query, schemas: list[str]) -> bool:
        try:
            return set(schemas_read(adapter, [query])) <= set(schemas)
        except Exception:  # what cannot be read is no example
            return False

    def fill_used(self, tenant_id: str, ds_id: str, messages: list[dict]) -> None:
        """Answers from before the app kept it: which schemas they used, as far as their query and the source of today say."""
        old = [m["result"] for m in messages if isinstance(m.get("result"), dict) and m["result"].get("sql") and not m["result"].get("sources") and "used" not in m["result"]]
        if not old:
            return
        try:
            ds = self.get_database(tenant_id, ds_id)
            there, adapter = {t.partition(".")[0] for t in ds.tables}, self.get_connection(ds.connector, ds.connection)
        except ConnectorError:
            return
        for r in old if len(there) > 1 else []:
            try:
                if set(found := schemas_read(adapter, [r["sql"]])) <= there:
                    r["used"] = found
            except Exception:  # it stays unknown
                continue

    def suggest(self, tenant_id: str, ds_id: str, schemas: list[str] | None = None) -> dict:
        """Asks the AI for starter questions, when the person clicks for it. They are kept until the business context changes."""
        ds = self.get_database(tenant_id, ds_id)
        model = consent.own_model(ds.name, ds.settings)
        adapter = self.get_connection(ds.connector, ds.connection)
        with self.watch(ds):
            ctx = self.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds_id}", schemas)
        datasource_repo.keep_suggestions(ds_id, _version(ds, schemas), self.generator.suggest(tenant_id, ctx, adapter.dialect_name, model))
        return self.suggestions(tenant_id, ds_id, schemas)

    # ── pipeline ──────────────────────────────────────────────────────────

    def answer(self, tenant_id: str, ds: DataSource, adapter: DatabaseAdapter, ctx: SemanticContext,
               question: str, history: list[dict], execute: bool, summarize: bool, fresh: bool = False) -> dict:
        """fresh: ask the AI, also when it answered this before."""
        t0 = time.perf_counter()
        max_rows, timeout_ms = limits(ds)
        messages = self.generator.start(ctx, adapter.dialect_name, ds.instructions, question, usable(ctx, adapter.sqlglot_dialect, history))
        key = self.generator.cache_key(tenant_id, ds.id, messages, llm_config_id(ds.settings))
        result: dict = {"question": question, "status": "failed", "attempts": [], "model": llm_config_id(ds.settings)}

        for attempt in range(1, config.SQL_MAX_ATTEMPTS + 1):
            step: dict = {"attempt": attempt}
            raw = ""
            try:
                hit = self.generator.cached(key) if attempt == 1 and not fresh else None
                raw, out = hit or self.generator.ask(tenant_id, messages, llm_config_id(ds.settings))
                if out.get("clarification"):
                    result.update(status="clarification_needed", clarification=out["clarification"])
                    self.generator.remember(key, raw, out)
                    break
                step["generatedSql"] = out["sql"]
                safe = (sql_guard.validate(out["sql"], ctx.allowed, ctx.default_schema, max_rows, adapter.sqlglot_dialect)
                        if adapter.sqlglot_dialect else mongo_guard(out["sql"], ctx.allowed, ctx.default_schema))
                query = checked(ctx, adapter, safe)
                result.update(sql=safe, explanation=out.get("explanation", ""), assumptions=out.get("assumptions", []),
                              chart=out.get("chart"))
                if execute:
                    result.update(query.cover(run_capped(adapter, query.run, max_rows, timeout_ms)))
                    result["assumptions"] = [*(result["assumptions"] or []), *query.said(result)]
                    result.update(used_schemas(ctx, adapter, [safe]), **explained(ctx, adapter, question, safe, out.get("terms")))
                    result["status"] = "ok"
                else:
                    adapter.explain(query.run)
                    result["status"] = "generated"
                result["attempts"].append(step)
                self.generator.remember(key, raw, out)
                break
            except ConnectionFailed:
                raise  # not the query's fault: rewriting it cannot help
            except (LLMOutputError, sql_guard.UnsafeSQL, ConnectorError, Exception) as e:  # DB errors vary by driver
                if provider_error(e):
                    raise
                raw = raw or getattr(e, "raw", "")
                err = told(e, ctx, raw)
                step["error"] = f"{type(e).__name__}: {err}"
                result["attempts"].append(step)
                self.generator.feed_back(messages, raw, err)
        else:
            result["error"] = result["attempts"][-1].get("error") if result["attempts"] else "no attempts"

        if result["status"] == "ok" and summarize:
            try:
                result["answer"], result["followUps"] = self.generator.summarize(tenant_id, question, result,
                                                                                    llm_config_id(ds.settings), ds.currency)
            except Exception as e:  # the summary is a nicety
                logger.warning("summary failed: %s", e)
        result["elapsedMs"] = round((time.perf_counter() - t0) * 1000)
        return result
