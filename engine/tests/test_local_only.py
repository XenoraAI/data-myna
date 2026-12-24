"""Sources set to a local model: nothing about them goes to a cloud provider before the person agrees."""

import pytest

from llm import client, providers
from repository import db
from routers.app import agent
from test_agent_service import ToolLLM
from test_cross_sources import CRM, SHOP, ai, api, ask, confirm, files, plan  # noqa: F401  (fixtures)

LOCAL = "custom/llama"


@pytest.fixture
def mixed(api, tmp_path, monkeypatch):  # noqa: F811
    """The first source answers with Claude, the second is set to the local model."""
    providers.save("anthropic", "k", "", [])
    providers.save("openai", "k", "", [])
    providers.save("custom", "", "http://localhost:1/v1", ["llama"])
    ids = (files(api, tmp_path, "Crm", CRM, answers={"llmConfigId": "anthropic/claude-sonnet-5-6"}),
           files(api, tmp_path, "Shop", SHOP, answers={"llmConfigId": LOCAL}))
    confirm(api, ids)
    yield ids
    for i in ids:
        api.delete(f"/datasources/{i}")
    for p in ("anthropic", "openai", "custom"):
        providers.remove(p)


@pytest.fixture
def models(ai, monkeypatch):  # noqa: F811
    """The model of every call."""
    used, complete = [], ai.complete

    def spy(tenant_id, messages, max_tokens=None, llm_config_id=None):
        used.append(llm_config_id)
        return complete(tenant_id, messages, max_tokens, llm_config_id)
    monkeypatch.setattr(ai, "complete", spy)
    return used


def model_of(api, i, ref):  # noqa: F811
    s = api.get(f"/datasources/{i}").json()["settings"]
    assert api.patch(f"/datasources/{i}", json={"settings": {**s, "answers": {"llmConfigId": ref}}}).status_code == 200


def test_nothing_is_sent_before_the_person_chooses(api, ai, models, mixed):  # noqa: F811
    out = ask(api, mixed)["result"]
    assert out["status"] == "model_needed" and models == [] and "rows" not in out
    assert [s["id"] for s in out["localOnly"]] == [mixed[1]] and out["localModel"] == LOCAL
    assert out["cloud"] == {"provider": "anthropic", "name": "Anthropic", "model": "anthropic/claude-sonnet-5-6"}


@pytest.mark.parametrize("provider, model", [("anthropic", "anthropic/claude-sonnet-5-6"), ("custom", LOCAL)])
def test_the_choice_decides_the_model_of_every_call(api, ai, models, mixed, provider, model):  # noqa: F811
    ai.replies = [plan(mixed)]
    out = ask(api, mixed, sendTo={"provider": provider, "sources": [mixed[1]]})["result"]
    assert out["status"] == "ok" and models == [model, model]


def test_a_yes_covers_only_that_provider_and_those_sources(api, ai, models, mixed):  # noqa: F811
    yes = {"provider": "anthropic", "sources": [mixed[1]]}
    for bad in ({**yes, "sources": []}, {**yes, "sources": [mixed[0]]}, {**yes, "provider": "openai"}):
        assert ask(api, mixed, sendTo=bad)["result"]["status"] == "model_needed"
    model_of(api, mixed[0], "openai/gpt-6-luna")
    out = ask(api, mixed, sendTo=yes)["result"]
    assert out["status"] == "model_needed" and out["cloud"]["provider"] == "openai" and models == []


def test_the_default_model_counts_as_the_choice_of_a_source_without_its_own(api, ai, models, mixed):  # noqa: F811
    model_of(api, mixed[1], None)
    api.put("/settings/default-model", json={"model": LOCAL})
    try:
        assert ask(api, mixed)["result"]["status"] == "model_needed"
        api.put("/settings/default-model", json={"model": "openai/gpt-6-luna"})
        ai.replies = [plan(mixed)]
        assert ask(api, mixed)["result"]["status"] == "ok"  # nobody asked for a local model
    finally:
        db.execute("delete from preferences where key = 'defaultModel'")


def test_a_local_first_source_uses_its_own_model(api, ai, models, mixed):  # noqa: F811
    ids = mixed[::-1]
    ai.replies = [plan(mixed)]
    assert ask(api, ids)["result"]["status"] == "ok" and set(models) == {LOCAL}


