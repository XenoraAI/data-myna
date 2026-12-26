"""Connecting databases and files, and saved data sources."""
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from files import sample, store
from routers.app import TENANT, sources
from routers.errors import run

router = APIRouter(tags=["data sources"])
Connector = Literal["postgres", "mysql", "mariadb", "sqlserver", "mongodb"]


class ConnBody(BaseModel):
    connector: Connector
    connection: dict[str, Any] = {}
    datasourceId: str | None = None  # editing a saved source: blank secrets keep their saved values


class CreateBody(ConnBody):
    name: str
    tables: list[str] = Field(default=[], max_length=500)  # none: they are selected afterwards, and questions wait until then
    readOnly: bool = False  # for the SQL Editor
    enrich: bool = False  # let the AI describe the tables
    settings: dict[str, Any] = {}


class PatchBody(BaseModel):
    name: str | None = None
    connection: dict[str, Any] | None = None
    tables: list[str] | None = Field(default=None, min_length=1, max_length=500)
    enrich: bool = False
    semanticYaml: str | None = Field(default=None, max_length=500_000)
    settings: dict[str, Any] | None = None
    leave: bool = False  # the person agreed that another database does not use everything that was written


class PreviewBody(BaseModel):
    path: str
    delimiter: str | None = None
    encoding: str | None = None
    taken: list[str] = []


class FileItem(BaseModel):
    path: str
    file: str
    sheet: str | None = None
    delimiter: str | None = None
    encoding: str | None = None
    table: str
    mode: Literal["", "new", "add"] = ""  # new: refused when the table is there; add: its rows go into the table; "": replaces it


class FilesBody(BaseModel):
    name: str
    items: list[FileItem] = Field(min_length=1, max_length=200)
    enrich: bool = False
    settings: dict[str, Any] = {}


class FilesPatch(BaseModel):
    items: list[FileItem] = Field(default=[], max_length=200)
    remove: list[str] = []
    enrich: bool = False
    lose: list[str] = []  # tables whose changes from the SQL Editor may be replaced: the person agreed


class LoseBody(BaseModel):
    lose: list[str] = []


@router.post("/connections/test")
async def test_connection(b: ConnBody):
    return await run(lambda: sources.test(sources.typed(TENANT, b.connector, b.connection, b.datasourceId)))


@router.post("/connections/databases")
async def list_databases(b: ConnBody):
    return await run(lambda: sources.databases(sources.typed(TENANT, b.connector, b.connection, b.datasourceId)))


@router.post("/connections/schema")
async def read_schema(b: ConnBody):
    return await run(lambda: sources.read_schema(sources.typed(TENANT, b.connector, b.connection, b.datasourceId)))


@router.post("/files/preview")
async def preview_file(b: PreviewBody):
    return await run(store.preview, b.path, b.delimiter, b.encoding, set(b.taken))


@router.get("/datasources")
async def list_sources():
    return await run(sources.list_all, TENANT)


@router.post("/datasources", status_code=201)
async def create_source(b: CreateBody):
    return await run(sources.create, TENANT, b)


@router.post("/datasources/files", status_code=201)
async def create_from_files(b: FilesBody):
    return await run(sources.create_from_files, TENANT, b.name, [i.model_dump() for i in b.items], b.enrich, b.settings)


@router.post("/datasources/sample", status_code=201)
async def create_sample():
    return await run(sample.create, sources, TENANT)


@router.get("/datasources/{ds_id}")
async def get_source(ds_id: str):
    return await run(sources.get, TENANT, ds_id)


@router.patch("/datasources/{ds_id}")
async def update_source(ds_id: str, b: PatchBody):
    return await run(sources.update, TENANT, ds_id, b)


class FormBody(BaseModel):
    base: str = Field(max_length=2_000_000)
    context: dict[str, Any]
    lose: bool = False


class ContextBody(BaseModel):
    saved: str = Field(max_length=2_000_000)
    base: str = Field(max_length=2_000_000)
    context: dict[str, Any] | None = None
    lose: bool = False


class TextBody(BaseModel):
    text: str = Field(max_length=2_000_000)


@router.get("/datasources/{ds_id}/context")
async def get_context(ds_id: str):
    return await run(sources.context, TENANT, ds_id)


@router.get("/datasources/{ds_id}/schema-facts")
async def schema_facts(ds_id: str):
    return await run(sources.schema_facts, TENANT, ds_id)


@router.put("/datasources/{ds_id}/context")
async def save_context(ds_id: str, b: ContextBody):
    return await run(sources.save_context, TENANT, ds_id, b.saved, b.base, b.context, b.lose)


@router.post("/datasources/{ds_id}/context/form")
async def context_form(ds_id: str, b: TextBody):
    """Typed text, for the form. Saves nothing."""
    return await run(sources.context_form, TENANT, ds_id, b.text)


@router.post("/datasources/{ds_id}/context/text")
async def context_text(ds_id: str, b: FormBody):
    """The form as text. Saves nothing."""
    return await run(sources.context_text, TENANT, ds_id, b.base, b.context, b.lose)


class DescribeBody(BaseModel):
    runId: str
    tables: list[str] | None = None


@router.post("/datasources/{ds_id}/describe")
async def describe_source(ds_id: str, b: DescribeBody):
    return await run(sources.describe, TENANT, ds_id, b.tables, run_id=b.runId)


class SuggestTermsBody(BaseModel):
    runId: str
    schemas: list[str] = Field(default=[], max_length=500)


class TermBody(BaseModel):
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")
    description: str = Field(default="", max_length=1000)
    sql: str = Field(default="", max_length=20_000)
    tables: list[str] = Field(default=[], max_length=500)
    replaces: str = Field(default="", max_length=200)


@router.post("/datasources/{ds_id}/terms/suggest")
async def suggest_terms(ds_id: str, b: SuggestTermsBody):
    """Asks the AI. Saves nothing."""
    return await run(sources.suggest_terms, TENANT, ds_id, b.schemas, run_id=b.runId)


@router.put("/datasources/{ds_id}/terms", status_code=204)
async def set_term(ds_id: str, b: TermBody):
    await run(sources.set_term, TENANT, ds_id, b.name, b.description, b.sql, b.tables, b.replaces)


@router.post("/datasources/{ds_id}/files")
async def update_files(ds_id: str, b: FilesPatch):
    return await run(sources.update_files, TENANT, ds_id, [i.model_dump() for i in b.items], b.remove, b.enrich, b.lose)


@router.post("/datasources/{ds_id}/refresh")
async def refresh_source(ds_id: str, b: LoseBody = LoseBody()):
    return await run(sources.refresh, TENANT, ds_id, b.lose)


@router.post("/datasources/{ds_id}/undo-load")
async def undo_load(ds_id: str, b: LoseBody = LoseBody()):
    return await run(sources.undo_load, TENANT, ds_id, b.lose)


@router.delete("/datasources/{ds_id}", status_code=204)
async def delete_source(ds_id: str):
    await run(sources.delete, TENANT, ds_id)
