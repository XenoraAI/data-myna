"""Maps domain errors to HTTP and runs blocking work (DB drivers, LLM) off the event loop."""
import asyncio
import json
import logging
import sqlite3

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from common import cancel
from common.logger import get_logger
from domain.errors import ConnectorError, NotFound, WouldLose
from security.personal import without_values
from security.sql_guard import UnsafeSQL

logger = get_logger(__name__)
# The user's database, the AI provider or input validation said no. Anything else is a fault of ours.
_ORDINARY = {"openai", "anthropic", "psycopg", "pymysql", "pytds", "pymongo", "duckdb", "llm", "pydantic_core"}


def _provider_error(e: Exception) -> dict:
    status = getattr(e, "status_code", None)
    body = getattr(e, "body", None)
    inner = body.get("error", body) if isinstance(body, dict) else body
    said = str(inner.get("message") if isinstance(inner, dict) else inner or e).strip()[:400]
    if status in (401, 403) or (status == 400 and "api key" in said.lower()):
        return {"code": "LLM_KEY", "message": "The AI provider did not accept the API key.", "hint": "Check the key in Settings, AI models."}
    if status == 402 or "credit" in said.lower() or "quota" in said.lower():
        return {"code": "LLM_CREDIT", "message": "The AI provider account has no credit left for this request.", "hint": said}
    if status == 429:
        return {"code": "LLM_BUSY", "message": "The AI provider is limiting requests right now.", "hint": "Wait a moment and try again."}
    if status == 404:
        return {"code": "LLM_MODEL", "message": "This AI model is not available to your key.", "hint": "Choose another model. " + said}
    if status and status < 500:
        return {"code": "LLM_REJECTED", "message": f"The AI provider refused the request: {said}", "hint": None}
    if status:
        return {"code": "LLM_UNAVAILABLE", "message": "The AI provider has a problem right now.", "hint": "Try again in a minute."}
    return {"code": "LLM_UNREACHABLE", "message": "The AI provider could not be reached.", "hint": "Check your internet connection."}


def to_http(e: Exception) -> HTTPException:
    if isinstance(e, HTTPException):
        return e
    if isinstance(e, NotFound):
        return HTTPException(404, {"code": e.code, "message": e.message, "hint": None})
    if isinstance(e, WouldLose):
        return HTTPException(400, {"code": e.code, "message": e.message, "hint": e.hint, "tables": e.tables})
    if isinstance(e, ConnectorError):
        return HTTPException(400, {"code": e.code, "message": e.message, "hint": e.hint})
    if isinstance(e, UnsafeSQL):
        return HTTPException(400, {"code": "UNSAFE_SQL", "message": str(e), "hint": None})
    if type(e).__module__.split(".")[0] in ("openai", "anthropic"):
        return HTTPException(400, _provider_error(e))
    if isinstance(e, sqlite3.DatabaseError) and ("malformed" in str(e) or "not a database" in str(e)):
        return HTTPException(400, {"code": "DAMAGED", "message": "The file with your chats, data sources and settings is damaged.", "hint": "Close DataMyna and open it again: it offers a good copy."})
    # PyMySQL: (code, message). python-tds: the server's words are in .text
    msg = str(getattr(e, "text", None) or (e.args[-1] if type(e).__module__.startswith("pymysql") and e.args else e)).strip()
    return HTTPException(400, {"code": type(e).__name__.upper(), "message": msg or type(e).__name__, "hint": None})


def log(e: Exception) -> None:
    if not isinstance(e, (HTTPException, ConnectorError, UnsafeSQL)):
        ordinary = type(e).__module__.split(".")[0] in _ORDINARY
        logger.log(logging.INFO if ordinary else logging.ERROR, "request failed: %s: %s", type(e).__name__,
                   getattr(e, "body", None) or (without_values(str(e), "", set()) if ordinary else e), exc_info=not ordinary)


async def run(fn, *args, run_id: str | None = None, **kw):
    """run_id: lets POST /cancel/{run_id} stop it."""
    try:
        with cancel.start(run_id):
            return await asyncio.to_thread(fn, *args, **kw)
    except Exception as e:
        log(e)
        raise to_http(e)


class _Events(StreamingResponse):
    """The page is gone (window closed or reloaded): nobody will read the answer, so the work stops."""
    run_id = ""

    async def listen_for_disconnect(self, receive) -> None:
        await super().listen_for_disconnect(receive)
        await asyncio.to_thread(cancel.cancel, self.run_id)


def stream(source, run_id: str) -> StreamingResponse:
    """The events of a generator as NDJSON, one object per line; an error is the last one: {"type": "error", ...}.
    Sync generator: Starlette iterates it in worker threads, so blocking LLM and database calls are fine."""
    def lines():
        with cancel.registered(run_id) as run_:
            while True:
                try:
                    with cancel.active(run_):  # each step may run in another thread
                        ev = next(source, None)
                        cancel.check()  # a step that carries on without its AI text must not hide a Stop
                except Exception as e:  # headers are already sent: report in-band
                    log(e)
                    yield json.dumps({"type": "error", **to_http(e).detail}) + "\n"
                    return
                if ev is None:
                    return
                yield json.dumps(ev, default=str) + "\n"

    response = _Events(lines(), media_type="application/x-ndjson")
    response.run_id = run_id
    return response
