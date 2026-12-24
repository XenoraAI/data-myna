"""The only module that calls a model: Claude through Anthropic's SDK, every other provider through the OpenAI
chat API. Callers use OpenAI-style messages for both; the Claude side converts them."""
import asyncio
import json
import os
import re
import threading
from functools import lru_cache

from common import cancel, config
from common.logger import get_logger
from domain.errors import ConnectorError
from llm import providers
from security import address

logger = get_logger(__name__)
SMALL = 2000  # callers ask for fewer tokens than this only for short texts: summaries, suggestions
# On a safety refusal the API answers with another Claude model instead (not offered for Haiku).
FALLBACK = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


class LLMOutputError(ValueError):
    """Model replied, but not in the shape asked for. Message is written for the model to act on."""


class LlmRefused(ConnectorError):
    def __init__(self):
        super().__init__("LLM_REFUSED", "The AI model declined to answer this question.", "Rephrase it, or choose another model.")


def provider_error(e: Exception) -> bool:
    """The provider's fault or the key's, not the query's: rewriting the query cannot help."""
    return isinstance(e, (LlmRefused, providers.LlmNotSetUp, providers.ModelGone)) or type(e).__module__.split(".")[0] in ("openai", "anthropic")


def llm_config_id(settings: dict | None) -> str | None:
    """The model a data source's answers run on (settings.answers.llmConfigId, "provider/model"). None = the default."""
    return ((settings or {}).get("answers") or {}).get("llmConfigId") or None


@lru_cache(maxsize=1)
def _loop() -> asyncio.AbstractEventLoop:
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    return loop


def _wait(request):
    """The reply to an async request. Stop closes its connection, which a blocking request does not allow."""
    future = asyncio.run_coroutine_threadsafe(request, _loop())
    try:
        with cancel.stoppable(future.cancel):
            return future.result()
    finally:
        future.cancel()  # does nothing to one that has ended


def _forget_shell() -> None:
    """The providers' libraries also read an address, keys, organization, extra headers and a log switch from the
    shell's variables. Only the app's settings count. HTTPS_PROXY, NO_PROXY, SSL_CERT_FILE and the like keep working."""
    for name in [n for n in os.environ if n.upper().startswith(("ANTHROPIC_", "OPENAI_", "AZURE_OPENAI_"))]:
        del os.environ[name]


@lru_cache(maxsize=8)
def _openai(api_key: str, base_url: str):
    _forget_shell()
    from openai import AsyncOpenAI, DefaultAsyncHttpxClient
    http = None
    if base_url not in (p["base_url"] for p in providers.PROVIDERS.values()):  # the person's own server
        # It may not send a question on to another address, and one that is near is not reached through a proxy.
        near = address.place(base_url) in ("computer", "network")
        http = DefaultAsyncHttpxClient(follow_redirects=False, **({"mounts": {"http://": None, "https://": None, "all://": None}} if near else {}))
    return AsyncOpenAI(base_url=base_url, api_key=api_key or "none", timeout=config.LLM_TIMEOUT_S, max_retries=2, http_client=http)


@lru_cache(maxsize=8)
def _anthropic(api_key: str, base_url: str):
    _forget_shell()
    from anthropic import AsyncAnthropic
    return AsyncAnthropic(api_key=api_key, base_url=base_url, timeout=config.LLM_TIMEOUT_S, max_retries=2)


def check_key(pid: str, api_key: str, base_url: str) -> list[str]:
    """Model ids the key can use. Raises the provider's error when the key is wrong. Free of charge."""
    p = providers.PROVIDERS[pid]
    url = base_url or p["base_url"]
    client = _anthropic(api_key, url) if p["style"] == "anthropic" else _openai(api_key, url)

    async def ids():
        return [m.id async for m in client.with_options(timeout=20, max_retries=0).models.list()]
    return _wait(ids())[:200]


# ── OpenAI chat API ───────────────────────────────────────────────────────

def _text(content) -> str:
    """Mistral may send a list of parts, its thinking among them."""
    return "".join(p.get("text") or "" for p in content if p.get("type") == "text") if isinstance(content, list) else content or ""


def _openai_options(pid: str, model: str, max_tokens: int | None) -> dict:
    if pid == "openai":  # reasoning models: no temperature, and the limit has its own name
        return {"max_completion_tokens": config.LLM_MAX_TOKENS}
    if pid == "google":
        return {"max_tokens": config.LLM_MAX_TOKENS}
    return {"max_tokens": max(max_tokens or 0, 8000), "temperature": 0}  # same question, same SQL


# ── Claude ────────────────────────────────────────────────────────────────

