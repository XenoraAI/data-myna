"""The Quality page: votes, answers that need attention, and verified questions that are edited, removed and tested."""
import json
import shutil
import sqlite3
import uuid

import fake_ai
import pytest
from test_app import ai, api, ask  # noqa: F401
from test_app_data import forget, home  # noqa: F401

from llm import providers
from repository import datasource_repo, db, quality_repo
from semantic import catalog
from service.quality_service import matching_columns, same_order, wants_order

BASE = "# top\ndatabase: shop\ntables:\n  orders: {description: Orders}\n"
A, B = {"question": "A?", "sql": "select 1"}, {"question": "B?", "sql": "select 2"}


# ── the YAML text ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("tail, gone, left", [
    ("verified_queries:\n# first\n- question: A?\n  sql: select 1\n- question: B?\n  sql: select 2\n# last\nrules: [r]\n", "a?", [B]),
    ("verified_queries:\n- question: A?\n  sql: select 1  # only\n# last\nrules: [r]\n", "A?", []),
    ('verified_queries: [{question: "A?", sql: select 1}]  # last\n', "A?", []),
    ('verified_queries: [{question: "A?", sql: select 1}, {question: "B?", sql: select 2}]\n# last\n', "B?", [A]),
    ("verified_queries:\n- question: A?\n  sql: select 1\n# last\n", "Not there", [A]),
])
def test_removing_a_verified_question_keeps_the_rest(tail, gone, left):
    out = catalog.remove_verified(BASE + tail, gone)
    assert (catalog.parse(out).get("verified_queries") or []) == left
    assert "# top" in out and "# last" in out
    assert catalog.parse(catalog.add_verified(out, "C?", "select 3"))["verified_queries"] == [*left, {"question": "C?", "sql": "select 3"}]


def test_an_edited_question_replaces_the_old_one():
    text = catalog.add_verified(catalog.add_verified(BASE, "A?", "select 1"), "B?", "select 2")
    assert catalog.parse(catalog.add_verified(text, "A2?", "select 3", replaces="A?"))["verified_queries"] == [B, {"question": "A2?", "sql": "select 3"}]


@pytest.mark.parametrize("tail, before", [("", []), ("rules: []\n", []), ("rules:\n  - one  # why\naliases: {}\n", ["one"]), ("rules: [one, two]\n", ["one", "two"])])
def test_a_hint_becomes_a_rule(tail, before):
    out = catalog.add_rule(BASE + tail, "  Revenue: without 'cancelled' orders # yes ")
    assert catalog.parse(out)["rules"] == [*before, "Revenue: without 'cancelled' orders # yes"] and "# top" in out
    assert catalog.parse(catalog.add_rule(out, "Revenue: without 'cancelled' orders # yes"))["rules"] == catalog.parse(out)["rules"]


# ── the same rows ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("a, b, same", [
    ([["N", 30], ["S", 10]], [["S", 10.0], ["N", 30]], True),
    ([["N", 30], ["S", 10]], [[10, "S"], [30, "N"]], True),
    ([["N", 30], ["S", 10]], [["N", 10], ["S", 30]], False),
    ([[1, 1], [2, 2]], [[1, 2], [2, 1]], False),
    ([[1], [1], [2]], [[1], [2], [2]], False),
    ([[0.1 + 0.2]], [[0.3]], True),
    ([[123456789012345678]], [[123456789012345679]], False),
    ([[None], ["a"]], [["a"], [None]], True),
    ([[None]], [["None"]], False),
    ([[None]], [[0]], False),
    ([["2025-01-01 00:00:00+00:00", 1]], [["2025-01-01", 1]], True),
    ([["2025-01-01 09:00:00"]], [["2025-01-01"]], False),
    ([[1]], [], False),
    # rounded by one of them
    ([["N", 1234.5678], ["S", 10.0]], [["S", 10.0], ["N", 1234.57]], True),
    ([[33.333333333]], [[33.33]], True),
    ([[33.333333333]], [[33]], False),       # not a small difference
    ([[33.33]], [[33.34]], False),
    ([[0.004]], [[0.0]], False),
    ([[0.1234]], [[0.12]], False),           # more than 1 %
    ([[1234.5]], [[1234]], False),
    ([[True]], [[1]], True),
])
def test_same_rows(a, b, same):
    assert (matching_columns(a, b) is not None) is same and (matching_columns(b, a) is not None) is same


