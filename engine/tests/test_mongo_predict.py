"""Predictions on MongoDB: how dates are read, that nothing is counted twice, and that the guard holds.
Needs MONGO_TEST_URL, a throwaway MongoDB. Makes the databases dmp_shop, dmp_crm and dmp_hr, and removes them."""
import datetime
import json
import uuid
from urllib.parse import urlparse

import pymongo
import pytest
from fastapi.testclient import TestClient
from test_agent_service import ToolLLM
from test_editor_places import URLS

import main
from forecast.forecaster import _month_add
from forecast.mongo_month import _counted_twice
from routers.ask import agent
from service.agent_service import _key

THIS = f"{datetime.date.today():%Y-%m}"
MONTHS = [_month_add(THIS, -i) for i in range(14, -1, -1)]  # 14 complete ones, and the one that is running
COUNT = {m: 4 + i % 3 for i, m in enumerate(MONTHS)}
PAST = [{"period": m, "value": float(COUNT[m])} for m in MONTHS[:-1]]
DAYS = (3, 7, 12, 5, 9, 11)
UTC = datetime.UTC


def dates(write, days=DAYS):
    """The same orders each time, with the date as `write` stores it."""
    return [{"at": write(datetime.datetime(int(m[:4]), int(m[5:]), days[i % len(days)], 10, tzinfo=UTC)), "amount": 10, "items": [{"qty": 1}, {"qty": 2}],
             "deep": {"at": write(datetime.datetime(int(m[:4]), int(m[5:]), 4, tzinfo=UTC))}} for m in MONTHS for i in range(COUNT[m])]


SHAPES = {
    "real": dates(lambda d: d), "iso": dates(lambda d: d.strftime("%Y-%m-%d")), "iso_time": dates(lambda d: d.isoformat()),
    "ymd_slash": dates(lambda d: f"{d.year}/{d.month}/{d.day}"), "month_only": dates(lambda d: d.strftime("%Y-%m")),
    "named": dates(lambda d: d.strftime("%d %b %Y")), "named_us": dates(lambda d: d.strftime("%B %d, %Y")), "named_day": dates(lambda d: d.strftime("%a, %d %b %Y 10:00:00 GMT")),
    "joined": dates(lambda d: int(d.strftime("%Y%m%d"))), "seconds": dates(lambda d: int(d.timestamp())), "millis": dates(lambda d: float(d.timestamp() * 1000)),
    "day_first": dates(lambda d: d.strftime("%d/%m/%Y"), (3, 25, 12)), "month_first": dates(lambda d: f"{d.month}/{d.day}/{d.year} 10:00", (3, 25, 12)),
    "both_kinds": dates(lambda d: d)[:20] + dates(lambda d: d.strftime("%Y-%m-%d"))[20:],
}
UNCLEAR = dates(lambda d: d.strftime("%d/%m/%Y"))


@pytest.fixture(scope="module")
def place():
    if not URLS["mongodb"]:
        pytest.skip("address not set")
    with pymongo.MongoClient(URLS["mongodb"]) as c, TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as api:
        for db in ("dmp_shop", "dmp_crm", "dmp_hr"):
            c.drop_database(db)
        shop = c.dmp_shop
        for name, docs in SHAPES.items():
            shop[name].insert_many([dict(d) for d in docs])
        shop.unclear.insert_many([dict(d) for d in UNCLEAR])
        shop.mixed.insert_many([{"at": "25/03/2026" if i % 2 else "03/25/2026"} for i in range(20)])
        shop.dirty.insert_many([dict(d) for d in SHAPES["real"]] + [{"amount": 1, "at": None}, {"amount": 1}, {"_id": "bad-1", "amount": 1, "at": "soon"}, {"_id": "bad-2", "at": "03/04/26"}])
        shop.gap.insert_many([dict(d) for d in SHAPES["real"] if f"{d['at']:%Y-%m}" != MONTHS[6]])
        shop.listed.insert_many([{"log": [{"at": d["at"]}]} for d in SHAPES["real"]])
        c.dmp_crm.visits.insert_many([{"at": d["at"], "shop": "x"} for d in SHAPES["real"]])
        c.dmp_hr.pay.insert_one({"salary": 9})
        base = urlparse(URLS["mongodb"])._replace(path="", query="").geturl()
        made = []

        def source(database, tables):
            r = api.post("/datasources", json={"name": uuid.uuid4().hex[:8], "connector": "mongodb", "tables": tables,
                                               "connection": {"mode": "uri", "uri": f"{base}/{database}?authSource=admin", "sslMode": "disable"}})
            assert r.status_code == 201, r.text
            made.append(r.json()["id"])
            return r.json()["id"]
        api.one = source("dmp_shop", [f"dmp_shop.{n}" for n in [*SHAPES, "unclear", "mixed", "dirty", "gap", "listed"]])
        api.all = source("", ["dmp_shop.real", "dmp_crm.visits"])
        try:
            yield api
        finally:
            for i in made:
                api.delete(f"/datasources/{i}")
            for db in ("dmp_shop", "dmp_crm", "dmp_hr"):
                c.drop_database(db)


