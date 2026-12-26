"""The engine from the outside: HTTP in, real SQLite and DuckDB, and a fake AI provider over real HTTP."""
import json
import threading
import time
import uuid

import fake_ai
import pytest
from conftest import One
from fastapi.testclient import TestClient

import main
from common import config
from llm import providers
from domain.errors import ConnectorError
from repository import db

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture(scope="module")
def ai():
    server = fake_ai.start()
    url = f"http://127.0.0.1:{server.server_port}"
    real = {p: providers.PROVIDERS[p]["base_url"] for p in ("anthropic", "openai")}
    providers.PROVIDERS["anthropic"]["base_url"] = url
    providers.PROVIDERS["openai"]["base_url"] = f"{url}/v1"
    yield url
    for p, address in real.items():
        providers.PROVIDERS[p]["base_url"] = address
    server.shutdown()


@pytest.fixture(scope="module")
def api(ai):
    with TestClient(main.app, headers=AUTH) as client:
        yield client


@pytest.fixture(scope="module")
def shop(api):
    assert api.put("/settings/providers/anthropic", json={"apiKey": fake_ai.KEY}).status_code == 200
    r = api.post("/datasources/sample")
    assert r.status_code == 201, r.text
    return r.json()["id"]


def ask(api, ds, question, **body):
    r = api.post(f"/datasources/{ds}/ask", json={"question": question, "runId": uuid.uuid4().hex, **body})
    return [json.loads(line) for line in r.text.splitlines()]


def test_only_the_app_gets_in(api):
    assert TestClient(main.app).get("/datasources").status_code == 401
    assert TestClient(main.app, headers={"Authorization": "Bearer wrong"}).get("/health").status_code == 401
    pre = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    ok = TestClient(main.app).options("/datasources", headers={"Origin": "app://app", **pre})
    assert ok.headers["access-control-allow-origin"] == "app://app"
    assert "access-control-allow-origin" not in TestClient(main.app).options("/datasources", headers={"Origin": "https://evil.example", **pre}).headers


def test_keys_are_checked_encrypted_and_never_returned(api, ai):
    bad = api.put("/settings/providers/anthropic", json={"apiKey": "wrong"})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "LLM_KEY"
    good = api.put("/settings/providers/anthropic", json={"apiKey": fake_ai.KEY})
    assert good.json()["defaultModel"] == "anthropic/claude-opus-5-6"
    assert fake_ai.KEY not in good.text
    assert fake_ai.KEY.encode() not in config.APP_DB.read_bytes() + (config.DATA_DIR / "app.db-wal").read_bytes()


@pytest.mark.parametrize("model", ["anthropic/claude-opus-5-6", "anthropic/claude-haiku-5-5", "openai/gpt-6.1-terra"])
def test_a_question_becomes_rows_and_an_answer(api, shop, model):
    api.put("/settings/providers/openai", json={"apiKey": fake_ai.KEY})
    api.put("/settings/default-model", json={"model": model})
    fake_ai.Handler.seen.clear()
    [ev] = ask(api, shop, f"Which categories sell best? ({model})")
    res = ev["result"]
    assert res["status"] == "ok" and len(res["rows"]) == 4 and res["columns"] == ["category", "revenue"]
    assert "**" in res["answer"] and res["followUps"]
    sent = fake_ai.Handler.seen[0]
    assert sent["model"] == model.split("/")[1] and "temperature" not in sent
    assert ("fallbacks" in sent) == (model == "anthropic/claude-opus-5-6")


@pytest.mark.parametrize("model", ["anthropic/claude-opus-5-6", "openai/gpt-6.1-terra"])
def test_investigate_and_predict(api, shop, model):
    api.put("/settings/default-model", json={"model": model})
    events = ask(api, shop, "Why is revenue up?", mode="agent")
    assert [e["type"] for e in events] == ["step", "step", "step", "result"], events
    assert "Mumbai" in events[0]["step"]["summary"]
    assert events[-1]["result"]["status"] == "ok" and events[-1]["result"]["rows"]
    events = ask(api, shop, "Predict revenue for the next 3 months")
    assert events[-1]["result"]["escalated"] and len(events[-1]["result"]["forecasts"][0]["forecast"]) == 3


def test_a_failing_query_is_repaired_and_a_vague_one_asks_back(api, shop):
    [ev] = ask(api, shop, "Write it badly first")
    assert ev["result"]["status"] == "ok" and len(ev["result"]["attempts"]) == 2
    [ev] = ask(api, shop, "help me")
    assert ev["result"]["status"] == "clarification_needed"