def test_a_local_model_that_is_gone_does_not_become_a_cloud_one(api, ai, models, mixed):  # noqa: F811
    providers.remove("custom")
    for ids in (mixed, mixed[::-1]):
        out = ask(api, ids, sendTo={"provider": "custom", "sources": [mixed[1]]})["result"]
        assert out["status"] == "model_needed" and out["localModel"] is None and models == []


# ── one source, and its local model is gone ───────────────────────────────

@pytest.fixture(params=["server removed", "model gone", "as the default"])
def gone(api, mixed, request):  # noqa: F811
    """A source set to a local model that is not there any more, while Claude and GPT are connected."""
    if request.param == "model gone":
        providers.save("custom", "", "http://localhost:1/v1", ["other"])
    else:
        providers.remove("custom")
    if request.param == "as the default":
        model_of(api, mixed[1], None)
        db.set_preference("defaultModel", LOCAL)
    yield mixed[1]
    db.execute("delete from preferences where key = 'defaultModel'")


@pytest.fixture
def calls(monkeypatch):
    """Whatever reaches a provider, at the lowest level that every AI call goes through."""
    sent = []

    def spy(*a, **k):
        sent.append(a)
        raise RuntimeError("no provider in this test")
    monkeypatch.setattr(client, "_openai", spy)
    monkeypatch.setattr(client, "_anthropic", spy)
    return sent


@pytest.mark.parametrize("body", [{}, {"mode": "agent"}, {"question": "Predict sales for next month"},
                                  {"history": [{"question": "Sales?", "sql": "select 1"}]}])
def test_a_chat_asks_before_it_leaves_the_local_model(api, calls, gone, body):  # noqa: F811
    out = ask(api, (gone,), **body)["result"]
    assert out["status"] == "model_needed" and calls == []
    assert out["localOnly"][0]["id"] == gone and out["cloud"]["provider"] == "anthropic"
    assert out["localModel"] in (None, "custom/other")


@pytest.mark.parametrize("mode", ["quick", "agent"])
def test_after_a_yes_every_call_uses_that_provider(api, ai, models, monkeypatch, gone, mode):  # noqa: F811
    sql = "select count(*) as n from shop"
    llm = ToolLLM([[("run_sql", {"sql": sql, "purpose": "x"})], [("final_answer", {"answer": "**4**", "sql": sql, "assumptions": []})]])
    monkeypatch.setattr(agent, "llm", llm)
    ai.replies = [{"sql": sql}]
    out = ask(api, (gone,), mode=mode, question=f"How many, {mode}?", sendTo={"provider": "anthropic", "sources": [gone]})["result"]
    used = set(models) | set(llm.configs)
    assert out["status"] == "ok" and out["rows"] == [[4]] and len(used) == 1 and used.pop().startswith("anthropic/")
    assert ask(api, (gone,), mode=mode, sendTo={"provider": "openai", "sources": [gone]})["result"]["status"] == "model_needed"


def test_nothing_else_leaves_the_local_model(api, calls, gone):  # noqa: F811
    assert api.get(f"/datasources/{gone}/suggestions").json()["topics"] and calls == []
    r = api.post(f"/datasources/{gone}/suggestions", json={"runId": "s"})
    assert r.status_code == 400 and "local model llama" in r.text
    for body in ({"action": "write", "prompt": "Sales by client"}, {"action": "explain", "sql": "select 1"}, {"action": "fix", "sql": "select x", "error": "no x"}):
        r = api.post(f"/datasources/{gone}/assist", json={**body, "runId": "a"})
        assert r.status_code == 400 and "local model llama" in r.text and "Anthropic" in r.text and "Shop" in r.text, r.text
    r = api.patch(f"/datasources/{gone}", json={"tables": ["main.shop"], "enrich": True})
    assert r.status_code == 200 and "local model llama" in r.json()["enrichError"] and "Shop" in r.json()["enrichError"]
    assert calls == []


def test_the_lowest_level_refuses_too(gone):
    with pytest.raises(providers.ModelGone):
        providers.resolve(None if db.preference("defaultModel") else LOCAL)


def test_a_model_that_works_is_used_without_a_question(api, ai, models, mixed):  # noqa: F811
    ai.replies = [{"sql": "select count(*) as n from shop"}]
    assert ask(api, (mixed[1],), question="How many rows?")["result"]["status"] == "ok" and set(models) == {LOCAL}


