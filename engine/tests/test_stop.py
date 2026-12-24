"""Stop really stops: the AI request is closed, the query ends on the server, and nothing starts afterwards."""
import json
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx2 as httpx
import pytest
import uvicorn
from cryptography.fernet import Fernet
from pymongo import MongoClient

from common import config
from domain.models import ConnectionConfig
from llm import providers
from main import app
from routers.app import agent, queries
from test_agent_service import ToolLLM
from test_cross_sources import CRM, Script, api, ask, confirm, files, names, plan  # noqa: F401  (fixtures)
from test_editor_places import URLS

SOON = 2.5  # seconds


class Asking(threading.Thread):
    """A question on its way, to be stopped."""
    def __init__(self, api, ids, **body):  # noqa: F811
        self.run_id = uuid.uuid4().hex
        self.out = {}
        super().__init__(target=lambda: self.out.update(ask(api, ids, runId=self.run_id, question=uuid.uuid4().hex, **body)), daemon=True)
        self.api = api
        self.start()

    def stop(self):
        t = time.time()
        assert self.api.post(f"/cancel/{self.run_id}").status_code == 200
        self.join(20)
        return time.time() - t


def until(check, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


# ── the AI request ────────────────────────────────────────────────────────

class SlowAi(BaseHTTPRequestHandler):
    """Never answers the request number `slow`. Notices when the app hangs up."""
    protocol_version = "HTTP/1.1"
    slow, replies, seen, closed = 1, [], [], []

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        self.seen.append(self.path)
        if len(self.seen) == self.slow:
            self.connection.settimeout(8)
            try:
                gone = self.connection.recv(1) == b""
            except TimeoutError:
                gone = False
            self.closed.append(gone)
            self.close_connection = True
            return
        text = json.dumps(self.replies[len(self.seen) - 1])
        claude = self.path.endswith("/messages")
        body = {"id": "x", "model": "m", "type": "message", "role": "assistant", "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1},
                "content": [{"type": "text", "text": text}]} if claude else {
                "id": "x", "object": "chat.completion", "created": 1, "model": "m", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(params=["custom", "anthropic"])
def slow_ai(request, monkeypatch):
    SlowAi.seen, SlowAi.closed, SlowAi.slow, SlowAi.replies = [], [], 1, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowAi)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    providers.save(request.param, "k", base + ("/v1" if request.param == "custom" else ""), ["m"])
    yield SlowAi
    providers.remove(request.param)
    server.shutdown()


@pytest.fixture
def shop(api, tmp_path):  # noqa: F811
    i = files(api, tmp_path, "Shop", BIG_SHOP)
    yield i
    api.delete(f"/datasources/{i}")


GOOD, BAD = {"sql": "select count(*) as n from shop"}, {"sql": "select nope from shop"}


@pytest.mark.parametrize("stage, slow, replies, body", [
    ("planning", 1, [], {}), ("repair", 2, [BAD], {}), ("writing the answer", 2, [GOOD], {}),
    ("investigate", 1, [], {"mode": "agent"}), ("prediction", 1, [], {})])
def test_the_ai_request_is_closed(api, slow_ai, shop, stage, slow, replies, body):  # noqa: F811
    slow_ai.slow, slow_ai.replies = slow, replies
    if stage == "prediction":
        body = {"mode": "agent"}
    q = Asking(api, (shop,), **body)
    assert until(lambda: len(slow_ai.seen) == slow)
    time.sleep(0.2)
    took = q.stop()
    assert until(lambda: slow_ai.closed, 9) and slow_ai.closed == [True], "the request was left open"
    assert took < SOON and q.out["type"] == "error" and q.out["code"] == "CANCELLED", (took, q.out)
    time.sleep(0.6)
    assert len(slow_ai.seen) == slow, "another AI request started after Stop"


# ── the query, on the server ──────────────────────────────────────────────

BIG = 4000
SLOW = "select count(*) as n from nums a, nums b, nums c where a.n + b.n * c.n = -1"
RUNNING = {
    "postgres": "select pid, query from pg_stat_activity where state = 'active' and pid <> pg_backend_pid() and query ilike '%nums%'",
    "mysql": "select id, info from information_schema.processlist where id <> connection_id() and info like '%nums%'",
    "sqlserver": "select r.session_id, t.text from sys.dm_exec_requests r cross apply sys.dm_exec_sql_text(r.sql_handle) t where r.session_id <> @@spid and t.text like '%nums%'"}
RUNNING["mariadb"] = RUNNING["mysql"]
MONGO_SLOW = {"collection": "nums", "pipeline": [
    {"$lookup": {"from": "nums", "let": {"a": "$n"}, "pipeline": [{"$match": {"$expr": {"$eq": [{"$add": ["$n", "$$a"]}, -5]}}}], "as": "x"}},
    {"$match": {"x.n": 1}}, {"$count": "n"}]}


class Server:
    """A throwaway database with a table to be slow on."""
    def __init__(self, api, kind):  # noqa: F811
        if not URLS[kind]:
            pytest.skip("address not set")
        self.kind, self.api = kind, api
        c = {"mode": "uri", "uri": URLS[kind], "chosenDatabase": "dm_stop", "sslMode": "disable" if kind == "mongodb" else "prefer"}
        if kind == "mongodb":
            self.mongo = MongoClient(URLS[kind])
            self.mongo.drop_database("dm_stop")
            self.mongo.dm_stop.nums.insert_many([{"n": i} for i in range(BIG * 2)])
            table = "dm_stop.nums"
            # Somebody who may only read, as most people's own user is.
            self.mongo.admin.command("dropUser", "dm_reader") if self.mongo.admin.command("usersInfo", "dm_reader")["users"] else None
            word = uuid.uuid4().hex
            self.mongo.admin.command("createUser", "dm_reader", pwd=word, roles=[{"role": "read", "db": "dm_stop"}])
            c["uri"] = re.sub(r"//.*@", f"//dm_reader:{word}@", URLS[kind])
        else:
            self.adapter = queries.get_connection(kind, ConnectionConfig(mode="uri", uri=URLS[kind], ssl_mode="prefer"))
            self.sql("drop database if exists dm_stop")
            self.sql("create database dm_stop")
            self.sql("create table nums (n int)", "dm_stop")
            for at in range(0, BIG, 1000):
                self.sql("insert into nums values " + ", ".join(f"({i})" for i in range(at, at + 1000)), "dm_stop")
            table = {"postgres": "public.nums", "sqlserver": "dbo.nums"}.get(kind, "dm_stop.nums")
        self.body = {"name": f"Stop {kind}", "connector": kind, "connection": c, "tables": [table]}
        r = api.post("/datasources", json=self.body)
        assert r.status_code == 201, r.text
        self.id = r.json()["id"]

    def connect(self, database=""):
        self.adapter.database = database
        conn = self.adapter.open(readonly=False)
        conn.rollback()
        conn.autocommit(True) if self.kind in ("mysql", "mariadb") else setattr(conn, "autocommit", True)
        return conn

    def sql(self, sql, database=""):
        conn = self.connect(database)
        cur = self.adapter.user_cursor(conn)
        cur.execute(sql)
        rows = cur.fetchall() if cur.description else None
        conn.close()
        return rows

    def running(self):
        if self.kind == "mongodb":
            return [o for o in self.mongo.admin.aggregate([{"$currentOp": {"allUsers": True}}]) if o.get("ns") == "dm_stop.nums" and o.get("active")]
        return self.sql(RUNNING[self.kind])

    @property
    def slow(self):
        return MONGO_SLOW if self.kind == "mongodb" else SLOW

    def close(self):
        self.api.delete(f"/datasources/{self.id}")
        if self.kind == "mongodb":
            self.mongo.drop_database("dm_stop")
            self.mongo.admin.command("dropUser", "dm_reader")
            self.mongo.close()
            return
        if self.kind == "sqlserver":
            self.sql("alter database dm_stop set single_user with rollback immediate")
        self.sql("drop database dm_stop" + (" with (force)" if self.kind == "postgres" else ""))


@pytest.fixture(scope="module", params=["postgres", "mysql", "mariadb", "sqlserver", "mongodb"])
def server(request, api):  # noqa: F811
    s = Server(api, request.param)
    yield s
    s.close()


@pytest.fixture
def script(monkeypatch):
    s = Script()
    monkeypatch.setattr(queries.generator, "llm", s)
    return s


def test_the_query_ends_on_the_server(api, server, script):  # noqa: F811
    script.replies = [{"sql": server.slow}]
    q = Asking(api, (server.id,))
    assert until(server.running), q.out
    took = q.stop()
    assert until(lambda: not server.running(), 3), "the query still runs on the server"
    assert took < SOON and q.out.get("code") == "CANCELLED" and len(script.seen) == 1, (took, q.out)
    script.replies = [{"sql": {"collection": "nums", "pipeline": [{"$count": "n"}]} if server.kind == "mongodb" else "select count(*) as n from nums"}]
    out = ask(api, (server.id,), question=uuid.uuid4().hex)
    assert out["result"]["status"] == "ok", out  # the next question works at once
    assert api.get(f"/datasources/{server.id}").json()["status"] == "Connected"


def test_investigate_ends_on_the_server(api, server, monkeypatch):  # noqa: F811
    if server.kind == "mongodb":
        pytest.skip("Investigate does not work on MongoDB")
    llm = ToolLLM([[("run_sql", {"sql": SLOW, "purpose": "x"})], [("ask_user", {"question": "?"})]])
    monkeypatch.setattr(agent, "llm", llm)
    q = Asking(api, (server.id,), mode="agent")
    assert until(server.running)
    assert q.stop() < SOON and until(lambda: not server.running(), 3)
    assert q.out["code"] == "CANCELLED" and len(llm.calls) == 1


def test_only_our_own_query_is_stopped(api, server, script):  # noqa: F811
    if server.kind == "mongodb":
        other = threading.Thread(target=lambda: list(server.mongo.dm_stop.nums.aggregate(MONGO_SLOW["pipeline"], maxTimeMS=8000)), daemon=True)
    else:
        conn = server.connect("dm_stop")
        other = threading.Thread(target=lambda: _quiet(server.adapter.user_cursor(conn).execute, SLOW), daemon=True)
    other.start()
    assert until(server.running)
    script.replies = [{"sql": server.slow}]
    q = Asking(api, (server.id,))
    assert until(lambda: len(server.running()) == 2)
    q.stop()
    assert until(lambda: len(server.running()) == 1, 3)
    time.sleep(0.5)
    assert len(server.running()) == 1  # somebody else's
    if server.kind == "mongodb":
        for o in server.running():
            server.mongo.admin.command("killOp", op=o["opid"])
    else:
        n = server.running()[0]
        pid = n[0] if not isinstance(n, dict) else next(iter(n.values()))
        server.sql({"postgres": f"select pg_terminate_backend({pid})"}.get(server.kind, f"kill {pid}"))


def _quiet(f, *a):
    try:
        f(*a)
    except Exception:
        pass


def test_the_sql_editor_ends_on_the_server(api, server):  # noqa: F811
    run_id, out = uuid.uuid4().hex, {}
    sql = json.dumps(MONGO_SLOW) if server.kind == "mongodb" else SLOW + "; select 1 as after_it"
    t = threading.Thread(target=lambda: out.update(r=api.post(f"/datasources/{server.id}/run", json={"sql": sql, "runId": run_id})), daemon=True)
    t.start()
    assert until(server.running), out
    t0 = time.time()
    api.post(f"/cancel/{run_id}")
    t.join(20)
    assert time.time() - t0 < SOON and until(lambda: not server.running(), 3)
    first, *rest = out["r"].json()["results"]
    assert first["error"]["code"] == "CANCELLED" and all(x["status"] == "skipped" for x in rest), out["r"].text


# ── files, several sources, timing ────────────────────────────────────────

BIG_SHOP = "client,amount\n" + "".join(f"{i},{i}\n" for i in range(4000))
FILE_SLOW = "select count(*) as n from shop a, shop b, shop c where sin(a.amount * b.amount + c.amount) > 2"


@pytest.mark.parametrize("mode", ["quick", "agent"])
def test_a_query_on_files_stops(api, shop, script, monkeypatch, mode):  # noqa: F811
    monkeypatch.setattr(agent, "llm", ToolLLM([[("run_sql", {"sql": FILE_SLOW, "purpose": "x"})]]))
    script.replies = [{"sql": FILE_SLOW}]
    q = Asking(api, (shop,), mode=mode)
    time.sleep(1)
    assert q.is_alive(), q.out
    assert q.stop() < SOON and q.out["code"] == "CANCELLED"


@pytest.mark.parametrize("where", ["source", "join", "answer"])
def test_a_question_across_sources_stops(api, tmp_path, script, monkeypatch, where):  # noqa: F811
    two = files(api, tmp_path, "Crm", CRM), files(api, tmp_path, "Shop", BIG_SHOP)
    try:
        confirm(api, two)
        a, b = names(two)
        good = plan(two)
        slow = {**good, "queries": {**good["queries"], b: "select a.client, sum(a.amount) as total from shop a, shop b, shop c where b.amount * c.amount >= 0 group by 1"}} if where == "source" else {
            **good, "sql": f"select count(*) as n from {a} c join {b} s on c.match_1 = s.match_1, {b} x, {b} y, {b} z, {b} w where sin(x.total * y.total + z.total * w.total) > 2"} if where == "join" else good
        if where == "answer":
            complete = script.complete
            monkeypatch.setattr(script, "complete", lambda t, m, *x, **k: complete(t, m, *x, **k) if len(script.seen) == 0 else _wait_for_stop())
        script.replies = [slow, slow]
        q = Asking(api, two)
        time.sleep(1.2)
        assert q.is_alive(), q.out
        assert q.stop() < SOON and q.out.get("code") == "CANCELLED", q.out
        assert len(script.seen) == 1
    finally:
        for i in two:
            api.delete(f"/datasources/{i}")


def _wait_for_stop():
    from common import cancel
    for _ in range(100):
        cancel.check()
        time.sleep(0.1)


def test_stop_twice_and_stop_too_late(api, shop, script):  # noqa: F811
    script.replies = [{"sql": FILE_SLOW}]
    q = Asking(api, (shop,))
    time.sleep(0.8)
    q.stop()
    assert api.post(f"/cancel/{q.run_id}").status_code == 200 and q.out["code"] == "CANCELLED"
    script.replies = [GOOD]
    out = ask(api, (shop,), question=uuid.uuid4().hex)
    assert out["result"]["status"] == "ok"


# ── the app closes ────────────────────────────────────────────────────────

def test_closing_the_app_ends_the_query_on_the_server(server, tmp_path):
    engine = subprocess.Popen([sys.executable, "src/run.py"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        engine.stdin.write(json.dumps({"DATA_DIR": str(tmp_path), "TOKEN": "t", "SECRET_KEY": Fernet.generate_key().decode()}) + "\n")
        engine.stdin.flush()
        base = f"http://127.0.0.1:{json.loads(engine.stdout.readline())['port']}"
        with httpx.Client(base_url=base, headers={"Authorization": "Bearer t"}, timeout=40) as http:
            made = http.post("/datasources", json=server.body)
            assert made.status_code == 201, made.text
            sql = json.dumps(MONGO_SLOW) if server.kind == "mongodb" else SLOW
            threading.Thread(target=lambda: _quiet(lambda: http.post(f"/datasources/{made.json()['id']}/run", json={"sql": sql, "runId": "r"})), daemon=True).start()
            assert until(server.running)
            engine.stdin.close()
            assert until(lambda: engine.poll() is not None, 8), "the engine still runs"
            assert until(lambda: not server.running(), 3), "the query still runs on the server"
    finally:
        engine.kill()


@pytest.mark.parametrize("slow_ai", ["custom"], indirect=True)
def test_closing_the_window_stops_the_question(shop, slow_ai):
    """The answer would have nowhere to go."""
    sock = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    t = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    t.start()
    with httpx.Client(headers={"Authorization": f"Bearer {config.TOKEN}"}, timeout=1.5) as page:
        with pytest.raises(httpx.ReadTimeout):  # and hangs up
            page.post(f"http://127.0.0.1:{sock.getsockname()[1]}/datasources/{shop}/ask", json={"question": "How many?", "runId": uuid.uuid4().hex})
    assert until(lambda: slow_ai.closed, 9) and slow_ai.closed == [True], "the AI still works on it"
    server.should_exit = True
    t.join(5)
