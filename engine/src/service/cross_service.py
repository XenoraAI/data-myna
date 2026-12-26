"""One question over two or three data sources.

    the AI plans      one read-only query for each source, which columns match, and a query that joins the results
    the person        confirms columns that were never matched before; the app remembers them for that pair
    each source       its own guard, chosen tables, time limit and login, exactly as for a question on it alone
    adapters/joined   the rows meet in memory, on this computer, and are gone when the question is answered

The AI sees what it sees for one source: table descriptions, and the first rows of the final result."""
import datetime
import json
import re
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from adapters.joined import Joined
from adapters.mongo import guard as mongo_guard
from common import cancel, config
from common.logger import get_logger
from domain.errors import ConnectionFailed, ConnectorError, NotFound
from domain.models import DataSource, SemanticContext
from domain.ports import DatabaseAdapter
from llm import consent
from llm.client import LLMOutputError, provider_error
from llm.prompts import CROSS_SOURCE, CROSS_SYSTEM, MONGO_RULES, TERMS_USED, TOP_N, date_ranges
from repository import db, match_repo
from security import sql_guard
from security.personal import CLEAN, MASK, Checked, Personal, level
from semantic import catalog, terms
from service.sql_query_service import EVERY, SqlQueryService, checked, fits, limits, may_send, run_capped, told, used_schemas

logger = get_logger(__name__)
MAX_CHARS = 200_000_000  # ponytail: measured after a source was read; count while reading if someone runs out of memory
FEW = 0.5  # a match below this share, seen from either side, is worth a warning


def row_cap() -> int:
    return int(db.preference("sourceRows") or 100_000)


@dataclass
class Source:
    ds: DataSource
    adapter: DatabaseAdapter
    ctx: SemanticContext
    table: str  # its name in the plan and in the join

    @property
    def columns(self) -> dict[str, bool]:
        """{"customers.email": personal}: what the AI may see, and so what can be matched."""
        return {f"{t}.{c}": bool(level(s)) for t, spec in self.ctx.catalog["tables"].items()
                for c, s in catalog.visible_columns(spec or {}).items()}

    def end(self, column: str) -> dict:
        return {"source": self.ds.id, "name": self.ds.name, "column": column}


@dataclass
class Link:
    left: Source
    left_column: str
    left_key: str
    right: Source
    right_column: str
    right_key: str

    @property
    def ends(self) -> frozenset:
        return frozenset({(self.left.ds.id, self.left_column), (self.right.ds.id, self.right_column)})


def _plan_fits(plan: str | None, sources: list[Source]) -> bool:
    """Whether an earlier plan uses only what questions use now."""
    try:
        queries = json.loads(plan)["queries"] if plan else {}
        return all(fits(s.ctx, s.adapter.sqlglot_dialect, queries[s.table]) for s in sources if s.table in queries)
    except (ValueError, KeyError, TypeError):
        return False


@contextmanager
def _naming(ds: DataSource):
    """With several sources, an error must say which one."""
    try:
        yield
    except cancel.Cancelled:
        raise
    except ConnectionFailed as e:
        raise ConnectionFailed(e.code, f"{ds.name}: {e.message}", " ".join(filter(None, [
            e.hint, "There is no answer, because it would come from the other data alone."]))) from e