def by_month(collection, *before, value={"$sum": 1}, **more):
    return {**more, "collection": collection, "pipeline": [*before, {"$group": {"_id": "@month", "orders": value}}]}


def call(query, field="at", **more):
    return ("forecast", {"sql": json.dumps(query), "horizon": 3, "measure": "orders", "kind": "total", "date_field": field, **more})


def ask(place, monkeypatch, turns, question="Predict orders for the next 3 months", source=None, mode="quick"):
    llm = ToolLLM(turns)
    monkeypatch.setattr(agent, "llm", llm)
    r = place.post(f"/datasources/{source or place.one}/ask", json={"question": question, "mode": mode, "runId": uuid.uuid4().hex, "history": [],
                                                                             "schemas": {place.all: ["dmp_shop", "dmp_crm"]}})
    last = [json.loads(line) for line in r.text.splitlines()][-1]
    return last.get("result") or last, llm


def predict(place, monkeypatch, query, source=None, **more):
    c = call(query, **more)
    return ask(place, monkeypatch, [[c], [("final_answer", {"answer": "An estimate.", "sql": c[1]["sql"], "assumptions": []})]] + [[("ask_user", {"question": "?"})]] * 2, source=source)[0]


@pytest.mark.parametrize("shape", SHAPES)
def test_every_way_to_store_a_date_gives_the_same_months(place, monkeypatch, shape):
    r = predict(place, monkeypatch, by_month(shape))
    assert r["status"] == "ok", r["steps"]
    f = r["forecasts"][0]
    assert f["history"] == PAST and [p["period"] for p in f["forecast"]][0] == THIS and f["sql"] == r["sql"]
    assert r["columns"] == ["period", "orders"] and "@month" not in r["sql"] and json.loads(r["sql"])["collection"] == shape
    assert not any("first" in n for n in f["notes"])


def test_a_date_inside_a_document_and_a_time_zone(place, monkeypatch):
    assert predict(place, monkeypatch, by_month("real"), field="deep.at")["forecasts"][0]["history"] == PAST
    f = predict(place, monkeypatch, by_month("real"), timezone="Asia/Kolkata")["forecasts"][0]
    assert "months begin and end in the time zone Asia/Kolkata" in f["notes"]


def test_unclear_dates_are_never_guessed(place, monkeypatch):
    r = predict(place, monkeypatch, by_month("unclear"))
    assert r["status"] == "clarification_needed" and "Do not guess" in r["steps"][0]["error"] and "forecasts" not in r
    f = predict(place, monkeypatch, by_month("unclear"), day_first=True)["forecasts"][0]
    assert f["history"] == PAST and any("day first" in n for n in f["notes"])
    assert "cannot be told apart" in predict(place, monkeypatch, by_month("mixed"), day_first=True)["steps"][0]["error"]
    # what the data shows wins over what the model says
    assert predict(place, monkeypatch, by_month("month_first"), day_first=True)["forecasts"][0]["history"] == PAST


def test_documents_without_a_readable_date_are_counted_and_named(place, monkeypatch):
    r = predict(place, monkeypatch, by_month("dirty"))
    assert "forecasts" in r, r["steps"]
    f = r["forecasts"][0]
    n = len(SHAPES["real"]) + 4
    assert f["history"] == PAST
    assert f'2 of {n} documents left out: no date in "at"' in f["notes"]
    assert any(x.startswith(f'2 of {n} documents left out: no readable date in "at" (for example _id bad-') for x in f["notes"]), f["notes"]


