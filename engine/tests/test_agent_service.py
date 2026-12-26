"""AgentService (Investigate / Predict) with fake ports: scripted tool calls, no database."""
import datetime
import time
from types import SimpleNamespace

from test_sql_query_service import FakeAdapter, FakeLLM, service

from forecast.forecaster import _month_add
from service.agent_service import VALUES_TTL, AgentService, needs_forecast


class ToolLLM(FakeLLM):
    """chat_tools replies from a script: each turn is a list of (tool name, args)."""

    def __init__(self, turns):
        super().__init__([])
        self.turns = list(turns)

    def chat_tools(self, tenant_id, messages, tools, max_tokens=None, llm_config_id=None):
        self.calls.append(messages)
        self.configs.append(llm_config_id)
        calls = [{"id": f"c{i}", "name": n, "args": a} for i, (n, a) in enumerate(self.turns.pop(0))]
        return {"role": "assistant", "content": ""}, calls


class SeriesAdapter(FakeAdapter):
    """Returns 18 months of growing orders for any query."""

    def run_readonly(self, query, max_rows, timeout_ms=None):
        self.ran.append(query)
        last = _month_add(datetime.date.today().strftime("%Y-%m"), -1)
        months = [_month_add(last, -i) for i in range(17, -1, -1)]
        return {"columns": ["period", "orders"], "rows": [[m, 100 + 5 * i] for i, m in enumerate(months)],
                "rowCount": 18, "truncated": False, "elapsedMs": 1}


def agent(adapter, turns):
    q = service(adapter, [])
    return AgentService(q, ToolLLM(turns))


def test_router_sends_predictions_to_investigate():
    assert needs_forecast("predict orders for the upcoming months")
    assert needs_forecast("forecast revenue")
    assert not needs_forecast("orders last month")
    assert not needs_forecast("predicted vs actual revenue last year")


def test_investigate_runs_sql_and_finishes_with_rows():
    sql = "select sum(total) from orders"
    a = agent(FakeAdapter(), [[("run_sql", {"sql": sql, "purpose": "total"})],
                              [("final_answer", {"answer": "Total is **42**.\nNext: By month", "sql": sql, "assumptions": []})]])
    events = list(a.investigate_stream("t1", "ds1", "why is revenue 42?"))
    assert [e["type"] for e in events] == ["step", "result"]
    r = events[-1]["result"]
    assert r["status"] == "ok" and r["mode"] == "agent" and r["rows"] == [[42]]
    assert r["answer"] == "Total is **42**." and r["followUps"] == ["By month"]
    assert len(a.queries.get_connection("x", None).ran) == 1  # final_answer reused the rows


def test_guard_errors_go_back_to_the_model():
    a = agent(FakeAdapter(), [[("run_sql", {"sql": "delete from orders", "purpose": "x"})],
                              [("ask_user", {"question": "Which year?"})]])
    r = a.investigate("t1", "ds1", "clean up")
    assert r["status"] == "clarification_needed" and "SELECT" in r["steps"][0]["error"]


def test_auto_mode_forecasts_with_statistics():
    sql = "select period, orders from orders"
    a = agent(SeriesAdapter(), [[("forecast", {"sql": sql, "horizon": 3, "measure": "orders"})],
                                [("final_answer", {"answer": "About **200** orders next month.", "sql": sql,
                                                   "assumptions": [], "chart": "line"})]])
    r = a.answer("t1", "ds1", "predict orders for the next 3 months")
    assert r["escalated"]["reason"].startswith("This asks for a prediction")
    fc = r["forecasts"][0]
    assert fc["column"] == "orders" and len(fc["forecast"]) == 3
    assert fc["forecast"][0]["value"] > 150 and all(p["lo"] <= p["value"] <= p["hi"] for p in fc["forecast"])


def test_step_limit_answers_from_last_query():
    sql = "select sum(total) from orders"
    turns = [[("run_sql", {"sql": sql, "purpose": f"try {i}"})] for i in range(20)]
    a = agent(FakeAdapter(), turns)
    a.queries.generator.llm.replies = ["Total is **42**.\nNext: By month"]
    r = a.investigate("t1", "ds1", "dig forever")
    assert r["status"] == "ok" and r["rows"] == [[42]] and r["answer"] == "Total is **42**."
    assert "step limit" in r["assumptions"][0]


def test_no_tool_calls_falls_back_to_quick_mode():
    a = agent(FakeAdapter(), [[] for _ in range(20)])
    a.queries.generator.llm.replies = ['{"sql": "select sum(total) from orders"}', "Total is **42**."]
    r = a.investigate("t1", "ds1", "total sales?")
    assert r["status"] == "ok" and r["answer"] == "Total is **42**." and "quick mode" in r["escalated"]["reason"]


def test_agent_turns_use_the_data_sources_config():
    sql = "select sum(total) from orders"
    a = agent(FakeAdapter(), [[("run_sql", {"sql": sql, "purpose": "total"})],
                              [("final_answer", {"answer": "Total is 42.", "sql": sql, "assumptions": []})]])
    a.queries.repo.settings = {"answers": {"llmConfigId": "c9"}}
    list(a.investigate_stream("t1", "ds1", "why is revenue 42?"))
    assert a.llm.configs == ["c9", "c9"]


def test_investigate_sees_verified_questions(monkeypatch):
    from test_sql_query_service import FakeRepo, YAML
    row = FakeRepo().get("t1", "ds1")
    monkeypatch.setattr(FakeRepo, "get", lambda *a: {**row, "semantic_yaml": YAML + "verified_queries: [{question: Revenue, sql: select 7}]\n"})
    a = agent(FakeAdapter(), [[("final_answer", {"answer": "x", "sql": "select id from orders", "assumptions": []})]])
    list(a.investigate_stream("t1", "ds1", "why did revenue drop?"))
    assert {"role": "assistant", "content": "SQL used: select 7"} in a.llm.calls[0]


def test_investigate_prompt_names_the_currency():
    a = agent(FakeAdapter(), [[("ask_user", {"question": "Which year?"})]])
    a.queries.repo.settings = {"currency": "EUR"}
    a.investigate("t1", "ds1", "why did revenue drop?")
    assert "Money amounts are in EUR." in a.llm.calls[0][0]["content"]


def test_stored_values_are_read_again_after_ten_minutes(monkeypatch):
    a = agent(FakeAdapter(), [])
    ds = a.queries.get_database("t1", "ds1")
    stored, reads = ["Chennai"], []
    monkeypatch.setattr(a, "_value_index", lambda *_: reads.append(1) or [("orders.city", list(stored))])
    find = lambda text: a._find_values("t1", "ds1", ds, None, SimpleNamespace(allowed=[]), text)  # noqa: E731
    assert find("chenai") and not find("mumbay")
    stored.append("Mumbai")
    assert not find("mumbay") and len(reads) == 1  # cached
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + VALUES_TTL + 1)
    assert find("mumbay") and len(reads) == 2
    ds.semantic_yaml += "\n# edited"
    assert find("mumbay") and len(reads) == 3 and len(a._values) == 1