class CrossService:
    def __init__(self, queries: SqlQueryService):
        self.queries, self.generator = queries, queries.generator

    # ── matches that the person confirmed ─────────────────────────────────

    def matches(self, tenant_id: str, ds_id: str) -> list[dict]:
        return match_repo.list_(ds_id)

    def confirm(self, tenant_id: str, left: tuple[str, str], right: tuple[str, str]) -> None:
        if left[0] == right[0]:
            raise ConnectorError("BAD_MATCH", "Match a column of one source with a column of another.")
        for ds_id, column in (left, right):
            if column not in self._source(tenant_id, ds_id, set(), EVERY).columns:
                raise ConnectorError("BAD_MATCH", f"There is no column {column} in the selected tables.")
        match_repo.add(left, right)

    def _source(self, tenant_id: str, ds_id: str, taken: set[str], schemas=None) -> Source:
        try:
            ds, adapter = self.queries.ready(tenant_id, ds_id)
        except NotFound as e:
            raise ConnectorError("SOURCE_GONE", "One of these data sources was removed.", "Start a new question.") from e
        with _naming(ds), self.queries.watch(ds):
            try:
                ctx = self.queries.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds_id}", schemas)
            except ConnectorError as e:
                raise ConnectorError(e.code, f"{ds.name}: {e.message}", e.hint) from e if e.code in ("NO_TABLES", "CHOOSE_SCHEMAS") else e
        name = re.sub(r"[^a-z0-9]+", "_", ds.name.lower()).strip("_")[:30] or "source"
        name = f"s_{name}_rows" if name[0].isdigit() else f"{name}_rows"  # never a reserved word
        while name in taken:
            name += "_2"
        taken.add(name)
        return Source(ds, adapter, ctx, name)

    # ── the question ──────────────────────────────────────────────────────

    def query(self, tenant_id: str, ids: list[str], question: str, history: list[dict] | None = None, user: str | None = None,
              send_to: dict | None = None, schemas: dict[str, list[str]] | None = None) -> dict:
        if not 2 <= len(ids) <= 3 or len(set(ids)) < len(ids):
            raise ConnectorError("BAD_SOURCES", "Choose two or three different data sources.")
        t0, taken = time.perf_counter(), set()
        sources = [self._source(tenant_id, i, taken, (schemas or {}).get(i)) for i in ids]
        there = {(s.ds.id, c) for s in sources for c in s.columns}
        known = {m for m in match_repo.ends(ids) if m <= there}  # the others wait for a table that is not there now
        model, ask = consent.choose([s.ds for s in sources], send_to)
        if ask:  # nothing was sent
            return {"question": question, "status": "model_needed", "attempts": [], **ask}
        history = history or []
        for s in sources:
            history = may_send(s.ctx, history)
        history = [t if _plan_fits(t.get("sql"), sources) else {**t, "sql": None} for t in history]
        messages = self._start(sources, known, question, history)
        fetched: dict[tuple[str, str], dict] = {}  # a repaired plan does not read the same rows again
        result: dict = {"question": question, "status": "failed", "attempts": [], "model": model}
        advised = False
        for attempt in range(1, config.SQL_MAX_ATTEMPTS + 1):
            step: dict = {"attempt": attempt}
            result["attempts"].append(step)
            raw = ""
            try:
                raw, out = self.generator.ask(tenant_id, messages, model)
                if out.get("clarification"):
                    result.update(status="clarification_needed", clarification=str(out["clarification"]))
                    break
                queries, links = self._plan(out, sources)
                new = [x for x in links if x.ends not in known]
                if new:  # nothing has run yet
                    result.update(status="match_needed", matches=[{"left": x.left.end(x.left_column), "right": x.right.end(x.right_column)} for x in new],
                                  columnsOf={s.ds.id: list(s.columns) for s in sources})
                    break
                done, advice = self._run(queries, links, out["sql"], fetched)
                if any(a for a, _ in advice) and not advised and attempt < config.SQL_MAX_ATTEMPTS:
                    advised = True
                    raise ConnectorError("ADVICE", " ".join(a for a, _ in advice if a))
                result.update(status="ok", explanation=out.get("explanation", ""), assumptions=[*(out.get("assumptions") or []), *done.pop("said")], chart=out.get("chart"),
                              plan=json.dumps({k: out.get(k) for k in ("queries", "matches", "sql")}), warnings=[w for _, w in advice], **done)
                result["terms"] = [t for s in sources if s.table in queries for t in terms.used(s.ctx.catalog, out.get("terms"), str(queries[s.table]))]
                break
            except ConnectionFailed:
                raise  # no other query can help
            except Exception as e:  # DB errors vary by driver
                if provider_error(e):
                    raise
                raw = raw or getattr(e, "raw", "")
                err = told(e, None, raw)
                step["error"] = err if isinstance(e, (ConnectorError, LLMOutputError)) else f"{type(e).__name__}: {err}"
                self.generator.feed_back(messages, raw, err)
        else:
            result["error"] = step["error"]
        if result["status"] == "ok":
            self._finish(tenant_id, sources, question, result, model, user)
        result["elapsedMs"] = round((time.perf_counter() - t0) * 1000)
        return result

    def _start(self, sources: list[Source], known: set[frozenset], question: str, history: list[dict]) -> list[dict]:
        name = {s.ds.id: s.table for s in sources}
        matches = "\n".join("- " + " = ".join(f"{name[i]}: {c}" for i, c in sorted(m)) for m in sorted(known, key=sorted)) or "(none yet)"
        today = datetime.date.today()
        messages = [{"role": "system", "content": CROSS_SYSTEM.format(
            today=today.isoformat(), periods=date_ranges(today), names=", ".join(name.values()), matches=matches,
            sources="\n\n".join(CROSS_SOURCE.format(
                name=s.table, title=s.ds.name, dialect=s.adapter.dialect_name, currency=s.ds.currency,
                rules=f"Limit rows with {TOP_N.get(s.adapter.dialect_name, 'LIMIT')}." if s.adapter.sqlglot_dialect else MONGO_RULES,
                instructions=s.ds.instructions or "(none)", glossary=(s.ctx.glossary_text or "(none)") + (TERMS_USED if s.ctx.catalog.get("metrics") else ""), schema=s.ctx.schema_text) for s in sources))}]
        for t in history[-6:]:
            messages += [{"role": "user", "content": t.get("question", "")},
                         {"role": "assistant", "content": t.get("sql") or t.get("clarification") or "n/a"}]
        return [*messages, {"role": "user", "content": question}]

    @staticmethod
    def _plan(out: dict, sources: list[Source]) -> tuple[list[tuple[Source, object]], list[Link]]:
        """The plan, if every name in it is real."""
        by_name, asked = {s.table: s for s in sources}, out.get("queries")
        if not isinstance(asked, dict) or not asked or not set(asked) <= set(by_name) or not isinstance(out["sql"], str):
            raise LLMOutputError(f'"queries" needs a query for one or more of: {", ".join(by_name)}. "sql" is the final query, as text.')
        links = []
        for m in out.get("matches") or []:
            try:
                link = Link(by_name[m["left"]], m["left_column"], str(m["left_key"]), by_name[m["right"]], m["right_column"], str(m["right_key"]))
            except (KeyError, TypeError) as e:
                raise LLMOutputError("Every match needs left, left_column, left_key, right, right_column and right_key.") from e
            for s, c in ((link.left, link.left_column), (link.right, link.right_column)):
                if s.table not in asked or c not in s.columns:
                    raise LLMOutputError(f"Match on a column of a query you wrote, as table.column from the schema. {s.table} has no {c}.")
                if not re.search(rf"(?<!\w){re.escape(c.split('.', 1)[-1].split('.')[-1])}(?!\w)", str(asked[s.table]), re.I):
                    raise LLMOutputError(f"The query of {s.table} does not use {c}, which you match on.")
            if link.left is link.right:
                raise LLMOutputError("A match joins two different sources.")
            links.append(link)
        return [(s, asked[s.table]) for s in sources if s.table in asked], links

    def _run(self, queries: list[tuple[Source, object]], links: list[Link], final: str, fetched: dict) -> tuple[dict, list[tuple[str, str]]]:
        """Reads each source, joins, and measures the join. Also returns [(what the AI should change, the warning if it does not)]."""
        advice: list[tuple[str, str]] = []
        safe = sql_guard.validate(final, {f"main.{s.table}" for s, _ in queries}, "main", config.SQL_MAX_ROWS, "duckdb")
        tree = sqlglot.parse_one(safe, read="duckdb")
        used = {i.name.lower() for i in tree.find_all(exp.Identifier)}
        if unused := [n for n in range(1, len(links) + 1) if f"match_{n}" not in used]:
            raise ConnectorError("NO_MATCH", f"The final query must join on match_{unused[0]}.")
        ready = [(s, *self._guard(s, q)) for s, q in queries]  # all of them, before the first one runs
        parts, size = [], 0
        for s, sql, query in ready:
            res = fetched.get((s.ds.id, sql))
            if res is None:
                cancel.check()
                with _naming(s.ds), self.queries.watch(s.ds):
                    res = fetched[s.ds.id, sql] = s.adapter.run_readonly(query.run, self._cap(s), limits(s.ds)[1])
                    res["personal"] = {c.lower() for c, bad in zip(res["columns"], query.flags(res["columns"])) if bad}
                self.queries.answered(s.ds)
            size += sum(len(v) if isinstance(v, str) else 8 for r in res["rows"] for v in r)
            if size > MAX_CHARS:
                raise ConnectorError("TOO_MUCH_DATA", "These rows are too large to join. Group more in each source and select fewer columns.")
            parts.append((s, sql, res))
            if res["truncated"]:
                n = f"{res['rowCount']:,}"
                advice.append((f"{s.table} has more than {n} rows and was cut. Filter or group more in its own query.",
                               f"{s.ds.name} was cut at {n} rows, so totals may be incomplete. Ask about a shorter period or a smaller group."))
        found = {s.table: res["personal"] for s, _, res in parts}
        # A match column that is personal on one side is a hash on both, or they could not match.
        personal = {f"match_{n}" for n, x in enumerate(links, 1) if x.left.columns[x.left_column] or x.right.columns[x.right_column]
                    or x.left_key.lower() in found[x.left.table] or x.right_key.lower() in found[x.right.table]}
        tables: dict[str, dict[str, int]] = {}
        with closing(Joined()) as joined:
            for s, _, res in parts:
                keys = {f"match_{n}": x.left_key if x.left is s else x.right_key for n, x in enumerate(links, 1) if s in (x.left, x.right)}
                joined.load(s.table, res["columns"], res["rows"], {m: (c, m in personal) for m, c in keys.items()}, res["personal"])
                own = {c: MASK if c.lower() in res["personal"] else CLEAN for c in res["columns"]}
                tables[f"main.{s.table}"] = {**own, **{m: MASK if m in personal else CLEAN for m in keys}}
            matched = self._measure(joined, parts, links, advice, bool(tree.find(exp.Join)))
            last = Personal(tables, "main").check(safe, "duckdb")
            rows = last.cover(run_capped(joined, last.run, config.SQL_MAX_ROWS, config.SQL_TIMEOUT_MS))
        return {"sql": safe, **rows, "said": last.said(rows), "matched": matched, "sources": [
            {"id": s.ds.id, "name": s.ds.name, "table": s.table, "sql": sql, "rowCount": r["rowCount"], "elapsedMs": r["elapsedMs"], "cut": r["truncated"], **used_schemas(s.ctx, s.adapter, [sql])}
            for s, sql, r in parts]}, advice

    @staticmethod
    def _measure(joined: Joined, parts: list, links: list[Link], advice: list, joins: bool) -> list[dict]:
        pairs: dict[tuple[str, str], list[tuple[str, Link]]] = {}
        for n, x in enumerate(links, 1):
            a, b = sorted((x.left, x.right), key=lambda s: s.table)
            pairs.setdefault((a.table, b.table), []).append((f"match_{n}", x))
        out, group = [], {s.table: s.table for s, _, _ in parts}
        for (a, b), on in pairs.items():
            m = joined.matched(a, b, [n for n, _ in on])
            ends = [[(x.left, x.left_column), (x.right, x.right_column)][:: 1 if x.left.table == a else -1] for _, x in on]
            left, right = ({"source": e[i][0].ds.id, "name": e[i][0].ds.name, "columns": [y[i][1] for y in ends]} for i in (0, 1) for e in ends[:1])
            out.append({"left": {**left, "total": m["left"]}, "right": {**right, "total": m["right"]}, "found": m["found"]})
            pair = f"{left['name']} and {right['name']}"
            if m["repeated"]:
                advice.append((f"{a} and {b} both have several rows for one match, so the join counts rows more than once. Group at least one of them by its match columns.",
                               f"{pair} both have several rows for the same match, so totals may be counted more than once."))
            best = max(m["found"] / (m["left"] or 1), m["found"] / (m["right"] or 1))
            if m["left"] and m["right"] and not m["found"]:
                advice.append((f"No match between {a} and {b}. Write the match column in the same form in both queries, such as dates as 'YYYY-MM'.",
                               f"Nothing in {pair} matched. The columns may hold different things."))
            elif 0 < best < FEW:
                advice.append(("", f"Few values matched: {m['found']:,} of {m['left']:,} in {left['name']} and {m['found']:,} of {m['right']:,} in {right['name']}."))
            old, new = group[a], group[b]
            group = {t: new if g == old else g for t, g in group.items()}
        many = {group[s.table] for s, _, r in parts if r["rowCount"] > 1}
        if joins and len(many) > 1:
            advice.append(("The final query joins sources that have no match between them, which multiplies rows. Add the match, or combine them with UNION ALL.",
                           "Some of these sources were combined without a match, so totals may be counted more than once."))
        return out

    def _cap(self, s: Source) -> int:
        own = (s.ds.settings.get("guardrails") or {}).get("maxRows")
        return min(int(own), row_cap()) if own else row_cap()

    def _guard(self, s: Source, query) -> tuple[str, Checked]:
        """(the query as it is shown, what to run)"""
        if not s.adapter.sqlglot_dialect:
            safe = mongo_guard(query, s.ctx.allowed, s.ctx.default_schema)
        else:
            cap, dialect = self._cap(s), s.adapter.sqlglot_dialect
            safe = sql_guard.one_more(sql_guard.validate(str(query), s.ctx.allowed, s.ctx.default_schema, cap, dialect), cap, dialect)
        return safe, checked(s.ctx, s.adapter, safe)

    def _finish(self, tenant_id: str, sources: list[Source], question: str, result: dict, model: str | None, user: str | None) -> None:
        by_id = {s.ds.id: s.ds for s in sources}
        for p in result["sources"]:
            self.queries.repo.log_query(tenant_id, p["id"], user, question, p["sql"], "ok", p["rowCount"], p["elapsedMs"])
        money = {by_id[p["id"]].name: by_id[p["id"]].currency for p in result["sources"]}
        currency = " and ".join(sorted(set(money.values())))
        result["currency"] = currency if len(set(money.values())) == 1 else None
        if not result["currency"]:
            currency = ", ".join(f"{c} for amounts from {n}" for n, c in money.items())
            result["warnings"].append(f"Amounts are in different currencies ({currency}). Nothing was converted.")
        limits = "".join(f"\nTell the reader: {w}" for w in result["warnings"])
        try:
            result["answer"], result["followUps"] = self.generator.summarize(tenant_id, question + limits, result, model, currency)
        except Exception as e:  # the summary is a nicety
            logger.warning("summary failed: %s", type(e).__name__)