@pytest.mark.parametrize("saved, got, columns", [
    ([[40]], [[7, 40]], [1]),
    ([["N", 30], ["S", 10]], [[10, "x", "S"], [30, "x", "N"]], [2, 0]),
    ([["N", 1], ["S", 2]], [["N", 2, 1], ["S", 1, 2]], [0, 2]),
    ([[7, 40]], [[40]], None),
    ([["N", 30]], [["N", 30, 1], ["N", 30, 2]], None),
])
def test_extra_columns_are_fine_missing_ones_are_not(saved, got, columns):
    assert matching_columns(saved, got) == columns


@pytest.mark.parametrize("question, wants", [("Top 10 customers by revenue", True), ("Products sorted by price", True), ("Customers ordered by name", True), ("The five largest orders", True),
                                            ("How many orders are there?", False), ("Orders by status", False), ("Revenue by month", False), ("Stop words", False)])
def test_when_the_order_counts(question, wants):
    assert wants_order(question) is wants


@pytest.mark.parametrize("saved, got, same", [
    ([["A", 9], ["B", 5], ["C", 1]], [["A", 9], ["B", 5], ["C", 1]], True),
    ([["A", 9], ["B", 5], ["C", 1]], [["C", 1], ["B", 5], ["A", 9]], False),
    ([["A", 9], ["C", 5], ["B", 5]], [["A", 9], ["B", 5], ["C", 5]], True),   # a tie may be either way round
    ([["B"], ["A"], ["C"]], [["A"], ["B"], ["C"]], False),
])
def test_same_order(saved, got, same):
    assert same_order(saved, got) is same


@pytest.fixture(scope="module")
def shop(api):  # noqa: F811
    """A sample shop of its own: other test files share the app's database."""
    def none():
        for s in api.get("/datasources").json():
            api.delete(f"/datasources/{s['id']}")
    none()
    assert api.put("/settings/providers/anthropic", json={"apiKey": fake_ai.KEY}).status_code == 200
    api.put("/settings/default-model", json={"model": "anthropic/claude-opus-5-6"})
    yield api.post("/datasources/sample").json()["id"]
    none()
    providers.remove("anthropic")
    db.execute("delete from preferences where key = 'defaultModel'")


# ── votes and what needs attention ────────────────────────────────────────


def result(status="ok", attempts=1, **more):
    return {"question": "Q", "status": status, "sql": "select 1", "attempts": [{"attempt": n + 1} for n in range(attempts)], **more}


def chat(api, ds, *results, cid=None, votes=(), others=()):  # noqa: F811
    cid = cid or uuid.uuid4().hex
    messages = []
    for i, r in enumerate(results):
        vote = {"vote": votes[i]} if i < len(votes) and votes[i] else {}
        messages += [{"id": f"q{i}", "role": "user", "text": f"Question {i}", **({"others": list(others)} if others else {})}, {"id": f"a{i}", "role": "assistant", "result": r, **vote}]
    assert api.put(f"/conversations/{cid}", json={"source": ds, "title": "T", "messages": messages}).status_code == 200
    return cid


def page(api, source=""):  # noqa: F811
    r = api.get("/quality", params={"source": source})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def clean(api, shop):  # noqa: F811
    db.execute("delete from conversations")
    return shop


DOWN = {"value": -1, "reason": "number", "note": "Tax is in it"}


