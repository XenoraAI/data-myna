"""DataMyna engine: a small HTTP server on 127.0.0.1 that only the app can talk to.

  routers/     HTTP: request models and error mapping
  service/     use cases: questions, Investigate, the SQL Editor, data sources
  adapters/    one class per database engine (+ factory)
  files/       CSV, Excel and JSON files into DuckDB
  llm/         AI providers, prompts, SQL generation
  semantic/    what the AI knows about a source (YAML)
  security/    SQL guard, encryption of saved secrets
  repository/  the app's own SQLite database
  domain/      models, errors, ports (no I/O)

Started by the app (electron/engine.ts) through run.py. Prints {"port": ...} on stdout once it listens, and
exits when its stdin closes (after stopping what still runs), so it can never outlive the app."""
import asyncio
import hmac
import json
import os
import socket
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from common import cancel, config
from common.logger import get_logger
from domain.errors import ConnectorError
from repository import db
from routers import ask, conversations, datasources, editor, quality, settings
from semantic import old_marks

# The page keeps its saved tabs under this address, so it has the app's first name for good.
ORIGINS = ["app://app"] + ([o] if (o := os.getenv("DM_DEV_ORIGIN")) else [])


@asynccontextmanager
async def lifespan(_app):
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(32))
    yield


logger = get_logger(__name__)
app = FastAPI(title="DataMyna engine", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
for r in (ask, conversations, datasources, editor, quality, settings):
    app.include_router(r.router)


@app.middleware("http")
async def only_the_app(request: Request, call_next):
    sent = request.headers.get("authorization", "")
    if not config.TOKEN or not hmac.compare_digest(sent.encode(), f"Bearer {config.TOKEN}".encode()):
        return JSONResponse({"detail": {"code": "UNAUTHORIZED", "message": "Not allowed", "hint": None}}, 401)
    return await call_next(request)


# Added last so it runs first: a preflight request carries no token.
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
def health():
    return {"status": "ok"}


def _exit_with_the_app(app_pipe: int):
    while os.read(app_pipe, 1024):
        pass
    cancel.stop_all()
    os._exit(0)


def _problem(e: Exception) -> dict:
    if isinstance(e, ConnectorError):
        return {"code": e.code, "message": e.message, "hint": e.hint}
    return {"code": "DATA", "message": "The app's data could not be opened.", "hint": f"{e}. The data is in {config.DATA_DIR}."}


def serve(repair: str = "") -> None:
    try:
        db.open_checked(repair)
    except (ConnectorError, OSError, sqlite3.Error) as e:  # the app shows it, and can start the engine again
        logger.error("the app's database: %s", e)
        print(json.dumps({"problem": _problem(e)}), flush=True)
        return
    old_marks.remove()
    threading.Thread(target=db.keep_copies, daemon=True).start()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    # Wait on a copy of stdin, and leave an empty one in its place. On Windows, while a thread reads the standard input, a
    # library that looks at it when it loads never returns, as those for predictions do.
    app_pipe = os.dup(0)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    threading.Thread(target=_exit_with_the_app, args=(app_pipe,), daemon=True).start()
    print(json.dumps({"port": sock.getsockname()[1]}), flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).run(sockets=[sock])