def test_a_missing_month_is_said(place, monkeypatch):
    f = predict(place, monkeypatch, by_month("gap"))["forecasts"][0]
    assert f["history"][6] == {"period": MONTHS[6], "value": 0} and f"no data for {MONTHS[6]}: counted as 0" in f["notes"]


def test_a_date_in_a_list_or_none_at_all_is_refused(place, monkeypatch):
    assert "inside a list" in predict(place, monkeypatch, by_month("listed"), field="log.at")["steps"][0]["error"]
    assert "has a date in" in predict(place, monkeypatch, by_month("real"), field="amount")["steps"][0]["error"]
    by_hand = {"collection": "unclear", "pipeline": [{"$group": {"_id": {"$dateToString": {"format": "%Y-%m", "date": {"$dateFromString": {"dateString": "$at"}}}}, "n": {"$sum": 1}}}]}
    assert "Name the date field" in predict(place, monkeypatch, by_hand, field="")["steps"][0]["error"]


def test_a_list_does_not_count_an_order_twice(place, monkeypatch):
    unwound = by_month("real", {"$unwind": "$items"})
    r = predict(place, monkeypatch, unwound)
    assert "counts it several times" in r["steps"][0]["error"] and "forecasts" not in r
    f = predict(place, monkeypatch, unwound, counts_list_entries=True)["forecasts"][0]
    assert f["history"][0]["value"] == 2 * PAST[0]["value"] and any("each entry of the list items" in n for n in f["notes"])
    f = predict(place, monkeypatch, by_month("real", {"$unwind": "$items"}, value={"$sum": "$items.qty"}))["forecasts"][0]
    assert f["history"][0]["value"] == 3 * PAST[0]["value"]


@pytest.mark.parametrize("pipeline, found", [
    ([{"$unwind": "$items"}, {"$group": {"_id": 1, "n": {"$sum": "$amount"}}}], "items"),
    ([{"$unwind": {"path": "$items"}}, {"$group": {"_id": 1, "n": {"$avg": "$amount"}}}], "items"), ([{"$unwind": "$items"}, {"$count": "n"}], "items"),
    ([{"$unwind": "$items"}, {"$group": {"_id": 1, "n": {"$sum": {"$multiply": ["$items.qty", "$items.price"]}}}}], None),
    ([{"$unwind": "$items"}, {"$group": {"_id": "$_id"}}, {"$group": {"_id": 1, "n": {"$sum": 1}}}], None),
    ([{"$lookup": {"from": "c", "as": "c"}}, {"$unwind": "$c"}, {"$group": {"_id": 1, "n": {"$sum": 1}}}], None),
    ([{"$group": {"_id": 1, "n": {"$sum": 1}}}], None)])
def test_what_counts_twice(pipeline, found):
    assert _counted_twice(pipeline) == found


def test_several_databases(place, monkeypatch):
    f = predict(place, monkeypatch, by_month("visits", database="dmp_crm"), source=place.all)
    assert f["forecasts"][0]["history"] == PAST and json.loads(f["sql"])["database"] == "dmp_crm"
    assert "several databases" in predict(place, monkeypatch, by_month("visits"), source=place.all)["steps"][0]["error"]
    assert "not allowed" in predict(place, monkeypatch, by_month("iso", database="dmp_shop"), source=place.all)["steps"][0]["error"]  # not selected


FORBIDDEN = [by_month("pay", database="dmp_hr"), by_month("real", {"$out": "stolen"}), by_month("real", {"$merge": "stolen"}), by_month("nothing_selected"),
             by_month("real", {"$unionWith": "iso"}), by_month("real", {"$match": {"$expr": {"$function": {"body": "x", "args": [], "lang": "js"}}}}),
             by_month("real", {"$lookup": {"from": "pay", "as": "x", "pipeline": []}}), by_month("real", {"$match": {"$where": "1"}})]


