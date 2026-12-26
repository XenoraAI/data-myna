"""Predictions: the maths (forecast/forecaster.py) on series whose future is known, and what the answer says of it."""
import datetime

import numpy as np
import pytest
from test_agent_service import SeriesAdapter, ToolLLM, agent
from test_sql_query_service import FakeAdapter

from forecast.forecaster import LABELS, MAX_AHEAD, ForecastError, _month_add, forecast
from service.agent_service import needs_forecast, not_found


def months(n, first="2022-01"):
    return [_month_add(first, i) for i in range(n)]


def made(kind, n, rng):
    t, noise = np.arange(n), np.exp(rng.normal(0, 0.08, n))
    return 1000 * {"flat": noise, "trend": np.exp(0.02 * t) * noise, "season": (1 + 0.35 * np.sin(2 * np.pi * t / 12)) * noise,
                   "walk": np.exp(np.cumsum(rng.normal(0, 0.1, n)))}[kind]


def test_the_range_holds_as_often_as_it_says_and_the_error_beats_last_month():
    inside, off, naive = [], [], []
    for kind in ("flat", "trend", "season", "walk"):
        for n in (10, 18, 40):
            for seed in range(5):
                y = made(kind, n + 3, np.random.default_rng(seed))
                f = forecast(months(n), [float(v) for v in y[:n]], 3)["forecast"]
                inside += [p["lo"] <= v <= p["hi"] for p, v in zip(f, y[n:])]
                off += [abs(p["value"] - v) / v for p, v in zip(f, y[n:])]
                naive += [abs(y[n - 1] - v) / v for v in y[n:]]
    assert 0.72 <= np.mean(inside) <= 0.95, np.mean(inside)
    assert np.mean(off) < np.mean(naive), (np.mean(off), np.mean(naive))


def test_a_yearly_pattern_and_growth_are_carried_on():
    y = [1000 * 1.01 ** i * (2 if i % 12 == 11 else 1) for i in range(35)]
    f = forecast(months(35), y, 2)["forecast"]  # December, then January
    assert f[0]["value"] == pytest.approx(1000 * 1.01 ** 35 * 2, rel=0.1) and f[1]["value"] == pytest.approx(1000 * 1.01 ** 36, rel=0.1)


def test_the_simplest_method_wins_when_nothing_is_better():
    assert forecast(months(12), [50.0] * 12, 2)["method"] == LABELS["last_value"]


def test_months_without_rows():
    ps, y = months(24), [100000.0 + 500 * (i % 5) for i in range(24)]
    keep = [i for i in range(24) if i not in (9, 15, 22)]
    out = forecast([ps[i] for i in keep], [y[i] for i in keep], 3)
    assert out["history"][9]["value"] == 0 and "2022-10" in out["notes"][0] and "counted as 0" in out["notes"][0]
    assert out["forecast"][0]["hi"] < 1e6  # it was 218 million
    out = forecast([ps[i] for i in keep], [4.0 + 0.1 * (i % 3) for i in keep], 3, kind="average")
    assert min(h["value"] for h in out["history"]) >= 4 and "filled in" in out["notes"][0]
    assert all(3.5 < p["lo"] <= p["hi"] < 4.7 for p in out["forecast"])


def test_data_that_ended_earlier_is_not_a_fall_to_zero():
    out = forecast(months(18), [100000.0 + i for i in range(18)], 2, last_complete="2023-11")
    assert out["forecast"][0]["period"] == "2023-07" and out["forecast"][0]["value"] > 90000
    assert "the data ends in 2023-06" in out["notes"][0]


def test_the_running_month_is_left_out():
    out = forecast(months(12), [100.0] * 11 + [7.0], 1, last_complete="2022-11")
    assert out["forecast"][0]["period"] == "2022-12" and out["forecast"][0]["value"] == 100 and "2022-12 is still running" in out["notes"][0]


def test_one_odd_month_does_not_move_the_forecast():
    y = [100.0, 104, 98, 101, 97, 103, 99, 102, 98, 100, 500, 101]
    assert 90 < forecast(months(12), y, 3)["forecast"][2]["value"] < 112


def test_percentages_stay_within_0_and_100_and_losses_may_be_negative():
    out = forecast(months(20), [min(100.0, 97 + (i * 7) % 5) for i in range(20)], 6, kind="percent")
    assert all(0 <= p["lo"] <= p["hi"] <= 100 for p in out["forecast"])
    out = forecast(months(12), [-50.0, 20, -30, 10, -40, 25, -35, 15, -20, 5, -10, 20], 3)
    assert out["forecast"][0]["lo"] < 0 < out["forecast"][0]["hi"]
    assert all(p["lo"] >= 0 for p in forecast(months(12), [0.0, 3, 1, 0, 2, 5, 0, 1, 2, 0, 1, 3], 6)["forecast"])


@pytest.mark.parametrize("args, said", [
    ((months(5), [1.0] * 5, 1), "need at least 6"), ((months(12), [0.0] * 12, 1), "every month is 0"),
    ((months(30), [5.0] * 10 + [0.0] * 20, 1), "latest months are all 0"),
    ((months(30), [5.0] * 30, MAX_AHEAD + 1), "horizon"), ((months(8), [5.0 + i for i in range(8)], 9), "at most 8 months"),
    ((["2022-W01"] * 8, [1.0] * 8, 1), "only months"), ((["2022-13"] * 8, [1.0] * 8, 1), "only months"),
    ((months(8), [1.0] * 7 + [None], 1), "not a number"), ((months(8), [1.0] * 7 + [float("nan")], 1), "not a number"),
    ((months(8) * 2, [4.0] * 16, 1, None, "average"), "averages cannot be added up"),
    ((months(8), [101.0] * 8, 1, None, "percent"), "0 to 100")])
