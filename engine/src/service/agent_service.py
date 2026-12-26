"""Investigate mode (agentic) and Predict.

For questions one query can't answer: why / root cause, misspelled names, multi-step comparisons, and
any prediction. The model chooses tools; code owns every guardrail:
  - run_sql and forecast go through the same sql_guard + read-only transaction + timeout as quick mode
  - find_values fuzzy-matches stored text values (columns that a person marked excluded)
  - AGENT_MAX_STEPS caps tool calls; rows shown to the model are capped at AGENT_TOOL_ROWS
  - the final SQL is one the agent actually ran, so the table/chart match the answer
  - forecast: statistics in code (forecast/forecaster.py); the model only explains the numbers
Returns the quick-mode result shape plus `mode`, `steps` (one per tool call) and `forecasts`."""
import datetime
import difflib
import json
import re
import time

from common import config
from common.logger import get_logger
from domain.errors import ConnectionFailed, ConnectorError
from domain.models import DataSource, SemanticContext
from domain.ports import DatabaseAdapter
from forecast import mongo_month
from llm.client import LlmClient, llm_config_id, provider_error
from llm.prompts import AGENT_MONGO, AGENT_SQL, AGENT_SYSTEM, CUT, PERIOD_HINT, date_ranges
from llm.sql_generator import split_follow_ups
from security.personal import level
from semantic import catalog
from service.sql_query_service import NO_TABLES, WHERE, SqlQueryService, checked, choose_model, explained, guarded, run_capped, told, usable, used_schemas

logger = get_logger(__name__)

AGENT_MAX_STEPS = config.AGENT_MAX_STEPS
AGENT_TOOL_ROWS = 30
CELL_CHARS = 200  # long text values are cut before they reach the model (less room for injected text)
VALUE_COLUMNS, VALUES_PER_COLUMN = 25, 300
VALUES_TTL = 600  # seconds, same as the schema cache