def to_claude(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI-style messages -> (system prompt, Claude messages). A Claude reply is sent back exactly as it came
    ("claude" holds its blocks): its thinking belongs to the conversation."""
    system, out = [], []

    def add(role: str, blocks: list) -> None:
        if out and out[-1]["role"] == role:  # tool results and the note after them make one user turn
            out[-1]["content"] += blocks
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        if m["role"] == "system":
            system.append(m["content"])
        elif m["role"] == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}])
        elif m["role"] == "assistant" and "claude" in m:
            add("assistant", m["claude"])
        else:
            add(m["role"], [{"type": "text", "text": m["content"] or "(empty)"}])
    return "\n\n".join(system), out


def _ask_claude(client, model: str, messages: list[dict], max_tokens: int | None, tools: list[dict] | None = None):
    system, turns = to_claude(messages)
    extra: dict = {} if "haiku" in model else dict(FALLBACK)
    if system:
        extra["system"] = system
    if tools:
        extra["tools"] = [{"name": t["function"]["name"], "description": t["function"]["description"],
                           "input_schema": t["function"]["parameters"]} for t in tools]
    resp = _wait(client.beta.messages.create(
        model=model, max_tokens=config.LLM_MAX_TOKENS, messages=turns, cache_control={"type": "ephemeral"},
        output_config={"effort": "low" if max_tokens and max_tokens < SMALL else "medium"}, **extra))
    logger.info("LLM %s tokens in=%s cached=%s out=%s stop=%s", resp.model, resp.usage.input_tokens,
                resp.usage.cache_read_input_tokens, resp.usage.output_tokens, resp.stop_reason)
    if resp.stop_reason == "refusal":
        raise LlmRefused()
    return resp


class LlmClient:
    def complete(self, tenant_id: str, messages: list[dict], max_tokens: int | None = None,
                 llm_config_id: str | None = None) -> str:
        cancel.check()
        pid, model, key, url = providers.resolve(llm_config_id)
        if providers.PROVIDERS[pid]["style"] == "anthropic":
            resp = _ask_claude(_anthropic(key, url), model, messages, max_tokens)
            text = "".join(b.text for b in resp.content if b.type == "text")
        else:
            resp = _wait(_openai(key, url).chat.completions.create(model=model, messages=messages, **_openai_options(pid, model, max_tokens)))
            text = _text(resp.choices[0].message.content)
            if resp.choices[0].finish_reason == "length":
                logger.warning("LLM hit the token limit; output truncated")
        cancel.check()
        return text

    def chat_tools(self, tenant_id: str, messages: list[dict], tools: list[dict],
                   max_tokens: int | None = None, llm_config_id: str | None = None) -> tuple[dict, list[dict]]:
        """One tool-calling turn. Returns (assistant message to append, [{id, name, args}]).
        Bad tool-argument JSON comes back as args={"_error": ...} so the agent reports it to the model."""
        cancel.check()
        pid, model, key, url = providers.resolve(llm_config_id)
        if providers.PROVIDERS[pid]["style"] == "anthropic":
            resp = _ask_claude(_anthropic(key, url), model, messages, max_tokens, tools)
            cancel.check()
            uses = [b for b in resp.content if b.type == "tool_use"]
            return ({"role": "assistant", "claude": [b.model_dump(exclude_none=True) for b in resp.content]},
                    [{"id": b.id, "name": b.name, "args": dict(b.input)} for b in uses])
        resp = _wait(_openai(key, url).chat.completions.create(model=model, messages=messages, tools=tools, tool_choice="auto",
                                                               **_openai_options(pid, model, max_tokens)))
        cancel.check()
        msg = resp.choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError as e:
                args = {"_error": f"arguments were not valid JSON ({e.msg})"}
            calls.append({"id": tc.id, "name": tc.function.name, "args": args if isinstance(args, dict) else {}})
        # As it came, extra fields included: Gemini needs its thought signatures back.
        return msg.model_dump(exclude_none=True, exclude={"refusal", "annotations"}), calls

    @staticmethod
    def parse_json(text: str, required_any: tuple[str, ...] = ()) -> dict:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise LLMOutputError("Response was not JSON. Reply with the JSON object only.")
        try:
            out = json.loads(m.group(0))
        except json.JSONDecodeError as e:
            raise LLMOutputError(f"Invalid JSON ({e.msg}). Reply with the JSON object only.")
        if not isinstance(out, dict) or (required_any and not any(out.get(k) for k in required_any)):
            raise LLMOutputError(f"JSON must contain one of: {', '.join(required_any)}.")
        return out
