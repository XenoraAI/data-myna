"""Describe with AI: fills what is empty, saves it, and never touches what a person wrote, also when they write meanwhile."""
import json
import threading
import time

import pytest
import yaml

from llm import providers
from routers.app import sources
from test_cross_sources import SHOP, api, files  # noqa: F401  (fixtures)

GEN = {"description": "One row per sale.", "synonyms": ["sales"], "columns": {"client": "Who bought.", "amount": "Order value.", "buyer": "Mail address."}}


class Ai:
    """Runs `meanwhile` while the AI is busy."""
    def __init__(self, meanwhile=lambda: None):
        self.meanwhile, self.prompts = meanwhile, []

    def complete(self, tenant_id, messages, max_tokens=None, llm_config_id=None):
        self.prompts.append(messages[-1]["content"])
        self.meanwhile()
        return json.dumps({"tables": {"shop": GEN}})

    parse_json = staticmethod(lambda raw, keys: json.loads(raw))


@pytest.fixture
def shop(api, tmp_path):  # noqa: F811
    i = files(api, tmp_path, "Shop", SHOP)
    write(api, i, description="", client="")
    yield i
    api.delete(f"/datasources/{i}")


def read(api, i):  # noqa: F811
    return yaml.safe_load(api.get(f"/datasources/{i}").json()["semanticYaml"])["tables"]["shop"]


def write(api, i, description=None, **columns):  # noqa: F811
    cat = yaml.safe_load(api.get(f"/datasources/{i}").json()["semanticYaml"])
    if description is not None:
        cat["tables"]["shop"]["description"] = description
    for c, text in columns.items():
        cat["tables"]["shop"]["columns"][c] = text if isinstance(text, dict) else {"description": text}
    assert api.patch(f"/datasources/{i}", json={"semanticYaml": yaml.safe_dump(cat)}).status_code == 200


def describe(api, i, run="d"):  # noqa: F811
    return api.post(f"/datasources/{i}/describe", json={"runId": run})


def test_only_empty_descriptions_are_filled_and_saved(api, monkeypatch, shop):  # noqa: F811
    write(api, shop, client="My own words")
    monkeypatch.setattr(sources.enricher, "llm", Ai())
    out = describe(api, shop).json()
    assert out["described"] == [{"table": "shop", "itself": True, "columns": ["amount", "buyer"]}] and out["complete"]
    now = read(api, shop)
    assert now["columns"]["client"]["description"] == "My own words" and now["columns"]["amount"]["description"] == "Order value."
    assert yaml.safe_load(out["semanticYaml"])["tables"]["shop"] == now and out["semanticCoverage"] == 100


def test_nothing_to_describe_says_so_without_asking_the_ai(api, monkeypatch, shop):  # noqa: F811
    write(api, shop, "Sales", client="a", amount="b", buyer="c")
    monkeypatch.setattr(sources.enricher, "llm", ai := Ai())
    out = describe(api, shop).json()
    assert out["described"] == [] and out["complete"] and ai.prompts == []


def test_what_a_person_writes_meanwhile_stays(api, monkeypatch, shop):  # noqa: F811
    monkeypatch.setattr(sources.enricher, "llm", Ai(lambda: write(api, shop, "Written meanwhile", client="Mine")))
    out = describe(api, shop).json()
    now = read(api, shop)
    assert (now["description"], now["columns"]["client"]["description"], now["columns"]["amount"]["description"]) == ("Written meanwhile", "Mine", "Order value.")
    assert out["described"] == [{"table": "shop", "itself": False, "columns": ["amount", "buyer"]}]


def test_cancel_changes_nothing(api, monkeypatch, shop):  # noqa: F811
    busy = threading.Event()
    monkeypatch.setattr(sources.enricher, "llm", Ai(lambda: (busy.set(), time.sleep(0.5))))
    before, out = read(api, shop), {}
    t = threading.Thread(target=lambda: out.update(r=describe(api, shop, "stop-me")))
    t.start()
    assert busy.wait(5) and api.post("/cancel/stop-me").json()["cancelled"]
    t.join()
    assert out["r"].json()["detail"]["code"] == "CANCELLED" and read(api, shop) == before
    assert api.get(f"/datasources/{shop}").json()["status"] == "Connected"


def test_a_failure_says_why(api, monkeypatch, shop):  # noqa: F811
    monkeypatch.setattr(providers, "default_model", lambda: None)
    r = describe(api, shop)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "LLM_NOT_SET_UP" and r.json()["detail"]["hint"]


def test_hidden_columns_and_personal_values_stay_here(api, monkeypatch, shop):  # noqa: F811
    write(api, shop, buyer={"pii": "exclude"}, client={"pii": "mask", "values": {"secret-1": "x"}})
    monkeypatch.setattr(sources.enricher, "llm", ai := Ai())
    out = describe(api, shop).json()
    assert "buyer" not in ai.prompts[0] and "secret-1" not in ai.prompts[0]
    assert "buyer" not in out["described"][0]["columns"] and out["complete"]
    assert read(api, shop)["columns"]["client"]["values"] == {"secret-1": "x"}