def test_what_needs_attention(api, clean):  # noqa: F811
    cid = chat(api, clean, result(model="custom/test-model"), result("failed", 3, error="No column x"), result(attempts=2), result(attempts=3), result("clarification_needed"),
               result(steps=[{"tool": "run_sql", "error": "a"}, {"tool": "find_values", "error": "x"}, {"tool": "run_sql", "error": "b"}]), votes=[DOWN])
    p = page(api)
    assert [(a["id"], a["question"]) for a in p["attention"]] == [("a5", "Question 5"), ("a3", "Question 3"), ("a1", "Question 1"), ("a0", "Question 0")]
    first = p["attention"][-1]
    assert (first["chat"], first["source"], first["model"], first["vote"], first["reason"], first["note"], first["repairs"]) == (cid, clean, "custom/test-model", -1, "number", "Tax is in it", 0)
    assert (p["attention"][2]["error"], p["attention"][2]["status"], p["attention"][1]["repairs"]) == ("No column x", "failed", 2)
    assert (p["answers"], p["votes"], p["good"]) == (4, 1, 0)
    # A good vote says that the repairs came out right
    chat(api, clean, result(attempts=3), cid=cid, votes=[{"value": 1}])
    assert page(api)["attention"] == [] and page(api)["good"] == 1


def test_resolved_stays_away_until_voted_down_again(api, clean):  # noqa: F811
    cid = chat(api, clean, result(), votes=[DOWN])
    done = {"chat": cid, "id": "a0", "resolved": True}
    assert api.post("/quality/resolved", json=done).status_code == 204 and not page(api)["attention"]
    chat(api, clean, result(), result(), cid=cid, votes=[DOWN])
    assert not page(api)["attention"]  # the chat went on
    api.post("/quality/resolved", json={**done, "resolved": False})
    assert len(page(api)["attention"]) == 1
    api.post("/quality/resolved", json=done)
    chat(api, clean, result(), cid=cid, votes=[None])
    chat(api, clean, result(), cid=cid, votes=[DOWN])
    assert len(page(api)["attention"]) == 1
    assert api.post("/quality/resolved", json={**done, "id": "nope"}).status_code == 404


def test_an_answer_that_was_asked_again_or_deleted_is_gone(api, clean):  # noqa: F811
    cid = chat(api, clean, result(), result(), votes=[DOWN, DOWN])
    chat(api, clean, result(), cid=cid, votes=[DOWN])
    assert [a["id"] for a in page(api)["attention"]] == ["a0"]
    api.delete(f"/conversations/{cid}")
    assert page(api)["attention"] == [] and page(api)["votes"] == 0 and not db.rows("select * from answer")


def test_a_vote_does_not_move_the_chat(api, clean):  # noqa: F811
    first, second = chat(api, clean, result()), chat(api, clean, result())
    chat(api, clean, result(), cid=first, votes=[DOWN])
    assert [c["id"] for c in api.get("/conversations").json()] == [second, first]
    chat(api, clean, result(), result(), cid=first)
    assert [c["id"] for c in api.get("/conversations").json()] == [first, second]


def test_filter_by_source_and_several_sources(api, clean):  # noqa: F811
    chat(api, clean, result("failed"), others=["ds_other"])
    assert page(api, "ds_other")["attention"][0]["others"] == ["ds_other"]
    assert len(page(api, clean)["attention"]) == 1 and page(api, "ds_none")["attention"] == []


@pytest.mark.parametrize("vote", [{"value": 5}, {"value": -1, "reason": "rude"}, {"value": -1, "note": "x" * 1001}])
def test_a_vote_is_checked(api, clean, vote):  # noqa: F811
    r = api.put("/conversations/x", json={"source": clean, "title": "T", "messages": [{"id": "a", "role": "assistant", "result": result(), "vote": vote}]})
    assert r.status_code == 422


def test_a_disliked_answer_is_not_replayed(api, clean):  # noqa: F811
    sent = lambda: len(fake_ai.Handler.seen)  # noqa: E731
    r = ask(api, clean, "Which categories sell best of all?")[-1]["result"]
    assert r["model"] == "anthropic/claude-opus-5-6"
    before = sent()
    ask(api, clean, "Which categories sell best of all?")
    assert sent() == before + 1  # the summary; the query was known
    chat(api, clean, r, votes=[DOWN])
    before = sent()
    ask(api, clean, "Which categories sell best of all?")
    assert sent() == before + 2


def test_votes_and_notes_never_go_to_the_ai(api, clean):  # noqa: F811
    chat(api, clean, result(), votes=[{**DOWN, "note": "SECRET-NOTE"}])
    ask(api, clean, "Revenue by month please")
    assert "SECRET-NOTE" not in json.dumps(fake_ai.Handler.seen)


