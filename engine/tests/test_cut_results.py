"""A result that was cut at the row limit always says so: to the person, and to the AI that writes the answer."""
import json

import pytest

from routers.app import agent
from security import sql_guard
from test_agent_service import ToolLLM
from test_cross_sources import ai, api, ask, files, orders_on  # noqa: F401  (fixtures)

SQL = "select n, m from big"


@pytest.fixture(scope="module")
def big(api, tmp_path_factory):  # noqa: F811
    """5,001 rows: one more than an answer shows."""
    i = files(api, tmp_path_factory.mktemp("big"), "Big", "n,m\n" + "".join(f"{n},{n % 7}\n" for n in range(5001)))
    yield i
    api.delete(f"/datasources/{i}")


@pytest.mark.parametrize("sql, rows, cut", [
    (SQL, 5000, True), (SQL + " limit 9000", 5000, True),
    (SQL + " limit 5000", 5000, True),  # what earlier versions saved in verified questions and chats
    (SQL + " where n < 5000", 5000, False), (SQL + " limit 10", 10, False), (SQL + " order by n fetch first 10 rows only", 10, False), (SQL + " union all " + SQL, 5000, True)])
def test_a_quick_answer_says_when_it_was_cut(api, ai, big, sql, rows, cut):  # noqa: F811
    ai.replies = [{"sql": sql}]
    out = ask(api, (big,), question=f"Rows of {sql}")["result"]  # replies are kept per question
    assert (len(out["rows"]), out["rowCount"], out["truncated"]) == (rows, rows, cut), out
    assert "5001" not in out["sql"]  # the extra row is the app's business
    prompt = ai.seen[-1]
    assert ("more rows exist" in prompt) is cut
    assert ("first 50 of" in prompt) is (not cut and rows > 50)


@pytest.mark.parametrize("known", [True, False])
def test_investigate_hears_that_rows_are_missing_before_it_answers(api, monkeypatch, big, known):  # noqa: F811
    final = ("final_answer", {"answer": "**5,000** rows.", "sql": SQL, "assumptions": []})
    better = ("final_answer", {"answer": "The first rows.", "sql": SQL, "assumptions": []})
    llm = ToolLLM([[("run_sql", {"sql": SQL, "purpose": "x"})], [better]] if known else [[final], [better]])
    monkeypatch.setattr(agent, "llm", llm)
    out = ask(api, (big,), mode="agent")["result"]
    assert out["truncated"] and out["answer"] == "The first rows." and len(out["rows"]) == 5000
    assert "more rows exist" in json.dumps(llm.calls[-1])


def test_a_prediction_is_not_made_from_a_cut_result(api, monkeypatch, big):  # noqa: F811
    sql = "select '2025-' || lpad(cast(n % 12 + 1 as varchar), 2, '0') as period, n from big"
    llm = ToolLLM([[("forecast", {"sql": sql, "horizon": 3, "measure": "n"})], [("ask_user", {"question": "Which period?"})]])
    monkeypatch.setattr(agent, "llm", llm)
    out = ask(api, (big,), mode="agent")["result"]
    assert "more rows exist" in out["steps"][0]["error"]


def test_a_limit_the_app_cannot_keep_is_refused_not_replaced():
    with pytest.raises(sql_guard.UnsafeSQL, match="WITH TIES"):
        sql_guard.validate("select n from big order by n fetch first 3 rows with ties", {"public.big"}, "public", 5000)
    kept = sql_guard.validate("select n from big fetch first 3 rows only", {"public.big"}, "public", 5000)
    assert "3" in kept and "5000" not in kept


@pytest.mark.parametrize("kind", ["postgres", "mysql", "mariadb", "sqlserver"])
def test_a_real_server_shows_the_cut(api, ai, kind):  # noqa: F811
    ds_id, remove = orders_on(api, kind)  # 4 rows
    try:
        for most, cut in ((3, True), (4, False)):
            settings = {**api.get(f"/datasources/{ds_id}").json()["settings"], "guardrails": {"maxRows": most}}
            assert api.patch(f"/datasources/{ds_id}", json={"settings": settings}).status_code == 200
            for sql in ("select client_id, city from orders", "select distinct city, amount from orders order by amount"):
                ai.replies = [{"sql": sql}]
                out = ask(api, (ds_id,), question=f"{most} {sql}")["result"]
                assert (out["status"], out.get("rowCount"), out.get("truncated")) == ("ok", most, cut), out
    finally:
        remove()