def test_what_cannot_be_forecast_is_refused(args, said):
    with pytest.raises(ForecastError, match=said):
        forecast(*args)


@pytest.mark.parametrize("n", [6, 7, 12, 13, 23, 24, 240])
def test_every_length_works(n):
    out = forecast(months(n, "2000-01"), [100.0 + (i % 7) for i in range(n)], 6)
    assert len(out["forecast"]) == 6 and out["grade"] == "good"


def test_next_year_can_be_asked():
    assert forecast(months(24), [100.0 + i for i in range(24)], 13)["forecast"][-1]["period"] == "2025-01"


def test_which_questions_are_about_the_future():
    for q in ("How much will we sell in March?", "Will sales increase?", "revenue in the next 90 days", "What will revenue be in 2027?",
              "sales for the next 2 years", "Will customer 12 leave?"):
        assert needs_forecast(q), q
    for q in ("sales last month", "Number of performance reviews by month", "actual vs target", "Who has the most goodwill?"):
        assert not needs_forecast(q), q


SQL = "select period, orders from orders"
CALL = ("forecast", {"sql": SQL, "horizon": 3, "measure": "orders", "kind": "total"})


def final(answer="Orders keep growing.", sql=SQL):
    return ("final_answer", {"answer": answer, "sql": sql, "assumptions": []})


def test_the_answer_carries_all_figures_and_what_they_rest_on():
    r = agent(SeriesAdapter(), [[CALL], [final()]]).answer("t1", "ds1", "predict orders for the next 3 months")
    f = r["forecasts"][0]
    assert f["sql"] == r["sql"] and f["history_months"] == 18 and len(f["history"]) == 18 and f["grade"] == "good"
    assert f"{datetime.date.today():%Y-%m} is the month that is still running" in f["notes"]
    assert r["escalated"]["reason"].endswith(".")


def test_figures_that_nobody_calculated_go_back_once_then_are_named():
    a = agent(SeriesAdapter(), [[CALL], [final("About **9,999** orders.")], [final("About **9,999** orders.")]])
    r = a.answer("t1", "ds1", "predict orders")
    assert "9,999" in r["warnings"][0] and "in no result: 9,999" in str(a.llm.calls[-1])
    r = agent(SeriesAdapter(), [[CALL], [final("About **9,999** orders.")], [final("They grow.")]]).answer("t1", "ds1", "predict orders")
    assert not r.get("warnings") and r["answer"] == "They grow."


def test_rounded_figures_and_sums_are_known():
    f = {"history": [{"period": "2026-01", "value": 1_180_000.0}], "forecast": [{"value": 1_234_567.0, "lo": 1_000_000.0, "hi": 1_500_000.0},
                                                                              {"value": 1_300_000.0, "lo": 1_050_000.0, "hi": 1_600_000.0}]}
    assert not not_found("**₹1.2M** in Jan 2027 (₹1M to 1.5M), 12.3 lakh, ₹2,534,567 together, up 4.6% on 1,180,000; 80 of 100, 14 months", [f], {})
    assert not_found("₹1.9M in January, 5,000,000 a year", [f], {}) == ["1.9M", "5,000,000"]


def test_a_prediction_without_the_forecast_says_so():
    turns = [[("run_sql", {"sql": SQL, "purpose": "x"})], [final("It will be 500.")], [final("Only the past is known.")]]
    a = agent(SeriesAdapter(), turns)
    r = a.answer("t1", "ds1", "predict orders")
    assert "call forecast" in str(a.llm.calls[-1]) and r["assumptions"] == ["No forecast was calculated."] and "forecasts" not in r


def test_why_there_is_no_forecast_is_said():
    class Short(SeriesAdapter):
        def run_readonly(self, *a, **k):
            r = super().run_readonly(*a, **k)
            return {**r, "rows": r["rows"][:4], "rowCount": 4}
    r = agent(Short(), [[CALL], [final("Too little history.")]]).answer("t1", "ds1", "predict orders")
    assert "need at least 6" in r["assumptions"][0] and "need at least 6" in r["steps"][0]["error"]


def test_averages_are_never_added_up():
    class Daily(SeriesAdapter):
        def run_readonly(self, *a, **k):
            r = super().run_readonly(*a, **k)
            return {**r, "rows": [[p, 4.0] for p, _ in r["rows"] for _ in range(3)]}
    call = ("forecast", {**CALL[1], "sql": "select period, avg(total) as orders from orders group by period"})
    r = agent(Daily(), [[call], [("ask_user", {"question": "?"})]]).answer("t1", "ds1", "predict the average")
    assert "averages cannot be added up" in r["steps"][0]["error"]


def test_a_model_without_tools_says_that_nothing_was_forecast():
    a = agent(FakeAdapter(), [[] for _ in range(20)])
    a.queries.generator.llm.replies = ['{"sql": "select sum(total) from orders"}', "Total is **42**."]
    r = a.answer("t1", "ds1", "predict sales for next month")
    assert "cannot use tools" in r["escalated"]["reason"] and "No forecast was calculated" in r["warnings"][0]


def test_at_the_step_limit_a_forecast_is_kept():
    a = agent(SeriesAdapter(), [[CALL]] * 20)
    r = a.answer("t1", "ds1", "predict orders")
    assert r["status"] == "ok" and len(r["forecasts"]) == 1 and not r.get("answer")
    assert isinstance(a.llm, ToolLLM)