def test_stop_ends_a_question(api, shop):
    got = []
    t = threading.Thread(target=lambda: got.extend(ask(api, shop, "slow revenue please", runId="r1")))
    t.start()
    time.sleep(0.7)
    assert api.post("/cancel/r1").json() == {"cancelled": True}
    t.join()
    assert got[-1]["type"] == "error" and got[-1]["code"] == "CANCELLED"
    assert api.get(f"/datasources/{shop}").json()["status"] == "Connected"


def run(api, ds, sql, **kw):
    return One(api.post(f"/datasources/{ds}/run", json={"sql": sql, "runId": "q1", **kw}))


def test_editor_runs_reads_and_nothing_else(api, shop):
    r = run(api, shop, "select version(), count(*) from orders").json()
    assert r["rows"][0][1] == 6000
    r = run(api, shop, "select * from orders", maxRows=10).json()
    assert r["rowCount"] == 10
    assert run(api, shop, "select * from range(3)").json()["rowCount"] == 3
    for sql in ("copy orders to '/tmp/x.csv'", "select * from read_csv('/etc/passwd')",
                "select * from '/etc/passwd'", "select * from read_text('/etc/passwd')", "select * from glob('/etc/*')",
                "attach '/tmp/x.db'", "set enable_external_access = true", "install httpfs"):
        assert run(api, shop, sql).status_code == 400, sql
    history = api.get(f"/datasources/{shop}/history").json()
    assert history[0]["status"] == "failed" and any(h["status"] == "ok" for h in history)


def test_editor_stop(api, shop):
    got = []
    sql = "select count(*) from range(1000000) a, range(1000000) b where a.range * b.range % 7 = 3"
    t = threading.Thread(target=lambda: got.append(run(api, shop, sql)))
    t.start()
    time.sleep(0.7)
    began = time.time()
    assert api.post("/cancel/q1").json()["cancelled"]
    t.join()
    assert time.time() - began < 3 and got[0].json()["detail"]["code"] == "CANCELLED"


def test_a_stop_that_arrives_first_still_counts(api, shop):
    assert not api.post("/cancel/q2").json()["cancelled"]
    assert run(api, shop, "select 1", runId="q2").json()["detail"]["code"] == "CANCELLED"


def test_editor_schema_ai_help_and_saved_queries(api, shop):
    schema = api.get(f"/datasources/{shop}/schema").json()
    assert [t["name"] for t in schema["tables"]] == ["customers", "orders", "products"] and schema["dialect"] == "duckdb"
    help_ = lambda **b: api.post(f"/datasources/{shop}/assist", json={"runId": "a1", **b}).json()  # noqa: E731
    assert "select" in help_(action="write", prompt="revenue by month")["sql"]
    assert "select" in help_(action="fix", sql="selct", error="syntax error")["sql"]
    assert help_(action="explain", sql="select 1")["text"]
    saved = api.post(f"/datasources/{shop}/saved", json={"name": "A", "sql": "select 1"}).json()
    api.put(f"/datasources/{shop}/saved/{saved['id']}", json={"name": "B", "sql": "select 2"})
    assert [s["name"] for s in api.get(f"/datasources/{shop}/saved").json()] == ["B"]
    assert api.delete(f"/datasources/{shop}/saved/{saved['id']}").status_code == 204