@pytest.mark.parametrize("query", FORBIDDEN, ids=lambda q: json.dumps(q)[:60])
def test_forbidden_queries(place, monkeypatch, query):
    def state():
        with pymongo.MongoClient(URLS["mongodb"]) as c:
            return {n: c.dmp_shop[n].count_documents({}) for n in sorted(c.dmp_shop.list_collection_names())}
    before = state()
    for turn in (call(query), ("run_sql", {"sql": json.dumps(query).replace("@month", "$amount"), "purpose": "x"})):
        r = ask(place, monkeypatch, [[turn], [("ask_user", {"question": "?"})]])[0]
        assert r["status"] == "clarification_needed" and r["steps"][0]["error"], r
    r = predict(place, monkeypatch, by_month("real"), date_collection="pay")  # nor by way of the look at the dates
    assert "not allowed" in r["steps"][0]["error"]
    assert state() == before


def test_a_column_kept_from_the_ai_stays_so(place, monkeypatch):
    import yaml
    at = f"/datasources/{place.one}"
    was = place.get(at).json()["semanticYaml"]
    cat = yaml.safe_load(was)
    cat["tables"]["real"]["columns"]["at"] = {"pii": "exclude"}
    assert place.patch(at, json={"semanticYaml": yaml.safe_dump(cat)}).status_code == 200
    try:
        r = predict(place, monkeypatch, by_month("real"))
        assert r["steps"][0]["error"] and "forecasts" not in r
    finally:
        place.patch(at, json={"semanticYaml": was})


def test_investigate_stays_closed_but_a_prediction_works_there_too(place, monkeypatch):
    out, llm = ask(place, monkeypatch, [], question="Number of performance reviews by month", mode="agent")
    assert out["code"] == "UNSUPPORTED" and out["message"] == "Investigate doesn't work with MongoDB yet." and "Quick" in out["hint"] and not llm.calls
    c = call(by_month("real"))
    out, llm = ask(place, monkeypatch, [[c], [("final_answer", {"answer": "x", "sql": c[1]["sql"], "assumptions": []})]], mode="agent")
    assert out["forecasts"][0]["history"] == PAST
    system = llm.calls[0][0]["content"]
    assert "aggregation on ONE collection" in system and "find_values" not in system and "{month_rule}" not in system


def test_a_question_on_stored_plans_needs_no_forecast(place, monkeypatch):
    plan = {"collection": "real", "pipeline": [{"$count": "n"}]}
    end = ("final_answer", {"answer": "There are some.", "sql": plan, "assumptions": []})  # some models send an object, not text
    r, _ = ask(place, monkeypatch, [[("run_sql", {"sql": plan, "purpose": "x"})], [end], [end]], question="Which orders are due in the next 2 weeks?")
    assert r["status"] == "ok" and r["rows"] == [[len(SHAPES["real"])]] and r["assumptions"] == ["No forecast was calculated."]


def test_when_the_collection_is_too_large(place, monkeypatch):
    from domain.errors import ConnectorError
    from forecast import mongo_month
    asked = []

    def slow(query):
        asked.append(query)
        if len(asked) == 1:
            raise ConnectorError("TOO_SLOW", "x")
        return [{"kind": "date", "n": 1990, "a": None, "b": None}, {"kind": "missing", "n": 10, "a": None, "b": None}]
    _, notes = mongo_month.prepare({"sql": by_month("real"), "date_field": "at"}, slow)
    assert asked[1]["pipeline"][0] == {"$sample": {"size": 2000}} and any("looked at left out: no date" in n for n in notes), notes
    from routers.app import TENANT, queries
    ds = queries.get_database(TENANT, place.one)
    heavy = {"collection": "real", "pipeline": [{"$lookup": {"from": "real", "as": "b", "pipeline": [{"$lookup": {"from": "real", "as": "c", "pipeline": []}}]}}, {"$count": "n"}]}
    with pytest.raises(ConnectorError, match="too large to read in full") as e:
        queries.get_connection(ds.connector, ds.connection).run_readonly(json.dumps(heavy), 10, 1)
    assert e.value.code == "TOO_SLOW" and "index" in e.value.hint


def test_the_same_query_however_it_is_written():
    assert _key('{"b":1, "a":[1]}', "") == _key({"a": [1], "b": 1}, "") and _key(" select 1 ", "duckdb") == "select 1"
