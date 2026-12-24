"""AI provider keys and preferences. Keys go in and are never sent back."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from domain.errors import ConnectorError
from llm import client, providers
from repository import db
from routers.errors import run
from security import address, crypto
from service.cross_service import row_cap

router = APIRouter(prefix="/settings", tags=["settings"])


class KeyBody(BaseModel):
    apiKey: str = Field(default="", max_length=1000)
    baseUrl: str = Field(default="", max_length=500)
    agreed: Literal["", "network", "internet"] = ""  # the place of the server that the person said yes to


class RowsBody(BaseModel):
    rows: int = Field(ge=1000, le=500_000)


class ModelBody(BaseModel):
    model: str = Field(pattern=r"^[a-z]+/.{1,200}$")


def _settings() -> dict:
    return {"providers": providers.list_(), "defaultModel": providers.default_model(), "sourceRows": row_cap()}


def _keep_default() -> None:
    """A model that is the default because it was the first one stays it when the providers change."""
    now = providers.default_model()
    if now:
        db.set_preference("defaultModel", now)


def _save_key(pid: str, b: KeyBody) -> dict:
    if pid not in providers.PROVIDERS:
        raise HTTPException(404, {"code": "NOT_FOUND", "message": "Unknown provider", "hint": None})
    key, url = b.apiKey.strip(), b.baseUrl.strip()
    if key:
        crypto.need()
    place = address.check(url, b.agreed) if pid == "custom" else ""  # before anything goes there, the key included
    if pid != "custom" and not key:
        raise ConnectorError("NO_KEY", "Paste an API key.")
    models = client.check_key(pid, key, url if place else "")
    if pid == "custom" and not models:
        raise ConnectorError("NO_MODELS", "The server answered, but it has no models.", "Load or download a model there first.")
    _keep_default()
    if place:
        db.set_preference("customPlace", {"url": url, "place": place})
    providers.save(pid, key, url if place else "", models)
    return _settings()


def _remove_key(pid: str) -> dict:
    _keep_default()
    providers.remove(pid)
    return _settings()


def _default(b: ModelBody) -> dict:
    db.set_preference("defaultModel", b.model)
    return _settings()


def _rows(b: RowsBody) -> dict:
    db.set_preference("sourceRows", str(b.rows))
    return _settings()


@router.get("")
async def get_settings():
    return await run(_settings)


@router.put("/providers/{pid}")
async def save_key(pid: str, b: KeyBody):
    """Checks the key with the provider, then stores it."""
    return await run(_save_key, pid, b)


@router.delete("/providers/{pid}")
async def remove_key(pid: str):
    return await run(_remove_key, pid)


@router.put("/default-model")
async def set_default(b: ModelBody):
    return await run(_default, b)


@router.put("/source-rows")
async def set_rows(b: RowsBody):
    """The most rows a question over several sources reads from each."""
    return await run(_rows, b)