def test_another_local_model_is_used_when_there_is_no_cloud_one(api, ai, models, mixed):  # noqa: F811
    providers.save("custom", "", "http://localhost:1/v1", ["other"])
    providers.remove("anthropic")
    providers.remove("openai")
    ai.replies = [{"sql": "select count(*) as m from shop"}]
    assert ask(api, (mixed[1],), question="How many are there?")["result"]["status"] == "ok" and set(models) == {"custom/other"}


@pytest.mark.parametrize("remove_first", [True, False])
def test_a_first_cloud_key_does_not_take_over_from_the_local_model(api, calls, monkeypatch, mixed, remove_first):  # noqa: F811
    """The local model was the default only because there was nothing else."""
    model_of(api, mixed[1], None)
    providers.remove("anthropic")
    providers.remove("openai")
    monkeypatch.setattr(client, "check_key", lambda *a: ["m"])
    try:
        if remove_first:
            api.delete("/settings/providers/custom")
        now = api.put("/settings/providers/anthropic", json={"apiKey": "k"}).json()
        assert now["defaultModel"] == LOCAL
        if remove_first:
            assert ask(api, (mixed[1],))["result"]["status"] == "model_needed" and calls == []
    finally:
        db.execute("delete from preferences where key = 'defaultModel'")


# ── a cloud provider that is not connected any more ───────────────────────

@pytest.fixture(params=["its own model", "the default", "the default, never chosen"])
def lost(api, tmp_path, monkeypatch, request):  # noqa: F811
    """A source that Claude answered. Its key was removed in Settings, and GPT is connected."""
    providers.save("anthropic", "k", "", [])
    providers.save("openai", "k", "", [])
    own = request.param == "its own model"
    if own:
        db.set_preference("defaultModel", "openai/gpt-6-luna")
    if request.param == "the default":
        db.set_preference("defaultModel", "anthropic/claude-sonnet-5-6")
    i = files(api, tmp_path, "Shop", SHOP, answers={"llmConfigId": "anthropic/claude-sonnet-5-6" if own else None})
    api.delete("/settings/providers/anthropic")
    yield i
    api.delete(f"/datasources/{i}")
    db.execute("delete from preferences where key = 'defaultModel'")
    for p in ("openai", "anthropic", "custom"):
        providers.remove(p)


@pytest.mark.parametrize("mode", ["quick", "agent"])
def test_a_removed_cloud_key_does_not_move_a_source_to_another_provider(api, calls, lost, mode):  # noqa: F811
    out = ask(api, (lost,), mode=mode)["result"]
    assert out["status"] == "model_needed" and calls == [] and out["cloud"]["provider"] == "openai"
    assert out["localOnly"][0]["gone"] and "Claude" in out["localOnly"][0]["model"] and "Anthropic" in out["localOnly"][0]["model"]
    r = api.post(f"/datasources/{lost}/assist", json={"action": "explain", "sql": "select 1", "runId": "a"})
    assert r.status_code == 400 and "Anthropic" in r.text and "OpenAI" in r.text and calls == []


def test_after_a_yes_the_other_provider_answers(api, ai, models, lost):  # noqa: F811
    ai.replies = [{"sql": "select count(*) as n from shop"}]
    out = ask(api, (lost,), question="How many now?", sendTo={"provider": "openai", "sources": [lost]})["result"]
    assert out["status"] == "ok" and len(models) and all(m.startswith("openai/") for m in models)


def test_a_local_model_does_not_take_over_unasked_either(api, ai, models, lost):  # noqa: F811
    providers.remove("openai")
    providers.save("custom", "", "http://localhost:1/v1", ["llama"])
    out = ask(api, (lost,))["result"]
    if out["status"] == "ok":  # the default was the local one
        pytest.fail("not asked")
    assert out["status"] == "model_needed" and out["cloud"] is None and out["localModel"] == LOCAL and models == []
    ai.replies = [{"sql": "select count(*) as n from shop"}]
    assert ask(api, (lost,), question="And how many?", sendTo={"provider": "custom", "sources": [lost]})["result"]["status"] == "ok" and set(models) == {LOCAL}


def test_a_new_provider_does_not_become_the_default_of_the_others(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(client, "check_key", lambda *a: [])
    try:
        assert api.put("/settings/providers/openai", json={"apiKey": "k"}).json()["defaultModel"].startswith("openai/")
        assert api.put("/settings/providers/anthropic", json={"apiKey": "k"}).json()["defaultModel"].startswith("openai/")
    finally:
        db.execute("delete from preferences where key = 'defaultModel'")
        for p in ("openai", "anthropic"):
            providers.remove(p)
