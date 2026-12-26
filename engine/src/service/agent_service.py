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
from llm.client import LlmClient, llm_config_id, provider_error
from llm.prompts import AGENT_SYSTEM, CUT, PERIOD_HINT, date_ranges
from llm.sql_generator import split_follow_ups
from security import sql_guard
from security.personal import level
from semantic import catalog
from service.sql_query_service import NO_TABLES, WHERE, SqlQueryService, checked, choose_model, run_capped, told, usable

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
        "Returns forecast points with an 80% range, the method and a backtest error.",
        {"sql": _S, "horizon": {"type": "integer", "description": "Months ahead, 1-12"},
         "measure": {**_S, "description": "What is forecast, e.g. 'orders' or 'net revenue'"}},
        ["sql", "horizon", "measure"]),
    _fn("final_answer", "Finish. Answer from query results only. `sql` must be a query you already ran whose rows "
        "best support the answer (it is shown to the user as a table/chart).",
        {"answer": {**_S, "description": "Headline, 2-4 '- ' lines, optional 'Note: ', last line 'Next: a | b'"},
         "sql": _S, "assumptions": {"type": "array", "items": _S},
         "chart": {**_S, "description": "Optional: line, area, bar, stacked, grouped, donut, heatmap, scatter, pareto"}},
        ["answer", "sql", "assumptions"]),
    _fn("ask_user", "Stop and ask the user a clarifying question, only when the data cannot settle the ambiguity.",
        {"question": _S}, ["question"]),
]

# Prediction questions need the forecast tool, which only Investigate has. "pred\w*" also catches typos.
# Strong: clearly about a future period. Weak: "predicted"/"projected" also name stored or past figures,
# so a past or plan word vetoes them. ponytail: keyword router; a small classifier if it misroutes.
_FORECAST_STRONG = re.compile(r"\b(forecast\w*|upcoming|coming (months?|quarters?|weeks?)|"
                              r"next (\d+ |few |two |three |six )?(months?|quarters?|year|weeks?))\b", re.I)
_FORECAST_WEAK = re.compile(r"\b(pred\w*|projected|projection)\b", re.I)
_PAST = re.compile(r"\b(last|previous|past|ago|actual\w*|accuracy|plan|target|budget)\b", re.I)


