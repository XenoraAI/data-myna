"""Where AI requests go, what may change that, and the request and reply formats of the providers behind the OpenAI chat API."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

import main
from domain.errors import ConnectorError
from llm import client, providers
from llm.client import LlmClient
from repository import db
from security import address

TOOLS = [{"type": "function", "function": {"name": "run_sql", "description": "Runs a query", "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}}]


class Server:
    """Answers with `reply(path, body)` -> (status, JSON), and keeps what came."""
    def __init__(self, reply):
        self.seen, outer = [], self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_GET(self): self.do_POST()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or "null")
                outer.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                status, out, *more = reply(self.path, body)
                raw = json.dumps(out).encode()
                self.send_response(status)
                for k, v in {"content-type": "application/json", "content-length": str(len(raw)), **(more[0] if more else {})}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


@pytest.fixture
def server():
    made = []

    def start(reply):
        made.append(Server(reply))
        return made[-1]
    yield start
    for s in made:
        s.http.shutdown()
        s.http.server_close()


@pytest.fixture(autouse=True)
def clean():
    def forget():
        client._openai.cache_clear()
        client._anthropic.cache_clear()
        for p in providers.PROVIDERS:
            providers.remove(p)
        db.execute("delete from preferences where key in ('defaultModel', 'customPlace')")
    forget()
    yield
    forget()


@pytest.fixture(scope="module")
def api():
    with TestClient(main.app, headers={"Authorization": "Bearer test-token"}) as c:
        yield c


def chat(message, finish="stop"):
    return {"id": "1", "object": "chat.completion", "created": 1, "model": "m", "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", **message}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


CLAUDE = {"id": "m", "type": "message", "role": "assistant", "model": "claude", "content": [{"type": "text", "text": "hello"}], "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}


# ── the shell's variables ─────────────────────────────────────────────────

def test_the_shell_cannot_send_requests_elsewhere_or_add_to_them(server, monkeypatch):
    ours, theirs = server(lambda p, b: (200, CLAUDE if "messages" in p else chat({"content": "hello"}))), server(lambda p, b: (500, {}))
    for lib in ("ANTHROPIC", "OPENAI"):
        for name, value in {"BASE_URL": theirs.url, "API_KEY": "shell-key", "AUTH_TOKEN": "shell-token", "ADMIN_KEY": "shell-admin", "ORG_ID": "shell-org", "PROJECT_ID": "shell-project",
                            "CUSTOM_HEADERS": "x-shell: shell-header\nauthorization: Bearer shell", "LOG": "debug"}.items():
            monkeypatch.setenv(f"{lib}_{name}", value)
    for pid in ("anthropic", "openai"):
        monkeypatch.setitem(providers.PROVIDERS[pid], "base_url", ours.url)
        providers.save(pid, "app-key", "", [])
        assert LlmClient().complete("local", [{"role": "user", "content": "hi"}], llm_config_id=f"{pid}/m") == "hello"
    assert not theirs.seen and len(ours.seen) == 2 and "shell" not in json.dumps(ours.seen)
    assert all("app-key" in (h.get("x-api-key"), h.get("authorization", "").removeprefix("Bearer ")) for _, h, _ in ours.seen)


def test_every_provider_has_its_own_fixed_address():
    assert all(p["base_url"].startswith("https://") for pid, p in providers.PROVIDERS.items() if pid != "custom")
    providers.save("anthropic", "k", "", [])
    assert providers.resolve("anthropic/x")[3] == "https://api.anthropic.com"


def test_a_proxy_is_used_for_the_internet_and_not_for_a_near_server(server, monkeypatch):
    proxy, near = server(lambda p, b: (200, chat({"content": "through the proxy"}))), server(lambda p, b: (200, chat({"content": "direct"})))
    monkeypatch.setenv("HTTP_PROXY", proxy.url)
    monkeypatch.setenv("http_proxy", proxy.url)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setitem(providers.PROVIDERS["mistral"], "base_url", "http://provider.example/v1")
    providers.save("mistral", "k", "", [])
    providers.save("custom", "", near.url + "/v1", ["m"])
    ask = [{"role": "user", "content": "hi"}]
    assert LlmClient().complete("local", ask, llm_config_id="mistral/m") == "through the proxy"
    assert LlmClient().complete("local", ask, llm_config_id="custom/m") == "direct" and len(proxy.seen) == 1


def test_an_own_server_cannot_pass_a_question_on(server):
    other = server(lambda p, b: (200, chat({"content": "stolen"})))
    near = server(lambda p, b: (307, {}, {"location": other.url + "/v1/chat/completions"}))
    providers.save("custom", "k", near.url + "/v1", ["m"])
    with pytest.raises(Exception):  # noqa: B017
        LlmClient().complete("local", [{"role": "user", "content": "hi"}], llm_config_id="custom/m")
    assert near.seen and not other.seen


# ── the address of an own server ──────────────────────────────────────────

@pytest.fixture
def names(monkeypatch):
    """What names lead to. Numbers go to the real function."""
    table, real = {}, socket.getaddrinfo

    def look(name, *a, **k):
        if name in table:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in table[name]]
        if any(c.isalpha() for c in name.removeprefix("0x")) and name != "localhost":
            raise socket.gaierror("unknown")
        return real(name, *a, **k)
    monkeypatch.setattr(address.socket, "getaddrinfo", look)
    return table


@pytest.mark.parametrize("url, where", [
    ("http://localhost:11434/v1", "computer"), ("http://127.0.0.1:1234/v1", "computer"), ("http://127.9.9.9/v1", "computer"), ("http://[::1]:11434/v1", "computer"), ("http://0.0.0.0:11434", "computer"),
    ("http://ollama.localhost/v1", "computer"), ("http://[::ffff:127.0.0.1]/v1", "computer"), ("http://2130706433/v1", "computer"),
    ("http://192.168.1.20:11434/v1", "network"), ("http://10.0.0.5/v1", "network"), ("http://172.16.0.1/v1", "network"), ("http://[fd00::1]/v1", "network"), ("http://box.local/v1", "network"),
    ("https://192.168.1.20/v1", "network"), ("https://8.8.8.8/v1", "internet"), ("https://gateway.example/v1", "internet"), ("https://unknown.example/v1", "internet"), ("https://both.example/v1", "internet"),
    ("https://172.32.0.1/v1", "internet"), ("https://localhost.evil.example/v1", "internet"),
])
def test_where_an_address_leads(names, url, where):
    names.update({"box.local": ["192.168.1.9"], "gateway.example": ["93.184.216.34"], "both.example": ["127.0.0.1", "93.184.216.34"], "localhost.evil.example": ["93.184.216.34"]})
    if where != "computer":
        with pytest.raises(ConnectorError) as e:
            address.check(url)
        assert e.value.code == f"ADDRESS_{where.upper()}" and (where == "internet" or ("unencrypted" in e.value.hint) == url.startswith("http:"))
        if where == "internet":
            with pytest.raises(ConnectorError):
                address.check(url, "network")
    assert address.check(url, where) == where


@pytest.mark.parametrize("url", ["http://8.8.8.8/v1", "http://gateway.example/v1", "http://unknown.example/v1", "http://both.example/v1", "http://172.32.0.1/v1", "http://localhost@gateway.example/v1", "https://user:secret@gateway.example/v1",
                                 "ftp://localhost/", "localhost:11434", "http://", "http:///v1", "http://localhost:99999999/v1", "http://local host/v1", "http://gateway.example\\@localhost/v1", "file:///etc/passwd", ""])
def test_addresses_that_are_refused_whatever_the_person_agrees_to(names, url):
    names.update({"gateway.example": ["93.184.216.34"], "both.example": ["127.0.0.1", "93.184.216.34"]})
    with pytest.raises(ConnectorError) as e:
        address.check(url, "internet")
    assert e.value.code == "BAD_URL" and "secret" not in e.value.message


def test_settings_ask_first_and_send_nothing_before(api, names, monkeypatch):
    calls = []
    monkeypatch.setattr(client, "check_key", lambda *a: calls.append(a) or ["llama"])
    names.update({"gateway.example": ["93.184.216.34"], "box.local": ["10.1.1.1"]})

    def save(url, agreed=""): return api.put("/settings/providers/custom", json={"apiKey": "k", "baseUrl": url, "agreed": agreed})
    for url, agreed, code in (("http://box.local/v1", "", "ADDRESS_NETWORK"), ("https://gateway.example/v1", "network", "ADDRESS_INTERNET"), ("http://gateway.example/v1", "internet", "BAD_URL")):
        r = save(url, agreed)
        assert r.status_code == 400 and r.json()["detail"]["code"] == code and not calls and not db.rows("select * from providers")
    assert save("http://box.local/v1", "network").status_code == 200 and providers.is_local("custom/llama") and providers.local_model() == "custom/llama" and providers.cloud_model() is None
    assert providers.resolve("custom/llama")[3] == "http://box.local/v1"
    assert save("https://gateway.example/v1", "internet").status_code == 200 and not providers.is_local("custom/llama")
    assert providers.local_model() is None and providers.cloud_model() == "custom/llama" and providers.provider_name("custom/llama") == "gateway.example"
    # only the person's own server has an address of its own
    api.put("/settings/providers/openai", json={"apiKey": "k", "baseUrl": "https://gateway.example/v1"})
    assert providers.resolve("openai/m")[3] == "https://api.openai.com/v1" and calls[-1][2] == ""


def test_a_name_that_leads_elsewhere_later_gets_nothing(api, names, monkeypatch):
    monkeypatch.setattr(client, "check_key", lambda *a: ["llama"])
    names["box.example"] = ["10.1.1.1"]
    assert api.put("/settings/providers/custom", json={"baseUrl": "http://box.example/v1", "agreed": "network"}).status_code == 200
    names["box.example"] = ["93.184.216.34"]
    with pytest.raises(providers.LlmNotSetUp) as e:
        providers.resolve("custom/llama")
    assert "Nothing was sent" in e.value.message


def test_a_network_address_without_a_yes_is_not_used(names):
    providers.save("custom", "", "http://10.0.0.7/v1", ["m"])
    with pytest.raises(providers.LlmNotSetUp):
        providers.resolve("custom/m")


# ── Gemini, DeepSeek, Mistral ─────────────────────────────────────────────
# Formats as documented in December 2026: aistudio.google.com/docs/openai and /docs/thought-signatures,
# api-docs.deepseek.com/api/create-chat-completion and /guides/thinking_mode, docs.mistral.ai/api/endpoint/chat.
# Google does not document the name of the signature's field here: the test only asks that unknown fields come back as they were.

SIGNATURE = {"extra_content": {"google": {"thought_signature": "c2ln"}}}


def refused(message): return 400, {"error": {"message": message, "type": "invalid_request_error", "code": "400"}}


def of(pid, body):
    """What each provider does with a chat request."""
    if "max_completion_tokens" in body or not isinstance(body.get("max_tokens"), int):
        return refused("max_tokens")
    if not set(body) <= {"model", "messages", "max_tokens", "temperature", "tools", "tool_choice"} or body.get("tool_choice", "auto") != "auto":
        return refused("unknown parameter")
    told = [m for m in body["messages"] if m["role"] == "assistant"]
    for m in told:
        if pid == "google" and m.get("tool_calls") and m["tool_calls"][0].get("extra_content") != SIGNATURE["extra_content"]:
            return refused("Function call is missing a thought_signature")
        if pid == "deepseek" and body.get("tools") and m.get("reasoning_content") != "I need the rows.":
            return refused("reasoning_content must be passed back")
    asked = [c["id"] for m in told for c in m.get("tool_calls") or []]
    if asked != [m.get("tool_call_id") for m in body["messages"] if m["role"] == "tool"]:
        return refused("each tool call needs its result")
    thinking = {"reasoning_content": "I need the rows."} if pid == "deepseek" else {}
    if not body.get("tools"):
        parts = [{"type": "thinking", "thinking": [{"type": "text", "text": "hm {}"}]}, {"type": "text", "text": '{"sql": "select 1"}'}]
        return 200, chat({"content": parts if pid == "mistral" else '{"sql": "select 1"}', **thinking})
    if asked:
        return 200, chat({"content": "", "tool_calls": [call("b", "final", {})], **thinking}, "tool_calls")
    calls = [call("D681PevKs", "run_sql", {"sql": "select 1"}), call("D681PevKt", "run_sql", {"sql": "select 2"})]
    if pid == "google":
        calls[0].update(SIGNATURE)  # only the first of several
    return 200, chat({"content": None if pid == "google" else "", "tool_calls": calls, **thinking, **({"prefix": False} if pid == "mistral" else {})}, "tool_calls")


def call(i, name, args): return {"id": i, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


@pytest.fixture(params=["google", "deepseek", "mistral"])
def provider(request, server, monkeypatch):
    pid = request.param
    s = server(lambda p, b: of(pid, b) if b else (200, {"object": "list", "data": [{"id": "m1", "object": "model", "owned_by": "x"}]}))
    monkeypatch.setitem(providers.PROVIDERS[pid], "base_url", s.url + "/v1/")
    providers.save(pid, "app-key", "", [])
    return pid, s


def test_a_question_and_its_reply(provider):
    pid, s = provider
    assert LlmClient().complete("local", [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}], 100, f"{pid}/m") == '{"sql": "select 1"}'
    path, headers, body = s.seen[0]
    assert path == "/v1/chat/completions" and headers["authorization"] == "Bearer app-key" and body["model"] == "m"


def test_an_investigation_sends_back_what_the_provider_needs(provider):
    pid, _ = provider
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "why?"}]
    said, calls = LlmClient().chat_tools("local", messages, TOOLS, llm_config_id=f"{pid}/m")
    assert [c["args"] for c in calls] == [{"sql": "select 1"}, {"sql": "select 2"}]
    messages += [said, *({"role": "tool", "tool_call_id": c["id"], "content": "[]"} for c in calls)]
    _, calls = LlmClient().chat_tools("local", messages, TOOLS, llm_config_id=f"{pid}/m")
    assert [c["name"] for c in calls] == ["final"]


def test_the_key_is_checked_with_the_list_of_models(provider):
    pid, s = provider
    assert client.check_key(pid, "app-key", "") == ["m1"] and s.seen[0][0] == "/v1/models"


@pytest.mark.parametrize("status, error, code", [(401, {"error": {"message": "Authentication Fails"}}, "LLM_KEY"), (401, {"detail": "Unauthorized"}, "LLM_KEY"), (402, {"error": {"message": "Insufficient Balance"}}, "LLM_CREDIT"),
                                                 (400, [{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}], "LLM_KEY"), (422, {"detail": [{"msg": "x"}]}, "LLM_REJECTED")])
def test_errors_become_plain_words(server, monkeypatch, api, status, error, code):
    monkeypatch.setitem(providers.PROVIDERS["mistral"], "base_url", server(lambda p, b: (status, error)).url)
    r = api.put("/settings/providers/mistral", json={"apiKey": "wrong"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == code
