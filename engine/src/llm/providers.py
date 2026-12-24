"""AI providers the app can call with the user's own keys. Keys are stored encrypted in the app's database."""
import json

from domain.errors import ConnectorError
from repository import db
from security import address, crypto

# "style": which client talks to it. Model names are the providers' own ids; the first one is the default.
PROVIDERS = {
    "anthropic": {"name": "Anthropic", "style": "anthropic", "base_url": "https://api.anthropic.com", "keys_url": "https://platform.claude.com/settings/keys",
                  "models": [("claude-opus-5-6", "Claude Opus 5.6"), ("claude-sonnet-5-6", "Claude Sonnet 5.6"),
                             ("claude-haiku-5-5", "Claude Haiku 5.5"), ("claude-fable-5-2", "Claude Fable 5.2")]},
    "openai": {"name": "OpenAI", "style": "openai", "base_url": "https://api.openai.com/v1", "keys_url": "https://platform.openai.com/api-keys",
               "models": [("gpt-6.1-terra", "GPT-6.1 Terra"), ("gpt-6.3-astra", "GPT-6.3 Astra"), ("gpt-6.2-sol", "GPT-6.2 Sol"),
                          ("gpt-6-luna", "GPT-6 Luna")]},
    "google": {"name": "Google Gemini", "style": "openai", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
               "keys_url": "https://aistudio.google.com/apikey",
               "models": [("gemini-4-neon", "Gemini 4 Neon"), ("gemini-4-carbon", "Gemini 4 Carbon"), ("gemini-3.8-flash", "Gemini 3.8 Flash")]},
    "deepseek": {"name": "DeepSeek", "style": "openai", "base_url": "https://api.deepseek.com", "keys_url": "https://platform.deepseek.com/api_keys",
                 "models": [("deepseek-v4-pro", "DeepSeek V4 Pro"), ("deepseek-flash", "DeepSeek Flash")]},
    "mistral": {"name": "Mistral", "style": "openai", "base_url": "https://api.mistral.ai/v1", "keys_url": "https://console.mistral.ai/api-keys",
                "models": [("mistral-large-4-0", "Mistral Large 4"), ("mistral-small-latest", "Mistral Small")]},
    # Ollama, LM Studio, a company gateway: anything that speaks the OpenAI chat API. Its models come from the server.
    "custom": {"name": "Local or custom server", "style": "openai", "base_url": "", "keys_url": "", "models": []},
}


class LlmNotSetUp(ConnectorError):
    def __init__(self, message: str = "Add an AI model first.", hint: str = "Open Settings, then AI models, and add an API key."):
        super().__init__("LLM_NOT_SET_UP", message, hint)


class ModelGone(ConnectorError):
    """The chosen model is not there any more. Another provider does not take its place unasked."""
    def __init__(self, ref: str, source: str = "This data source"):
        cloud = cloud_model()
        to = f" to {provider_name(cloud)}" if cloud else ""
        super().__init__("MODEL_GONE", f"{source} is set to {describe(ref)}, which is not available. Nothing was sent{to}.",
                         "Set it up again in Settings, AI models, or choose another model in the Answers tab of the data source.")


def _models(pid: str, r: dict | None) -> list[dict]:
    known = [{"id": f"{pid}/{m}", "name": n} for m, n in PROVIDERS[pid]["models"]]
    return known or [{"id": f"{pid}/{m}", "name": m} for m in json.loads((r or {}).get("models") or "[]")]


def list_() -> list[dict]:
    saved = {r["id"]: r for r in db.rows("select * from providers")}
    return [{"id": pid, "name": p["name"], "keysUrl": p["keys_url"], "connected": pid in saved,
             "locked": pid in saved and crypto.is_locked(saved[pid]["secret"]),  # the key must be entered again, or the keychain allowed
             "baseUrl": (saved.get(pid) or {}).get("base_url", ""), "models": _models(pid, saved.get(pid))}
            for pid, p in PROVIDERS.items()]


def provider_name(ref: str) -> str:
    """For the person's own server on the internet: its host."""
    pid = ref.split("/", 1)[0]
    own = db.row("select base_url from providers where id = 'custom'") if pid == "custom" else None
    return address.host(own["base_url"]) if own else PROVIDERS.get(pid, {}).get("name", pid)


def describe(ref: str) -> str:
    pid, _, model = ref.partition("/")
    if is_local(ref):
        return f"the local model {model}"
    return f"{next((n for m, n in PROVIDERS.get(pid, {}).get('models', []) if m == model), model)} from {provider_name(ref)}"


def default_model() -> str | None:
    """The chosen default, or the first model of the first provider with a key."""
    chosen = db.preference("defaultModel")
    ready = [p for p in list_() if p["connected"]]
    if chosen and ready:  # also one that is gone: another provider does not take its place unasked
        return chosen
    return next((p["models"][0]["id"] for p in ready if p["models"]), None)


def is_local(ref: str) -> bool:
    """On this computer, or on the private network if the person agreed to that address."""
    return ref.startswith("custom/") and (db.preference("customPlace") or {}).get("place") != "internet"


def usable(ref: str) -> bool:
    """Its provider is connected. A model of the person's own server must also be on its list."""
    p = next((p for p in list_() if p["id"] == ref.split("/", 1)[0] and p["connected"]), None)
    return bool(p) and (p["id"] != "custom" or any(m["id"] == ref for m in p["models"]))


def local_model() -> str | None:
    return next((m for p in list_() if p["id"] == "custom" and p["connected"] and p["models"] and is_local(m := p["models"][0]["id"])), None)


def cloud_model() -> str | None:
    """The default if it is a cloud model, or the first model of the first cloud provider with a key."""
    chosen = db.preference("defaultModel")
    if chosen and not is_local(chosen) and usable(chosen):
        return chosen
    return next((m for p in list_() if p["connected"] and p["models"] and not is_local(m := p["models"][0]["id"])), None)


def save(pid: str, api_key: str, base_url: str, models: list[str]) -> None:
    db.execute("insert into providers (id, secret, base_url, models) values (?, ?, ?, ?) on conflict (id) do update set "
               "secret = excluded.secret, base_url = excluded.base_url, models = excluded.models",
               pid, crypto.seal({"key": api_key}), base_url, json.dumps(models))


def remove(pid: str) -> None:
    db.execute("delete from providers where id = ?", pid)


def resolve(ref: str | None) -> tuple[str, str, str, str]:
    """'anthropic/claude-opus-5-6' (or None for the default) -> (provider, model, API key, base URL)."""
    saved = {r["id"]: r for r in db.rows("select * from providers")}
    ref = ref or default_model()
    if not ref:
        raise LlmNotSetUp()
    if not usable(ref):
        raise ModelGone(ref)
    pid, model = ref.split("/", 1)
    if pid == "custom":  # a name may lead somewhere else than on the day it was saved
        agreed = db.preference("customPlace") or {}
        try:
            address.check(saved[pid]["base_url"], agreed.get("place", "") if agreed.get("url") == saved[pid]["base_url"] else "")
        except ConnectorError as e:
            raise LlmNotSetUp(f"Nothing was sent to your AI server. {e.message}", "Open Settings, then AI models, and check the server's address.") from None
    return pid, model, crypto.open_(saved[pid]["secret"]).get("key", ""), saved[pid]["base_url"] or PROVIDERS[pid]["base_url"]
