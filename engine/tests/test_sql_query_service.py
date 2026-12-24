"""SqlQueryService with fake ports: no database, no AI provider."""
import json
import os
import sys
import pathlib

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("DATASOURCE_SECRET_KEY", "")

from adapters.factory import get_adapter  # noqa: E402
from domain.models import Column, ConnectionConfig, Table, TestResult  # noqa: E402
from domain.ports import DatabaseAdapter  # noqa: E402
from llm import providers  # noqa: E402
from service import sql_query_service as sqs  # noqa: E402


@pytest.fixture(autouse=True)
def no_provider():
    """These tests use made-up models and a fake AI."""
    for p in providers.PROVIDERS:
        providers.remove(p)


YAML = """
database: shop
tables:
  orders:
    description: One row per order
    columns:
      id: {description: Order id}
      total: {description: Order value in INR}
"""


class FakeAdapter(DatabaseAdapter):
    connector, dialect_name, sqlglot_dialect = "postgres", "PostgreSQL", "postgres"

    def __init__(self, fail_first=False):
        super().__init__(ConnectionConfig())
        self.ran, self.fail_first = [], fail_first

    def test(self):
        return TestResult(ok=True, steps=[])

    def introspect(self):
        return [Table(id="public.orders", schema="public", name="orders", kind="table", rowCount=2,
                      columns=[Column("id", "integer", "integer"), Column("total", "numeric", "decimal")])]

    def run_readonly(self, query, max_rows, timeout_ms=None):
        self.ran.append(query)
        if self.fail_first and len(self.ran) == 1:
            raise RuntimeError('column "amount" does not exist')
        return {"columns": ["sum"], "rows": [[42]], "rowCount": 1, "truncated": False, "elapsedMs": 1}

    def default_schema(self):
        return "public"


class FakeLLM:
    def __init__(self, replies):
        self.replies, self.calls, self.configs = list(replies), [], []

    def complete(self, tenant_id, messages, max_tokens=None, llm_config_id=None):
        self.calls.append(messages)
        self.configs.append(llm_config_id)
        return self.replies.pop(0)

    from llm.client import LlmClient
    parse_json = staticmethod(LlmClient.parse_json)


class FakeRepo:
    logged = []
    settings: dict = {}

    def get(self, tenant_id, ds_id):
        return {"id": ds_id, "name": "Shop", "connector": "postgres", "status": "Connected", "config": {},
                "secret": None, "semantic_yaml": YAML, "tables": ["public.orders"], "settings": self.settings}

    def log_query(self, *a):
        self.logged.append(a)


def service(adapter, replies):
    s = sqs.SqlQueryService(repo=FakeRepo(), llm=FakeLLM(replies))
    s.get_connection = staticmethod(lambda connector, cfg: adapter)
    return s


def test_factory_picks_adapter_per_engine():
    names = {c: type(get_adapter(c, ConnectionConfig())).__name__ for c in ("postgres", "mysql", "mariadb", "mongodb", "files")}
    assert names == {"postgres": "PostgresAdapter", "mysql": "MySQLAdapter", "mariadb": "MariaDBAdapter",
                     "mongodb": "MongoAdapter", "files": "FilesAdapter"}


def test_query_self_corrects_and_summarises():
    a = FakeAdapter(fail_first=True)
    s = service(a, [json.dumps({"sql": "select sum(amount) from orders"}),
                    json.dumps({"sql": "select sum(total) from orders"}),
                    "Total is **42**.\nNext: By month | Top customers?"])
    r = s.query("t1", "ds1", "total sales?")
    assert r["status"] == "ok" and r["answer"] == "Total is **42**."
    assert r["followUps"] == ["By month", "Top customers?"]
    assert len(r["attempts"]) == 2 and "amount" in r["attempts"][0]["error"]
    assert r["sql"].endswith("LIMIT 5000") and a.ran[-1].endswith("LIMIT 5001")


def test_guard_blocks_tables_outside_semantic_layer():
    a = FakeAdapter()
    s = service(a, [json.dumps({"sql": "select * from secrets"})] * 3)
    r = s.query("t1", "ds1", "show secrets", summarize=False)
    assert r["status"] == "failed" and not a.ran and "disallowed" in r["error"]