def _fn(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": props, "required": required, "additionalProperties": False}}}


_S = {"type": "string"}
TOOLS = [
    _fn("find_values", "Search stored text values (names, cities, statuses, products...) across the tables, "
        "tolerant of misspelling and spacing. Use it before filtering on any name the user typed.",
        {"text": _S}, ["text"]),
    _fn("run_sql", "Run one read-only SELECT. Returns columns, the first rows and the row count.",
        {"sql": _S, "purpose": {**_S, "description": "What this query checks, in a few words"}}, ["sql", "purpose"]),
    _fn("forecast", "Forecast a monthly series with a statistical model (code does the maths). Use it for ANY "
        "prediction: next month, upcoming months, projected demand or revenue. `sql` must return exactly two "
        "columns, the month as a 'YYYY-MM' string AS period and one numeric measure, one row per month. "
        "Returns forecast points with an 80% range, the method, its usual error on past months and a grade.",
        {"sql": _S, "horizon": {"type": "integer", "description": "How many months to forecast after the last complete one, 1-24"},
         "kind": {**_S, "enum": ["total", "average", "percent"], "description": "total: sums and counts, a month without rows is 0. "
                  "average: averages, prices, ratings, stock levels. percent: rates from 0 to 100"},
         "measure": {**_S, "description": "What is forecast, e.g. 'orders' or 'net revenue'"}},
        ["sql", "horizon", "measure", "kind"]),
    _fn("final_answer", "Finish. Answer from query results only. `sql` must be a query you already ran whose rows "
        "best support the answer (it is shown to the user as a table/chart).",
        {"answer": {**_S, "description": "Headline, 2-4 '- ' lines, optional 'Note: ', last line 'Next: a | b'"},
         "sql": _S, "assumptions": {"type": "array", "items": _S},
         "terms": {"type": "array", "items": _S, "description": "Names of the business glossary's metrics and words that your queries used"},
         "chart": {**_S, "description": "Optional: line, area, bar, stacked, grouped, donut, heatmap, scatter, pareto"}},
        ["answer", "sql", "assumptions"]),
    _fn("ask_user", "Stop and ask the user a clarifying question, only when the data cannot settle the ambiguity.",
        {"question": _S}, ["question"]),
]

_QUERY = {**_S, "description": 'The query as JSON text: {"collection": "...", "pipeline": [...]}'}


def _for_mongo(tool: dict) -> dict:
    f = tool["function"]
    p = f["parameters"]
    more = {} if f["name"] != "forecast" else {
        "date_field": {**_S, "description": 'The date to group by, as a path at the place of "@month" in the pipeline, for example "placed_at" or "order.date"'},
        "date_collection": {**_S, "description": "Only when $lookup brought the date in: the collection that it is stored in"},
        "date_stored_as": {**_S, "description": "Only with date_collection: the path of the date there"},
        "day_first": {"type": "boolean", "description": "For dates such as 03/04/2026. Only when the user, the instructions or a description says which part is the day"},
        "timezone": {**_S, "description": "Only when the instructions name one, for example Asia/Kolkata. Otherwise UTC"},
        "counts_list_entries": {"type": "boolean", "description": "true only when the entries of a list are what is counted, not the documents"}}
    text = (f["description"].replace("one read-only SELECT", "one read-only aggregation")
            .replace("the month as a 'YYYY-MM' string AS period and one numeric measure", "the month (\"@month\") and one numeric measure"))
    return {"type": "function", "function": {**f, "description": text, "parameters": {
        **p, "properties": {**p["properties"], **({"sql": _QUERY} if "sql" in p["properties"] else {}), **more}}}}


MONGO_TOOLS = [_for_mongo(t) for t in TOOLS if t["function"]["name"] != "find_values"]


def _key(query, dialect: str) -> str:
    """The same query, however the model writes its JSON."""
    if dialect:
        return query.strip()
    try:
        return json.dumps(json.loads(query) if isinstance(query, str) else query, sort_keys=True)
    except ValueError:
        return str(query)


# Prediction questions need the forecast tool, which only Investigate has. "pred\w*" also catches typos.
# Strong: clearly about a future period. Weak: "predicted"/"projected" also name stored or past figures,
# so a past or plan word vetoes them. ponytail: keyword router; a small classifier if it misroutes.
_FORECAST_STRONG = re.compile(r"\b(forecast\w*|upcoming|coming (months?|quarters?|weeks?|years?)|"
                              r"next (\d+ |few |two |three |six |twelve )?(months?|quarters?|years?|weeks?|days)|"
                              r"how (much|many)\b.*\bwill\b|"
                              r"will\b.*\b(be|sell|earn|make|reach|grow|rise|increase|fall|drop|decrease|decline|leave|churn))\b", re.I)
_FORECAST_WEAK = re.compile(r"\b(pred\w*|projected|projection)\b", re.I)
_PAST = re.compile(r"\b(last|previous|past|ago|actual\w*|accuracy|plan|target|budget)\b", re.I)


def needs_forecast(question: str) -> bool:
    if _FORECAST_STRONG.search(question):
        return True
    return bool(_FORECAST_WEAK.search(question)) and not _PAST.search(question)


def escalated(result: dict) -> dict:
    """Says why a question in Quick took several steps."""
    if not result.get("escalated"):  # set when it was answered in Quick after all: the model has no tools
        result["escalated"] = {"reason": "This asks for a prediction, so it was forecast from the past months." if result.get("forecasts")
                               else "This asks about the future, so it was looked into in several steps."}
    return result


_NUMBER = re.compile(r"(?<![\w.,-])(\d(?:[\d,]*\d)?(?:\.\d+)?)\s?(k|thousand|m|mn|million|bn|billion|l|lakhs?|cr|crores?)?(?![\w%-]|[.,]\d| ?%| percent)", re.I)
_TIMES = {"k": 1e3, "t": 1e3, "m": 1e6, "b": 1e9, "l": 1e5, "c": 1e7}


def not_found(answer: str, forecasts: list[dict], ran: dict[str, dict]) -> list[str]:
    """The figures of an answer about a forecast that neither the forecast nor a query returned. Small numbers, years and
    percentages are left alone: they count things, or were worked out from the others."""
    known = {abs(float(v)) for r in ran.values() for row in r["rows"] for v in row if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v))}
    for f in forecasts:
        known |= {abs(h["value"]) for h in f["history"]}
        past = [h["value"] for h in f["history"]]
        for k in ("value", "lo", "hi"):
            points = [p[k] for p in f["forecast"]]
            known |= {abs(sum(points[i:j])) for i in range(len(points)) for j in range(i + 1, len(points) + 1)}
        points = [p["value"] for p in f["forecast"]]
        known |= {sum(points) / len(points), *(abs(p - v) for p in points for v in (past[-1], *past[-12:]))}
        known |= {sum(past[-n:]) / d for n in (3, 6, 12) for d in (1, n)}
    out = []
    for m in _NUMBER.finditer(answer):
        digits, unit = m[1].replace(",", ""), (m[2] or "").lower()
        n = float(digits) * _TIMES.get(unit[:1], 1)
        if n <= 100 or (not unit and "," not in m[1] and 1900 <= n <= 2100):
            continue
        # Rounded as far as it is written: 1.2M covers 1.15M to 1.25M, 12,000 covers 11,500 to 12,500
        last = 10 ** -len(digits.partition(".")[2]) if "." in digits else 10 ** (len(digits) - len(digits.rstrip("0")))
        room = max(last * _TIMES.get(unit[:1], 1) / 2, n * 0.01) * 1.01
        if not any(abs(n - k) <= room for k in known):
            out.append(m[0].strip())
    return list(dict.fromkeys(out))


