"""Questions in plain English, and the Stop button."""
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from common import cancel
from routers.app import TENANT, agent, cross, queries
from routers.errors import run, stream
from domain.errors import ConnectorError
from repository import match_repo
from service.agent_service import escalated, needs_forecast

router = APIRouter(tags=["ask"])


class Turn(BaseModel):
    question: str = Field(max_length=4000)
    sql: str | None = Field(default=None, max_length=20_000)
    clarification: str | None = Field(default=None, max_length=4000)


class SendTo(BaseModel):
    """The person's choice for this chat: these sources are set to a local model, and may go to this provider."""
    provider: str = Field(max_length=50)
    sources: list[str] = Field(max_length=3)


Schemas = Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=500)]


class AskBody(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    history: list[Turn] = Field(default=[], max_length=50)  # earlier turns, oldest first
    others: list[str] = Field(default=[], max_length=2)  # more sources that the question is about
    sendTo: SendTo | None = None
    schemas: dict[str, Schemas] = Field(default={}, max_length=3)  # by source: those the person confirmed for this question
    mode: Literal["quick", "agent"] = "quick"
    runId: str


@router.post("/datasources/{ds_id}/ask")
def ask(ds_id: str, b: AskBody):
    """NDJSON, one object per line: {"type": "step"|"result"|"error", ...}. Quick mode sends only the result."""
    history = [t.model_dump() for t in b.history]
    send_to = b.sendTo and b.sendTo.model_dump()
    chosen = b.schemas.get(ds_id)

    def events():
        if b.others:
            if b.mode == "agent":
                raise ConnectorError("UNSUPPORTED", "Investigate works on one data source.", "Choose Quick, or ask about one source.")
            yield {"type": "result", "result": cross.query(TENANT, [ds_id, *b.others], b.question, history, send_to=send_to, schemas=b.schemas)}
        elif b.mode == "agent":
            yield from agent.investigate_stream(TENANT, ds_id, b.question, history, send_to=send_to, schemas=chosen)
        elif needs_forecast(b.question):
            for ev in agent.investigate_stream(TENANT, ds_id, b.question, history, send_to=send_to, schemas=chosen):
                if ev["type"] == "result":
                    escalated(ev["result"])
                yield ev
        else:
            yield {"type": "result", "result": queries.query(TENANT, ds_id, b.question, history, send_to=send_to, schemas=chosen)}

    return stream(events(), b.runId)


@router.post("/cancel/{run_id}")
async def cancel_run(run_id: str):
    return {"cancelled": await run(cancel.cancel, run_id)}


@router.get("/datasources/{ds_id}/suggestions")
async def suggestions(ds_id: str, schemas: Annotated[list[str], Query(max_length=500)] = []):
    """Starter questions. Sends nothing to the AI."""
    return await run(queries.suggestions, TENANT, ds_id, schemas)


class SuggestBody(BaseModel):
    runId: str
    schemas: Schemas = []


@router.post("/datasources/{ds_id}/suggestions")
async def suggest(ds_id: str, b: SuggestBody):
    """Asks the AI for starter questions."""
    return await run(queries.suggest, TENANT, ds_id, b.schemas, run_id=b.runId)


class End(BaseModel):
    source: str = Field(max_length=200)
    column: str = Field(min_length=1, max_length=500)


class MatchBody(BaseModel):
    """Two columns that hold the same thing, in two sources."""
    left: End
    right: End

    def ends(self) -> tuple[tuple[str, str], tuple[str, str]]:
        return (self.left.source, self.left.column), (self.right.source, self.right.column)


@router.get("/datasources/{ds_id}/matches")
async def list_matches(ds_id: str):
    return await run(cross.matches, TENANT, ds_id)


@router.post("/matches", status_code=204)
async def confirm_match(b: MatchBody):
    await run(cross.confirm, TENANT, *b.ends())


@router.post("/matches/remove", status_code=204)
async def remove_match(b: MatchBody):
    await run(match_repo.remove, *b.ends())
