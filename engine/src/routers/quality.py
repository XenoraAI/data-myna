"""The Quality page, and verified questions. Only /verified/test asks the AI."""
from fastapi import APIRouter
from pydantic import BaseModel, Field

from routers.app import TENANT, quality, queries, sources
from routers.errors import run

router = APIRouter(tags=["quality"])
Question = Field(min_length=3, max_length=1000)
Sql = Field(min_length=1, max_length=20_000)


class VerifiedBody(BaseModel):
    question: str = Question
    sql: str = Sql
    replaces: str = Field(default="", max_length=1000)  # the question as it was before an edit


class QuestionBody(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class TestBody(QuestionBody):
    runId: str


class PreviewBody(BaseModel):
    sql: str = Sql
    runId: str


class HintBody(BaseModel):
    text: str = Field(min_length=3, max_length=1000)


class ResolvedBody(BaseModel):
    chat: str
    id: str
    resolved: bool


@router.get("/quality")
async def page(source: str = ""):
    return await run(quality.page, TENANT, source)


@router.post("/quality/resolved", status_code=204)
async def resolved(b: ResolvedBody):
    await run(quality.resolve, b.chat, b.id, b.resolved)


@router.post("/datasources/{ds_id}/verified", status_code=204)
async def add_verified(ds_id: str, b: VerifiedBody):
    await run(sources.add_verified, TENANT, ds_id, b.question, b.sql, b.replaces)


@router.delete("/datasources/{ds_id}/verified", status_code=204)
async def remove_verified(ds_id: str, b: QuestionBody):
    await run(sources.remove_verified, TENANT, ds_id, b.question)


@router.post("/datasources/{ds_id}/verified/preview")
async def preview(ds_id: str, b: PreviewBody):
    """The first rows of a query that a person wrote, before it is saved. Read-only."""
    return await run(lambda: queries.validate(TENANT, ds_id, b.sql, execute=True), run_id=b.runId)


@router.post("/datasources/{ds_id}/verified/test")
async def test(ds_id: str, b: TestBody):
    return await run(quality.test, TENANT, ds_id, b.question, run_id=b.runId)


@router.post("/datasources/{ds_id}/hints", status_code=204)
async def add_hint(ds_id: str, b: HintBody):
    """A rule for the business context."""
    await run(sources.add_hint, TENANT, ds_id, b.text)