def _clip(rows: list[list]) -> list[list]:
    return [[v[:CELL_CHARS] + "..." if isinstance(v, str) and len(v) > CELL_CHARS else v for v in r] for r in rows]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


class AgentService:
    def __init__(self, queries: SqlQueryService, llm: LlmClient):
        self.queries, self.llm = queries, llm
        # (tenant, source) -> (expires, yaml hash, [(col, vals)]): one entry per source
        self._values: dict[tuple, tuple[float, int, list[tuple[str, list[str]]]]] = {}

    # ── routing ───────────────────────────────────────────────────────────

    def answer(self, tenant_id: str, ds_id: str, question: str, history: list[dict] | None = None,
               mode: str = "auto", user: str | None = None) -> dict:
        """quick: one query. agent: investigate. auto: quick, unless the question asks for a prediction."""
        if mode == "agent":
            return self.investigate(tenant_id, ds_id, question, history, user)
        if mode == "auto" and needs_forecast(question):
            return escalated(self.investigate(tenant_id, ds_id, question, history, user))
        return self.queries.query(tenant_id, ds_id, question, history, user=user)

    def investigate(self, tenant_id: str, ds_id: str, question: str, history: list[dict] | None = None,
                    user: str | None = None) -> dict:
        for ev in self.investigate_stream(tenant_id, ds_id, question, history, user):
            if ev["type"] == "result":
                return ev["result"]
        raise RuntimeError("agent stream ended without a result")

    # ── the loop ──────────────────────────────────────────────────────────

    def _open(self, tenant_id: str, ds: DataSource, question: str, schemas: list[str] | None = None) -> tuple[DatabaseAdapter, SemanticContext]:
        if ds.status in ("Paused", "Draft"):
            raise ConnectorError("NOT_READY", f"This data source is {ds.status.lower()}.")
        adapter = self.queries.get_connection(ds.connector, ds.connection)
        if not adapter.sqlglot_dialect and not needs_forecast(question):
            raise ConnectorError("UNSUPPORTED", f"Investigate doesn't work with {adapter.dialect_name} yet.", "Quick answers questions and makes predictions.")
        if not ds.semantic_yaml:
            raise ConnectorError("NO_TABLES", NO_TABLES, WHERE)
        return adapter, self.queries.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds.id}", schemas)

    def investigate_stream(self, tenant_id: str, ds_id: str, question: str, history: list[dict] | None = None,
                           user: str | None = None, send_to: dict | None = None, schemas: list[str] | None = None):
        """Yields {"type": "step", "step": {...}} after each tool call, then {"type": "result", "result": {...}}."""
        ds = self.queries.get_database(tenant_id, ds_id)
        if ask := choose_model(ds, question, send_to):
            yield {"type": "result", "result": ask}
            return
        with self.queries.watch(ds):
            yield from self._investigate(tenant_id, ds, question, history, user, send_to, schemas)

    def _investigate(self, tenant_id: str, ds: DataSource, question: str, history: list[dict] | None, user: str | None,
                     send_to: dict | None, schemas: list[str] | None = None):
        ds_id = ds.id
        adapter, ctx = self._open(tenant_id, ds, question, schemas)
        dialect = adapter.sqlglot_dialect
        guard = ds.settings.get("guardrails") or {}
        max_rows = min(int(guard.get("maxRows") or config.SQL_MAX_ROWS), config.SQL_MAX_ROWS)
        timeout_ms = min(int(guard.get("timeoutSec") or 60) * 1000, config.SQL_TIMEOUT_MS)
        t0 = time.perf_counter()
        messages = [{"role": "system", "content": AGENT_SYSTEM.format(
            dialect=adapter.dialect_name, today=datetime.date.today().isoformat(),
            periods=date_ranges(datetime.date.today()),
            **(AGENT_MONGO if not dialect else {**AGENT_SQL, "month_rule": AGENT_SQL["month_rule"].format(period_hint=PERIOD_HINT.get(adapter.dialect_name, "the month as 'YYYY-MM'"))}),
            this_month=f"{datetime.date.today():%Y-%m}", instructions=ds.instructions, glossary=ctx.glossary_text or "(none)",
            schema=ctx.schema_text)}]
        for v in catalog.relevant_verified(ctx.catalog, question):
            messages += [{"role": "user", "content": v["question"]}, {"role": "assistant", "content": f"SQL used: {v['sql']}"}]
        for t in usable(ctx, adapter.sqlglot_dialect, (history or [])[-6:]):
            reply = f"SQL used: {t['sql']}" if t.get("sql") else (t.get("clarification") or "n/a")
            messages += [{"role": "user", "content": t.get("question", "")}, {"role": "assistant", "content": reply}]
        messages.append({"role": "user", "content": question})

        result: dict = {"question": question, "mode": "agent", "status": "failed", "steps": [], "attempts": [], "model": llm_config_id(ds.settings)}
        ran: dict[str, dict] = {}  # SQL text -> result, so final_answer reuses rows instead of re-querying
        notes: dict[str, list[str]] = {}  # SQL -> what to tell the person about covered values
        forecasts: list[dict] = []
        why_not = ""  # why the last forecast could not be made
        asked_again: set[str] = set()  # what final_answer was sent back for: once each
        final = None
        last_ok: list[str] = []  # SQL of successful queries, newest last (fallback answer at the step limit)

        def run_sql(sql, key: str | None = None) -> dict:
            """key: what the model wrote, when that is not quite what runs."""
            if not dialect and f'"{mongo_month.TOKEN}"' in _key(sql, dialect):
                raise ValueError(f'"{mongo_month.TOKEN}" works only in forecast.')
            safe = guarded(sql, ctx.allowed, ctx.default_schema, dialect, max_rows)
            query = checked(ctx, adapter, safe)
            res = query.cover(run_capped(adapter, query.run, max_rows, timeout_ms))
            ran[key or _key(sql, dialect)] = ran[safe] = {"sql": safe, **res}
            notes[safe] = query.said(res)
            last_ok.append(safe)
            return {"columns": res["columns"], "rows": _clip(res["rows"][:AGENT_TOOL_ROWS]),
                    "row_count": res["rowCount"], "truncated": res["truncated"],
                    **({"note": CUT.format(n=max_rows)} if res["truncated"] else
                       {"note": f"only the first {AGENT_TOOL_ROWS} rows shown"} if res["rowCount"] > AGENT_TOOL_ROWS else {})}

        def look(query: dict) -> list[dict]:
            """A query of our own, checked like one of the AI."""
            checked_query = checked(ctx, adapter, guarded(query, ctx.allowed, ctx.default_schema, dialect))
            res = checked_query.cover(run_capped(adapter, checked_query.run, 100, timeout_ms))
            return [dict(zip(res["columns"], r)) for r in res["rows"]]

        for _turn in range(AGENT_MAX_STEPS + 4):  # +4: room for the nudges below
            assistant, calls = self.llm.chat_tools(tenant_id, messages, TOOLS if dialect else MONGO_TOOLS, llm_config_id=llm_config_id(ds.settings))
            messages.append(assistant)
            if not calls:
                messages.append({"role": "user", "content": "Use a tool. To finish, call final_answer (or ask_user)."})
                continue
            for call in calls:
                name, args = call["name"], call["args"]
                step: dict = {"tool": name, "input": args}
                out: object
                try:
                    if "_error" in args:
                        raise ValueError(args["_error"])
                    if len(result["steps"]) >= AGENT_MAX_STEPS and name not in ("final_answer", "ask_user"):
                        raise ValueError("Step budget used up. Call final_answer now with what you have.")
                    if name == "find_values":
                        out = self._find_values(tenant_id, ds_id, ds, adapter, ctx, args["text"])
                        step["summary"] = "; ".join(f"{h['column']}: {', '.join(h['values'])}" for h in out) or "no matches"
                    elif name == "run_sql":
                        out = run_sql(args["sql"])
                        step.update(sql=ran[_key(args["sql"], dialect)]["sql"], row_count=out["row_count"],
                                    summary=args.get("purpose", ""))
                    elif name == "forecast":
                        from forecast.forecaster import ForecastError, forecast  # loads pandas: only when a question needs it
                        said: list[str] = []
                        if dialect:
                            run_sql(args["sql"])
                        else:
                            query, said = mongo_month.prepare(args, look)
                            run_sql(query, _key(args["sql"], dialect))
                        full = ran[_key(args["sql"], dialect)]
                        if not dialect:
                            _month_first(full)
                        if full["truncated"]:
                            raise ForecastError(CUT.format(n=max_rows))
                        if len(full["columns"]) != 2:
                            raise ForecastError(f"sql must return 2 columns (period, value), got {full['columns']}")
                        kind = args.get("kind") or "total"
                        if kind == "total" and _AVERAGES.search(full["sql"]):
                            kind = "average"  # 12 monthly averages are no yearly average, and a month without rows has none
                        fc = forecast([r[0] for r in full["rows"]], [_num(r[1]) for r in full["rows"]],
                                      int(args["horizon"]), _last_complete_month(), kind)
                        fc["notes"] += said
                        if (now := f"{datetime.date.today():%Y-%m}") in [p["period"] for p in fc["forecast"]] and not any(now in n for n in fc["notes"]):
                            fc["notes"].append(f"{now} is the month that is still running")
                        made = {"measure": args["measure"], "column": full["columns"][1], "sql": full["sql"], "kind": kind, **fc}
                        forecasts[:] = [f for f in forecasts if (f["sql"], f["measure"]) != (made["sql"], made["measure"])] + [made]
                        why_not = ""
                        out = {**{k: v for k, v in made.items() if k != "sql"}, "history": fc["history"][-36:]}
                        f0, f1 = fc["forecast"][0], fc["forecast"][-1]
                        step.update(sql=full["sql"], row_count=fc["history_months"], summary=(
                            f"{args['measure']}, {len(fc['forecast'])} months: {f0['period']} ≈ {f0['value']:,.0f}"
                            + (f" … {f1['period']} ≈ {f1['value']:,.0f}" if f1 is not f0 else "")
                            + f"; usual error on past months {fc['backtest_mape_pct']}%"))
                    elif name == "ask_user":
                        final = {"status": "clarification_needed", "clarification": args["question"]}
                        out = "ok"
                    elif name == "final_answer":
                        hit = ran.get(_key(args["sql"], dialect))
                        if hit is None and forecasts and mongo_month.TOKEN in str(args["sql"]):
                            hit = ran[forecasts[-1]["sql"]]  # the same query, not written quite the same
                        if hit is None:  # agent rewrote the SQL at the end: run it so the rows match
                            run_sql(args["sql"])
                            hit = ran[_key(args["sql"], dialect)]
                            if hit["truncated"]:  # the answer was written without knowing this
                                raise ValueError(CUT.format(n=max_rows) + " Then call final_answer again.")
                        answer, ups = split_follow_ups(args["answer"])
                        assumed = list(args.get("assumptions") or [])
                        if needs_forecast(question) and not forecasts:
                            if not why_not and "forecast" not in asked_again:
                                asked_again.add("forecast")
                                raise ValueError("No forecast was calculated. If the question asks for future numbers that are not stored in the data, "
                                                 "call forecast. If they are stored, or it cannot be predicted, call final_answer again.")
                            assumed.append(f"No forecast was calculated{': ' + why_not if why_not else ''}.")
                        if forecasts and (odd := not_found(answer, forecasts, ran)):
                            if "figures" not in asked_again:
                                asked_again.add("figures")
                                raise ValueError(f"These figures are in no result: {', '.join(odd)}. Correct them or leave them out, then call final_answer again.")
                            result["warnings"] = [f"The text names figures that were not calculated: {', '.join(odd)}. Go by the forecast below."]
                        final = {"status": "ok", "answer": answer, "followUps": ups,
                                 "assumptions": [*assumed, *notes[hit["sql"]]], "chart": args.get("chart"), **hit,
                                 **explained(ctx, adapter, question, hit["sql"], args.get("terms"))}
                        out = "ok"
                    else:
                        raise ValueError(f"Unknown tool {name}")
                except ConnectionFailed:
                    raise  # no other query can work either
                except Exception as e:  # DB errors vary by driver; the model sees the error and adapts
                    if provider_error(e):
                        raise
                    own = type(e) in (ValueError, KeyError)  # raised above, about the call itself
                    step["error"] = str(e) if own or type(e).__name__ == "ForecastError" else told(e, ctx, args.get("sql"))
                    if name == "forecast":
                        why_not = step["error"].rstrip(".")
                    out = {"error": f"{type(e).__name__}: {step['error']}"}
                if name not in ("final_answer", "ask_user"):
                    result["steps"].append(step)
                    yield {"type": "step", "step": step}
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": out if isinstance(out, str) else json.dumps(out, default=str)})
            if final:
                break
            if len(result["steps"]) >= AGENT_MAX_STEPS:
                messages.append({"role": "user", "content": "Step budget used up. Call final_answer now."})

        if final:
            result.update(final)
        elif last_ok:  # step limit hit: answer from the last query that worked rather than nothing
            hit = ran[forecasts[-1]["sql"] if forecasts else last_ok[-1]]
            result.update(status="ok", **hit, assumptions=[
                f"Stopped at the {AGENT_MAX_STEPS}-step limit; this answer uses the last query that ran.", *notes[last_ok[-1]]])
            try:
                if not forecasts:  # a summary would tell only of the past
                    result["answer"], result["followUps"] = self.queries.generator.summarize(tenant_id, question, hit,
                                                                                             llm_config_id(ds.settings), ds.currency)
            except Exception as e:  # the summary is a nicety
                logger.warning("fallback summary failed: %s", e)
        elif not result["steps"]:  # the model never used a tool (a small local model, say): quick mode
            logger.warning("investigate: no tool calls for %s; answering in quick mode", ds_id)
            quick = self.queries.query(tenant_id, ds_id, question, history, user=user, send_to=send_to, schemas=schemas)
            quick["escalated"] = {"reason": "This AI model cannot use tools, so this was answered in quick mode."}
            if needs_forecast(question):
                quick["warnings"] = ["No forecast was calculated: this AI model cannot use tools. Choose another model for predictions."]
            yield {"type": "result", "result": quick}
            return
        else:
            result["error"] = f"No answer within {AGENT_MAX_STEPS} steps"
        if last_ok:
            result.update(used_schemas(ctx, adapter, last_ok))
        if forecasts and result["status"] == "ok":
            result["forecasts"] = forecasts
        result["attempts"] = [{"attempt": 1}]  # failed queries live in steps
        result["elapsedMs"] = round((time.perf_counter() - t0) * 1000)
        if last_ok:
            self.queries.answered(ds)
        self.queries.repo.log_query(tenant_id, ds_id, user, question, result.get("sql"), result["status"],
                                    result.get("rowCount"), result["elapsedMs"])
        yield {"type": "result", "result": result}

    # ── tools ─────────────────────────────────────────────────────────────

    def _find_values(self, tenant_id: str, ds_id: str, ds: DataSource, adapter: DatabaseAdapter,
                     ctx: SemanticContext, text: str, limit: int = 5) -> list[dict]:
        """Fuzzy match against the most frequent values of the text columns in the semantic layer."""
        key, yaml_hash = (tenant_id, ds_id), hash((ds.semantic_yaml, repr(ds.connection), *sorted(ctx.allowed)))
        hit = self._values.get(key)
        if not hit or hit[0] < time.time() or hit[1] != yaml_hash:
            hit = self._values[key] = (time.time() + VALUES_TTL, yaml_hash, self._value_index(adapter, ctx))
        q = _norm(text)
        hits = []
        for col, vals in hit[2]:
            scored = sorted(((max(difflib.SequenceMatcher(None, q, _norm(v)).ratio(),
                                  0.95 if q and q in _norm(v) else 0), v) for v in vals), reverse=True)
            best = [v for s, v in scored[:3] if s >= 0.75]
            if best:
                hits.append((scored[0][0], {"column": col, "values": best}))
        return [h for _, h in sorted(hits, key=lambda x: -x[0])[:limit]]

    @staticmethod
    def _value_index(adapter: DatabaseAdapter, ctx: SemanticContext) -> list[tuple[str, list[str]]]:
        by_key = {catalog.table_key(t, ctx.default_schema): t for t in ctx.live}
        out = []
        for key, spec in (ctx.catalog.get("tables") or {}).items():
            t = by_key.get(key)
            if not t:
                continue
            for c, cs in catalog.visible_columns(spec or {}).items():
                col = next((x for x in t.columns if x.name == c), None)
                if not col or col.dataType != "text" or level(cs) or len(out) >= VALUE_COLUMNS:
                    continue
                try:
                    rows = adapter.run_readonly(
                        adapter.frequent_values_sql(t.schema, t.name, c, VALUES_PER_COLUMN), VALUES_PER_COLUMN, 5000)["rows"]
                except ConnectionFailed:
                    raise
                except Exception as e:
                    logger.info("value index skipped %s.%s: %s", key, c, e)
                    continue
                out.append((f"{key}.{c}", [str(r[0]) for r in rows]))
        return out


_AVERAGES = re.compile(r"\b(avg|mean|median|percentile_\w+)\s*\(|\$(avg|median|percentile)\b", re.I)


def _num(v):
    """Decimal / numeric strings from the driver -> float (forecast needs plain numbers)."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def _month_first(res: dict) -> None:
    """MongoDB: the month as the first column, called period, and without the documents that have no date."""
    at = next((i for i in range(len(res["columns"])) if any(re.fullmatch(r"\d{4}-\d{2}", str(r[i])) for r in res["rows"])), None)
    if len(res["columns"]) == 2 and at is not None:
        res["columns"] = ["period", res["columns"][1 - at]]
        res["rows"] = sorted([r[at], r[1 - at]] for r in res["rows"] if r[at] is not None)
        res["rowCount"] = len(res["rows"])


def _last_complete_month() -> str:
    """The current calendar month is never complete: forecast from the month before it."""
    return (datetime.date.today().replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