def test_clarification_passes_through():
    s = service(FakeAdapter(), [json.dumps({"clarification": "Which year?"})])
    assert s.query("t1", "ds1", "sales?")["status"] == "clarification_needed"


def test_suggestions_verified_first_then_ai_topics_cached():
    llm_reply = json.dumps({"topics": [{"name": "Sales", "questions": ["Total sales this year", "Top 5 customers"]}]})
    s = service(FakeAdapter(), [llm_reply])
    s.get_database = lambda t, i: sqs.DataSource(id=i, tenant_id=t, name="x", connector="postgres", status="Connected",
        connection=ConnectionConfig(), semantic_yaml=YAML + "verified_queries:\n  - question: How many orders?\n    sql: select count(*) from orders\n",
        tables=[], settings={}, row={})
    first = s.suggestions("t1", "ds9")
    assert [t["name"] for t in first["topics"]][:1] == ["Verified"] and not first["fromAi"] and not s.generator.llm.calls  # nothing is sent unasked
    out = s.suggest("t1", "ds9")
    assert [t["name"] for t in out["topics"]] == ["Verified", "Sales"]
    assert out["topics"][0]["questions"] == ["How many orders?"]
    assert s.suggestions("t1", "ds9") == out  # kept: no LLM reply is left


def test_same_question_reuses_the_sql_that_worked():
    a = FakeAdapter()
    s = service(a, [json.dumps({"sql": "select sum(total) from orders"})])  # one reply: a second LLM call would fail
    first = s.query("t1", "ds1", "total sales?", summarize=False)
    second = s.query("t1", "ds1", "total sales?", summarize=False)
    assert first["status"] == second["status"] == "ok"
    assert first["sql"] == second["sql"] and len(s.generator.llm.calls) == 1
    assert len(a.ran) == 2  # the query still runs each time, so the rows stay live


def test_every_llm_call_uses_the_data_sources_config():
    s = service(FakeAdapter(fail_first=True), [json.dumps({"sql": "select sum(amount) from orders"}),
                                               json.dumps({"sql": "select sum(total) from orders"}), "Total is 42."])
    s.repo.settings = {"answers": {"llmConfigId": "c9"}}
    assert s.query("t1", "ds1", "total sales?")["status"] == "ok"
    assert s.generator.llm.configs == ["c9", "c9", "c9"]


def test_source_saved_before_llm_choice_uses_the_workspace_default():
    s = service(FakeAdapter(), [json.dumps({"sql": "select sum(total) from orders"}), "Total is 42."])
    s.repo.settings = {"answers": {"model": "claude-opus"}}
    s.query("t1", "ds1", "total sales?")
    assert s.generator.llm.configs == [None, None]


def test_switching_the_llm_does_not_reuse_the_old_models_sql():
    s = service(FakeAdapter(), [json.dumps({"sql": "select sum(total) from orders"}),
                                json.dumps({"sql": "select sum(total) from orders"})])
    s.repo.settings = {"answers": {"llmConfigId": "c1"}}
    s.query("t1", "ds1", "total sales?", summarize=False)
    s.repo.settings = {"answers": {"llmConfigId": "c2"}}
    s.query("t1", "ds1", "total sales?", summarize=False)
    assert s.generator.llm.configs == ["c1", "c2"]


def test_unreadable_reply_is_shown_to_the_model_on_retry():
    s = service(FakeAdapter(), ["Sure! Here is your query.", json.dumps({"sql": "select sum(total) from orders"})])
    assert s.query("t1", "ds1", "total sales?", summarize=False)["status"] == "ok"
    bad, error = s.generator.llm.calls[1][-2:]
    assert bad == {"role": "assistant", "content": "Sure! Here is your query."} and "not JSON" in error["content"]


def test_the_sources_currency_is_in_the_sql_and_summary_prompts():
    s = service(FakeAdapter(), [json.dumps({"sql": "select sum(total) from orders"}), "Total is $42."])
    s.repo.settings = {"currency": "USD", "instructions": "Fiscal year starts in April."}
    s.query("t1", "ds1", "total sales?")
    sql, summary = (c[0]["content"] for c in s.generator.llm.calls)
    assert "Money amounts are in USD.\nFiscal year starts in April." in sql and "Money amounts are in USD:" in summary