def test_files_from_preview_to_refresh(api, shop, tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Q1 Sales"
    for r in (["Order", "Order Date", "Total (₹)", "Paid"], [1, "2026-01-02", "1,200.50", "yes"], [2, "2026-01-03", "", "no"]):
        wb.active.append(r)
    wb.create_sheet("Empty")
    wb.save(tmp_path / "Shop 2026.xlsx")
    [t] = api.post("/files/preview", json={"path": str(tmp_path / "Shop 2026.xlsx")}).json()
    assert t["table"] == "shop_2026"
    assert [(c["name"], c["type"]) for c in t["columns"]] == [("order_", "integer"), ("order_date", "date"), ("total", "decimal"), ("paid", "boolean")]
    item = {k: t[k] for k in ("path", "file", "sheet", "delimiter", "encoding", "table")}
    ds = api.post("/datasources/files", json={"name": "Files", "items": [item], "enrich": True}).json()
    assert ds["enrichError"] is None and ds["location"] == "Shop 2026.xlsx"
    assert run(api, ds["id"], f"select total, paid from {t['table']}").json()["rows"] == [[1200.5, True], [None, False]]

    csv = tmp_path / "notes.csv"
    csv.write_text('id,when,note\n1,2026-01-01T10:00:00+05:30,"two\nlines, ""quoted"""\n2,,\n')
    [n] = api.post("/files/preview", json={"path": str(csv), "taken": [t["table"]]}).json()
    more = api.post(f"/datasources/{ds['id']}/files", json={"items": [{k: n[k] for k in item}]}).json()
    assert more.get("tablesSelected") == 2, more
    assert "notes:" in more["semanticYaml"]
    assert run(api, ds["id"], "select * from notes order by id").json()["rows"] == [[1, "2026-01-01 04:30:00", 'two\nlines, "quoted"'], [2, None, None]]

    csv.write_text("id,when,note\n3,,x\n")
    assert api.post(f"/datasources/{ds['id']}/refresh").status_code == 200
    assert run(api, ds["id"], "select id from notes").json()["rows"] == [[3]]
    csv.write_text("id,when,note\n1,2,3,4\n")  # broken: nothing changes
    assert api.post(f"/datasources/{ds['id']}/refresh").status_code == 400
    assert run(api, ds["id"], "select id from notes").json()["rows"] == [[3]]
    csv.unlink()
    assert api.post(f"/datasources/{ds['id']}/refresh").json()["detail"]["code"] == "FILES_MOVED"

    api.post(f"/datasources/{ds['id']}/files", json={"remove": ["notes"]})
    assert run(api, ds["id"], "select * from notes").status_code == 400
    path = config.FILES_DIR / f"{ds['id']}.duckdb"
    assert path.exists() and api.delete(f"/datasources/{ds['id']}").status_code == 204 and not path.exists()


def test_source_settings_verified_answers_and_context(api, shop):
    ds = api.patch(f"/datasources/{shop}", json={"settings": {"currency": "USD", "answers": {"llmConfigId": "openai/gpt-6-luna"}}}).json()
    assert ds["currency"] == "USD" and ds["llmConfigId"] == "openai/gpt-6-luna"
    fake_ai.Handler.seen.clear()
    ask(api, shop, "Top customers")
    assert fake_ai.Handler.seen[0]["model"] == "gpt-6-luna"
    assert api.post(f"/datasources/{shop}/verified", json={"question": "How many orders?", "sql": "select count(*) from orders"}).status_code == 204
    assert api.get(f"/datasources/{shop}/suggestions").json()["topics"][0]["questions"] == ["How many orders?"]
    yaml = ds["semanticYaml"]
    assert "joins: customers.customer_id" in yaml
    bad = api.patch(f"/datasources/{shop}", json={"semanticYaml": yaml.replace("  orders:", "  ordrs:", 1)})
    assert bad.status_code == 400 and "ordrs" in bad.json()["detail"]["message"]
    less = api.patch(f"/datasources/{shop}", json={"tables": ["main.orders", "main.products"]}).json()
    assert less["tablesSelected"] == 2 and "customers.customer_id" not in less["semanticYaml"]
    # Taken out of the text by hand: the list of selected tables says so too, as questions cannot use it any more.
    text = less["semanticYaml"]
    one = text[:text.index("  products:")] if text.index("  orders:") < text.index("  products:") else text.replace(text[text.index("  products:"):text.index("  orders:")], "")
    assert api.patch(f"/datasources/{shop}", json={"semanticYaml": one}).json()["tables"] == ["main.orders"]
    assert api.post(f"/datasources/{shop}/verified", json={"question": "How many products?", "sql": "select count(*) from products"}).status_code == 400


def test_chats(api, shop):
    body = {"source": shop, "title": "Revenue 100%", "messages": [{"id": "1", "role": "user", "text": "hi"}]}
    assert api.put("/conversations/c1", json=body).status_code == 200
    api.patch("/conversations/c1", json={"title": "Renamed", "pinned": True})
    api.put("/conversations/c1", json=body)
    got = api.get("/conversations/c1").json()
    assert got["title"] == "Renamed" and got["pinned"] is True and got["messages"] == body["messages"]
    assert len(api.get("/conversations?q=renam").json()) == 1 and api.get("/conversations?q=%25").json() == []
    api.delete("/conversations/c1")
    assert api.get("/conversations/c1").status_code == 404


def test_an_upgrade_backs_up_first(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "APP_DB", tmp_path / "app.db")
    db.set_preference("a", 1)
    monkeypatch.setattr(db, "MIGRATIONS", [*db.MIGRATIONS, "create table later (x)"])
    monkeypatch.setattr(db, "_migrated", set())
    monkeypatch.setattr(db, "_local", threading.local())
    assert db.preference("a") == 1 and db.rows("select * from later") == []
    assert (tmp_path / "app.v1.bak").exists()
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:1])
    monkeypatch.setattr(db, "_migrated", set())
    monkeypatch.setattr(db, "_local", threading.local())
    with pytest.raises(ConnectorError, match="newer version"):
        db.connection()