# ── verified questions ────────────────────────────────────────────────────

MONTHS = fake_ai.BY_MONTH


def verified(api, ds):  # noqa: F811
    return {v["question"]: v for s in page(api, ds)["verified"] for v in s["questions"]}


def save(api, ds, question, sql, **more):  # noqa: F811
    r = api.post(f"/datasources/{ds}/verified", json={"question": question, "sql": sql, **more})
    assert r.status_code == 204, r.text


def test_one(api, ds, question):  # noqa: F811
    r = api.post(f"/datasources/{ds}/verified/test", json={"question": question, "runId": uuid.uuid4().hex})
    assert r.status_code == 200, r.text
    return r.json()


test_one.__test__ = False


def test_edit_remove_and_hint(api, clean):  # noqa: F811
    save(api, clean, "Months?", MONTHS)
    save(api, clean, "All months?", MONTHS, replaces="Months?")
    assert "All months?" in verified(api, clean) and "Months?" not in verified(api, clean)
    assert api.request("DELETE", f"/datasources/{clean}/verified", json={"question": "All months?"}).status_code == 204
    assert "All months?" not in verified(api, clean)
    assert api.request("DELETE", f"/datasources/{clean}/verified", json={"question": "All months?"}).status_code == 404
    assert api.post(f"/datasources/{clean}/hints", json={"text": "Revenue is before tax"}).status_code == 204
    assert "Revenue is before tax" in api.get(f"/datasources/{clean}").json()["semanticYaml"]


def test_the_preview_only_reads(api, clean):  # noqa: F811
    body = {"sql": "select count(*) as n from orders", "runId": "p1"}
    r = api.post(f"/datasources/{clean}/verified/preview", json=body).json()
    assert r["columns"] == ["n"] and r["rows"][0][0] > 0
    for bad in ("delete from orders", "drop table orders", "insert into orders select * from orders"):
        assert api.post(f"/datasources/{clean}/verified/preview", json={**body, "sql": bad}).status_code == 400


def test_a_test_asks_again_and_compares(api, clean):  # noqa: F811
    q = "Revenue by month, verified"
    save(api, clean, q, MONTHS)
    assert verified(api, clean)[q]["test"] is None
    history = len(api.get(f"/datasources/{clean}/history").json())
    before = len(fake_ai.Handler.seen)
    t = test_one(api, clean, q)
    sent = fake_ai.Handler.seen[before:]
    assert t["status"] == "passed" and len(sent) == 1  # one request, and no summary
    assert MONTHS not in json.dumps(sent)  # it is not shown the answer
    assert len(api.get(f"/datasources/{clean}/history").json()) == history
    assert test_one(api, clean, q)["status"] == "passed" and len(fake_ai.Handler.seen) == before + 2  # asked, not replayed
    kept = verified(api, clean)[q]["test"]
    assert (kept["status"], kept["model"]) == ("passed", "anthropic/claude-opus-5-6") and kept["at"]
    # Another query: the last test says nothing about it any more
    save(api, clean, q, "select 1 as wrong")
    assert verified(api, clean)[q]["test"] is None
    t = test_one(api, clean, q)
    assert (t["status"], t["expected"]["rows"]) == ("different", [[1]]) and t["actual"]["columns"] == ["month", "revenue"]
    api.request("DELETE", f"/datasources/{clean}/verified", json={"question": q})
    assert not db.rows("select * from verified_test where question = ?", q.casefold())


def test_a_test_that_cannot_pass(api, clean):  # noqa: F811
    save(api, clean, "Help me with this", MONTHS)
    t = test_one(api, clean, "Help me with this")
    assert t["status"] == "failed" and "Do you mean revenue" in t["message"]
    save(api, clean, "Nothing here?", "select * from orders where 1 = 0")
    save(api, clean, "All the rows?", "select o.order_id, p.product_id from orders o cross join products p")
    before = len(fake_ai.Handler.seen)
    assert [test_one(api, clean, q)["status"] for q in ("Nothing here?", "All the rows?")] == ["skipped", "skipped"]
    assert len(fake_ai.Handler.seen) == before  # not worth a request
    assert api.post(f"/datasources/{clean}/verified/test", json={"question": "Never saved", "runId": "x"}).status_code == 404