def needs_forecast(question: str) -> bool:
    if _FORECAST_STRONG.search(question):
        return True
    return bool(_FORECAST_WEAK.search(question)) and not _PAST.search(question)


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
            out = self.investigate(tenant_id, ds_id, question, history, user)
            out["escalated"] = {"reason": "This asks for a prediction, which needs the forecast tool"}
            return out
        return self.queries.query(tenant_id, ds_id, question, history, user=user)

    def investigate(self, tenant_id: str, ds_id: str, question: str, history: list[dict] | None = None,
                    user: str | None = None) -> dict:
        for ev in self.investigate_stream(tenant_id, ds_id, question, history, user):
            if ev["type"] == "result":
                return ev["result"]
        raise RuntimeError("agent stream ended without a result")

    # ── the loop ──────────────────────────────────────────────────────────

    def _open(self, tenant_id: str, ds: DataSource) -> tuple[DatabaseAdapter, SemanticContext]:
        if ds.status in ("Paused", "Draft"):
            raise ConnectorError("NOT_READY", f"This data source is {ds.status.lower()}.")
        adapter = self.queries.get_connection(ds.connector, ds.connection)
        if not adapter.sqlglot_dialect:  # the tools (run_sql, find_values, forecast) are SQL
            raise ConnectorError("UNSUPPORTED", f"Investigate and Predict over {adapter.dialect_name} are coming next. "
                                                "Ask in Quick mode.")
        if not ds.semantic_yaml:
            raise ConnectorError("NO_TABLES", NO_TABLES, WHERE)
        return adapter, self.queries.get_semantic_layer(adapter, ds.semantic_yaml, f"{tenant_id}:{ds.id}")

    def investigate_stream(self, tenant_id: str, ds_id: str, question: str, history: list[dict] | None = None,
                           user: str | None = None, send_to: dict | None = None):
        """Yields {"type": "step", "step": {...}} after each tool call, then {"type": "result", "result": {...}}."""
        ds = self.queries.get_database(tenant_id, ds_id)
        if ask := choose_model(ds, question, send_to):
            yield {"type": "result", "result": ask}
            return
        with self.queries.watch(ds):
            yield from self._investigate(tenant_id, ds, question, history, user, send_to)

    def _investigate(self, tenant_id: str, ds: DataSource, question: str, history: list[dict] | None, user: str | None,
                     send_to: dict | None):
        ds_id = ds.id
        adapter, ctx = self._open(tenant_id, ds)
        guard = ds.settings.get("guardrails") or {}
        max_rows = min(int(guard.get("maxRows") or config.SQL_MAX_ROWS), config.SQL_MAX_ROWS)
        timeout_ms = min(int(guard.get("timeoutSec") or 60) * 1000, config.SQL_TIMEOUT_MS)
        t0 = time.perf_counter()
        messages = [{"role": "system", "content": AGENT_SYSTEM.format(
            dialect=adapter.dialect_name, today=datetime.date.today().isoformat(),
            periods=date_ranges(datetime.date.today()), period_hint=PERIOD_HINT.get(adapter.dialect_name, "the month as 'YYYY-MM'"),
            instructions=ds.instructions, glossary=ctx.glossary_text or "(none)",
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
        final = None
        last_ok: list[str] = []  # SQL of successful queries, newest last (fallback answer at the step limit)

        def run_sql(sql: str) -> dict:
            safe = sql_guard.validate(sql, ctx.allowed, ctx.default_schema, max_rows, adapter.sqlglot_dialect)
            query = checked(ctx, adapter, safe)
            res = query.cover(run_capped(adapter, query.run, max_rows, timeout_ms))
            ran[sql.strip()] = ran[safe] = {"sql": safe, **res}
            notes[safe] = query.said(res)
            last_ok.append(safe)
            return {"columns": res["columns"], "rows": _clip(res["rows"][:AGENT_TOOL_ROWS]),
                    "row_count": res["rowCount"], "truncated": res["truncated"],
                    **({"note": CUT.format(n=max_rows)} if res["truncated"] else
                       {"note": f"only the first {AGENT_TOOL_ROWS} rows shown"} if res["rowCount"] > AGENT_TOOL_ROWS else {})}

        for _turn in range(AGENT_MAX_STEPS + 2):  # +2: room for the nudges below
            assistant, calls = self.llm.chat_tools(tenant_id, messages, TOOLS, llm_config_id=llm_config_id(ds.settings))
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
                        step.update(sql=ran[args["sql"].strip()]["sql"], row_count=out["row_count"],
                                    summary=args.get("purpose", ""))
                    elif name == "forecast":
                        from forecast.forecaster import ForecastError, forecast  # loads pandas: only when a question needs it
                        run_sql(args["sql"])
                        full = ran[args["sql"].strip()]
                        if full["truncated"]:
                            raise ForecastError(CUT.format(n=max_rows))
                        if len(full["columns"]) != 2:
                            raise ForecastError(f"sql must return 2 columns (period, value), got {full['columns']}")
                        fc = forecast([r[0] for r in full["rows"]], [_num(r[1]) for r in full["rows"]],
                                      int(args["horizon"]), _last_complete_month())
                        out = {"measure": args["measure"], "column": full["columns"][1], "sql": full["sql"], **fc}
                        forecasts.append(out)
                        f0, f1 = fc["forecast"][0], fc["forecast"][-1]
                        step.update(sql=full["sql"], row_count=fc["history_months"], summary=(
                            f"{args['measure']}, {len(fc['forecast'])} months: {f0['period']} ≈ {f0['value']:,.0f}"
                            + (f" … {f1['period']} ≈ {f1['value']:,.0f}" if f1 is not f0 else "")
                            + (f"; backtest error {fc['backtest_mape_pct']}%" if fc["backtest_mape_pct"] is not None else "")))
                    elif name == "ask_user":
                        final = {"status": "clarification_needed", "clarification": args["question"]}
                        out = "ok"
                    elif name == "final_answer":
                        hit = ran.get(args["sql"].strip())
                        if hit is None:  # agent rewrote the SQL at the end: run it so the rows match
                            run_sql(args["sql"])
                            hit = ran[args["sql"].strip()]
                            if hit["truncated"]:  # the answer was written without knowing this
                                raise ValueError(CUT.format(n=max_rows) + " Then call final_answer again.")
                        answer, ups = split_follow_ups(args["answer"])
                        final = {"status": "ok", "answer": answer, "followUps": ups,
                                 "assumptions": [*(args.get("assumptions") or []), *notes[hit["sql"]]], "chart": args.get("chart"), **hit}
                        out = "ok"
                    else:
                        raise ValueError(f"Unknown tool {name}")
                except ConnectionFailed:
                    raise  # no other query can work either
                except Exception as e:  # DB errors vary by driver; the model sees the error and adapts
                    if provider_error(e):
                        raise
                    own = type(e) in (ValueError, KeyError)  # raised above, about the call itself
                    step["error"] = str(e) if own else told(e, ctx, args.get("sql"))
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
            if forecasts and final["status"] == "ok":
                result["forecasts"] = [{k: f[k] for k in ("measure", "column", "method", "forecast", "range",
                                                          "backtest_mape_pct", "method_scores", "notes")} for f in forecasts]
        elif last_ok:  # step limit hit: answer from the last query that worked rather than nothing
            hit = ran[last_ok[-1]]
            result.update(status="ok", **hit, assumptions=[
                f"Stopped at the {AGENT_MAX_STEPS}-step limit; this answer uses the last query that ran.", *notes[last_ok[-1]]])
            try:
                result["answer"], result["followUps"] = self.queries.generator.summarize(tenant_id, question, hit,
                                                                                         llm_config_id(ds.settings), ds.currency)
            except Exception as e:  # the summary is a nicety
                logger.warning("fallback summary failed: %s", e)
        elif not result["steps"]:  # the model never used a tool (a small local model, say): quick mode
            logger.warning("investigate: no tool calls for %s; answering in quick mode", ds_id)
            quick = self.queries.query(tenant_id, ds_id, question, history, user=user, send_to=send_to)
            quick["escalated"] = {"reason": "This AI model cannot use tools, so this was answered in quick mode"}
            yield {"type": "result", "result": quick}
            return
        else:
            result["error"] = f"No answer within {AGENT_MAX_STEPS} steps"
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
        key, yaml_hash = (tenant_id, ds_id), hash((ds.semantic_yaml, repr(ds.connection)))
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


def _num(v):
    """Decimal / numeric strings from the driver -> float (forecast needs plain numbers)."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def _last_complete_month() -> str:
    """The current calendar month is never complete: forecast from the month before it."""
    return (datetime.date.today().replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
