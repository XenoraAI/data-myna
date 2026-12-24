"""Saved chats."""
import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from repository import db
from routers.errors import run

router = APIRouter(prefix="/conversations", tags=["conversations"])
COLS = "id, source, title, pinned, created_at as createdAt, updated_at as updatedAt"


class SaveBody(BaseModel):
    source: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    messages: list[dict[str, Any]] = Field(max_length=2000)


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
    # The title is kept once set, so a rename survives later turns.
    return _out(db.row(f"insert into conversations (id, source, title, messages, created_at, updated_at) values (?, ?, ?, ?, ?, ?) "
                       f"on conflict (id) do update set messages = excluded.messages, updated_at = excluded.updated_at returning {COLS}",
                       cid, b.source, b.title, json.dumps(b.messages), db.now(), db.now()))


def _patch(cid: str, b: PatchBody) -> dict:
    """Rename or pin. Neither moves the chat in the list."""
    return _out(db.row(f"update conversations set title = coalesce(?, title), pinned = coalesce(?, pinned) where id = ? returning {COLS}",
                       b.title, b.pinned, cid))


@router.get("")
async def list_conversations(q: str = ""):
    return await run(_list, q.strip())


@router.get("/{cid}")
async def get_conversation(cid: str):
    return await run(lambda: _out(db.row(f"select {COLS}, messages from conversations where id = ?", cid)))


@router.put("/{cid}")
async def save_conversation(cid: str, b: SaveBody):
    return await run(_save, cid, b)


@router.patch("/{cid}")
async def patch_conversation(cid: str, b: PatchBody):
    return await run(_patch, cid, b)


@router.delete("/{cid}", status_code=204)
async def delete_conversation(cid: str):
    await run(db.execute, "delete from conversations where id = ?", cid)
