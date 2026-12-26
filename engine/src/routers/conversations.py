"""Saved chats. A vote is part of the answer it is about."""
import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from repository import db, quality_repo
from routers.app import TENANT, queries
from routers.errors import run

router = APIRouter(prefix="/conversations", tags=["conversations"])
COLS = "id, source, title, pinned, created_at as createdAt, updated_at as updatedAt"


class Vote(BaseModel):
    value: Literal[1, -1]
    reason: Literal["number", "table", "misunderstood", "other"] | None = None
    note: str = Field(default="", max_length=1000)


class SaveBody(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    messages: list[dict[str, Any]] = Field(max_length=2000)

    @field_validator("messages")
    @classmethod
    def votes(cls, messages):
        for m in messages:
            if m.get("vote") is not None:
                Vote.model_validate(m["vote"])
        return messages


class PatchBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    pinned: bool | None = None


def _out(r: dict | None) -> dict:
    if not r:
        raise HTTPException(404, {"code": "NOT_FOUND", "message": "This chat was deleted.", "hint": None})
    r["pinned"] = bool(r["pinned"])
    if "messages" in r:
        r["messages"] = json.loads(r["messages"])
    return r


def _list(q: str) -> list[dict]:
    return [_out(r) for r in db.rows(f"select {COLS} from conversations where instr(lower(title), lower(?)) "
                                     "order by pinned desc, updated_at desc limit 500", q)]


def _save(cid: str, b: SaveBody) -> dict:
    # The title is kept once set, so a rename survives later turns. A vote alone does not move the chat in the list.
    same = " and ".join(f"json_extract(messages, '{p}') is json_extract(excluded.messages, '{p}')" for p in ("$[#-1].id", "$[0].id"))
    with db.transaction():
        quality_repo.fill(cid)  # its answers from before, with their own time
        saved = _out(db.row(f"insert into conversations (id, source, title, messages, created_at, updated_at) values (?, ?, ?, ?, ?, ?) "
                            f"on conflict (id) do update set messages = excluded.messages, "
                            f"updated_at = case when {same} then updated_at else excluded.updated_at end returning {COLS}",
                            cid, b.source, b.title, json.dumps(b.messages), db.now(), db.now()))
        disliked = quality_repo.index(cid, b.messages, db.now())
    if disliked:  # asked again, the AI answers anew
        queries.generator.forget(TENANT, b.source)
    return saved


def _delete(cid: str) -> None:
    """With its votes."""
    with db.transaction():
        db.execute("delete from answer where chat = ?", cid)
        db.execute("delete from conversations where id = ?", cid)


def _patch(cid: str, b: PatchBody) -> dict:
    """Rename or pin. Neither moves the chat in the list."""
    return _out(db.row(f"update conversations set title = coalesce(?, title), pinned = coalesce(?, pinned) where id = ? returning {COLS}",
                       b.title, b.pinned, cid))


@router.get("")
async def list_conversations(q: str = ""):
    return await run(_list, q.strip())


def _get(cid: str) -> dict:
    chat = _out(db.row(f"select {COLS}, messages from conversations where id = ?", cid))
    queries.fill_used(TENANT, chat["source"], chat["messages"])
    return chat


@router.get("/{cid}")
async def get_conversation(cid: str):
    return await run(_get, cid)


@router.put("/{cid}")
async def save_conversation(cid: str, b: SaveBody):
    return await run(_save, cid, b)


@router.patch("/{cid}")
async def patch_conversation(cid: str, b: PatchBody):
    return await run(_patch, cid, b)


@router.delete("/{cid}", status_code=204)
async def delete_conversation(cid: str):
    await run(_delete, cid)