def test_personal_data_in_a_test(api, clean):  # noqa: F811
    was = api.get(f"/datasources/{clean}").json()["semanticYaml"]
    cat = catalog.parse(was)
    try:
        save(api, clean, "Top customers and cities", fake_ai.TOP_CUSTOMERS)
        cat = catalog.parse(api.get(f"/datasources/{clean}").json()["semanticYaml"])
        cat["tables"]["customers"]["columns"]["customer_name"]["pii"] = "mask"
        assert api.patch(f"/datasources/{clean}", json={"semanticYaml": catalog.dump(cat)}).status_code == 200
        t = test_one(api, clean, "Top customers and cities")
        assert t["status"] == "passed" and "customer_name" in t["message"]
        assert {r[0] for r in t["expected"]["rows"]} == {"***"}
        cat["tables"]["customers"]["columns"]["customer_name"]["pii"] = "exclude"
        api.patch(f"/datasources/{clean}", json={"semanticYaml": catalog.dump(cat)})
        before = len(fake_ai.Handler.seen)
        assert test_one(api, clean, "Top customers and cities")["status"] == "skipped" and len(fake_ai.Handler.seen) == before
    finally:
        api.patch(f"/datasources/{clean}", json={"semanticYaml": was})


def test_a_stopped_test_keeps_the_last_one(api, clean):  # noqa: F811
    save(api, clean, "Revenue by month, stopped", MONTHS)
    test_one(api, clean, "Revenue by month, stopped")
    api.post("/cancel/early")
    r = api.post(f"/datasources/{clean}/verified/test", json={"question": "Revenue by month, stopped", "runId": "early"})
    assert r.json()["detail"]["code"] == "CANCELLED" and verified(api, clean)["Revenue by month, stopped"]["test"]["status"] == "passed"


def test_a_test_never_moves_to_another_provider(api, clean):  # noqa: F811
    save(api, clean, "Revenue by month, local", MONTHS)
    was = api.get(f"/datasources/{clean}").json()["settings"]
    api.patch(f"/datasources/{clean}", json={"settings": {**was, "answers": {"llmConfigId": "custom/gone-model"}}})
    try:
        before = len(fake_ai.Handler.seen)
        r = api.post(f"/datasources/{clean}/verified/test", json={"question": "Revenue by month, local", "runId": "m"})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "MODEL_GONE" and len(fake_ai.Handler.seen) == before
    finally:
        api.patch(f"/datasources/{clean}", json={"settings": was})


# ── data from version 1.0.0 ───────────────────────────────────────────────


def test_data_of_the_first_version_opens_and_nothing_is_lost(home):  # noqa: F811
    old = sqlite3.connect(home / "app.db", isolation_level=None)
    old.executescript(f"begin; {db.MIGRATIONS[0]}; pragma user_version = 1; commit;")
    old.execute("insert into datasources (id, tenant_id, name, connector, status, created_at, updated_at) values ('ds_1', 'local', 'Shop', 'files', 'Connected', 'x', 'x')")
    long_ago = "2020-01-01T00:00:00+00:00"
    messages = [{"id": "q", "role": "user", "text": "How many?"}, {"id": "a", "role": "assistant", "result": result("failed", 3, error="No")}]
    old.execute("insert into conversations values ('c1', 'ds_1', 'How many?', ?, 0, ?, ?)", (json.dumps(messages), long_ago, long_ago))
    before = {t: old.execute(f"select * from {t}").fetchall() for t in ("datasources", "conversations")}
    old.close()
    shutil.copyfile(home / "app.db", home / "before.db")

    db.open_checked()
    p = quality_repo.answers("")
    assert [(a["question"], a["at"]) for a in p["attention"]] == [("How many?", long_ago)] and p["answers"] == 0  # not one of the last 30 days
    assert {t: [tuple(r) for r in db.connection().execute(f"select * from {t}")] for t in before} == before
    assert db.connection().execute("pragma user_version").fetchone()[0] == 1  # version 1.0.0 can still open it
    datasource_repo.delete("local", "ds_1")
    assert not db.rows("select * from answer") and not db.rows("select * from conversations")
    forget(home)
