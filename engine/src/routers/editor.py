"""SQL Editor: tables, run, AI help, history and saved queries."""
import secrets
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from repository import db
from routers.app import TENANT, editor
from routers.errors import run, stream, to_http
from service.datasource_service import to_api

router = APIRouter(prefix="/datasources/{ds_id}", tags=["editor"])
Sql = Field(min_length=1, max_length=100_000)
Script = Field(min_length=1, max_length=1_000_000)
MaxRows = Field(default=1000, ge=1, le=5000)


class Place(BaseModel):
    """Another database on the same server, and on PostgreSQL another schema. Empty: the source's own."""
    database: str = Field(default="", max_length=200)
    searchSchema: str = Field(default="", max_length=200)


class SqlBody(Place):
    sql: str = Script
    at: int | None = Field(default=None, ge=0)  # only the statement at this place


class Confirmed(BaseModel):
    """The token from the summary of the changes, and the name the person typed. See EditorService."""
    confirm: str | None = None
    typed: str = Field(default="", max_length=300)
    runId: str


class RunBody(SqlBody, Confirmed):
    maxRows: int = MaxRows


class PlanBody(SqlBody):
    runId: str


class ExportBody(Place):
    path: str
    sql: str | None = Field(default=None, min_length=1, max_length=1_000_000)
    at: int | None = Field(default=None, ge=0)
    columns: list[str] = []
    rows: list[list] = Field(default=[], max_length=5000)
    runId: str


class TableBody(BaseModel):
    database: str = Field(default="", max_length=200)
    schema_: str = Field(alias="schema")
    name: str


class RowsBody(TableBody):
    maxRows: int = MaxRows
    runId: str


class Edit(BaseModel):
    type: Literal["insert", "update", "delete"]
    key: dict[str, str | None] = {}
    set: dict[str, str | None] = {}
    was: dict[str, str | None] = {}


class EditsBody(TableBody, Confirmed):
    edits: list[Edit] = Field(min_length=1, max_length=500)


class ReadOnlyBody(BaseModel):
    database: str = Field(default="", max_length=200)
    on: bool


class AssistBody(BaseModel):
    action: Literal["write", "explain", "fix"]
    sql: str = Field(default="", max_length=100_000)
    prompt: str = Field(default="", max_length=4000)
    error: str = Field(default="", max_length=4000)
    schemas: list[str] = Field(default=[], max_length=500)  # those the person confirmed for this tab
    runId: str


class SaveBody(Place):
    name: str = Field(min_length=1, max_length=120)
    sql: str = Sql


@router.get("/databases")
async def databases(ds_id: str, refresh: bool = False):
    return await run(editor.databases, TENANT, ds_id, refresh)


@router.get("/schema")
async def schema(ds_id: str, refresh: bool = False, database: str = "", system: str = ""):
    return await run(editor.schema, TENANT, ds_id, refresh, database, system)


@router.get("/fields")
async def fields(ds_id: str, table: str, database: str = ""):
    return await run(editor.fields, TENANT, ds_id, table, database)


@router.post("/read-only")
async def read_only(ds_id: str, b: ReadOnlyBody):
    return to_api(await run(editor.set_read_only, TENANT, ds_id, b.database, b.on), detail=True)


@router.get("/objects/{kind}")
async def objects(ds_id: str, kind: Literal["routines", "indexes"], database: str = ""):
    return await run(editor.objects, TENANT, ds_id, kind, database)


@router.get("/structure")
async def structure(ds_id: str, schema: str, name: str, database: str = ""):
    return await run(editor.structure, TENANT, ds_id, schema, name, database)


@router.get("/definition")
async def definition(ds_id: str, id: str, database: str = ""):
    return await run(editor.definition, TENANT, ds_id, id, database)


# JavaScript counts places in a text in UTF-16 units, Python in characters.
def _to_js(sql: str, at: int | None) -> int | None:
    return None if at is None else len(sql[:at].encode("utf-16-le", "surrogatepass")) // 2


def _from_js(sql: str, at: int | None) -> int | None:
    return None if at is None else len(sql.encode("utf-16-le", "surrogatepass")[:at * 2].decode("utf-16-le", "ignore"))


def _answer(out: dict, sql: str = "") -> dict:
    for r in out["results"]:
        r.update({k: _to_js(sql, r[k]) for k in ("start", "end", "position")})
        if r["error"]:
            r["error"] = to_http(r["error"]).detail
    return out


@router.post("/run")
async def run_query(ds_id: str, b: RunBody):
    """One result per statement, errors included. Changes need the confirmation this sends back first."""
    return _answer(await run(editor.run, TENANT, ds_id, b.sql, b.maxRows, _from_js(b.sql, b.at), b.confirm, b.typed,
                             b.database, b.searchSchema, run_id=b.runId), b.sql)


@router.post("/plan")
async def plan(ds_id: str, b: PlanBody):
    return await run(editor.plan, TENANT, ds_id, b.sql, _from_js(b.sql, b.at), b.database, b.searchSchema, run_id=b.runId)


@router.post("/format")
async def format_sql(ds_id: str, b: SqlBody):
    return await run(editor.format, TENANT, ds_id, b.sql)


@router.post("/export")
def export(ds_id: str, b: ExportBody):
    return stream(editor.export(TENANT, ds_id, b.path, b.sql, b.sql and _from_js(b.sql, b.at), b.columns, b.rows, b.database, b.searchSchema), b.runId)


@router.post("/table-rows")
async def table_rows(ds_id: str, b: RowsBody):
    return await run(editor.table_rows, TENANT, ds_id, b.schema_, b.name, b.maxRows, b.database, run_id=b.runId)


@router.post("/edits")
async def edits(ds_id: str, b: EditsBody):
    return _answer(await run(editor.edit_rows, TENANT, ds_id, b.schema_, b.name, [e.model_dump() for e in b.edits], b.confirm, b.typed, b.database, run_id=b.runId))


@router.post("/assist")
async def assist(ds_id: str, b: AssistBody):
    return await run(editor.assist, TENANT, ds_id, b.action, b.sql, b.prompt, b.error, b.schemas, run_id=b.runId)


@router.get("/history")
async def history(ds_id: str):
    """The last 200 queries, repeats in a row shown once."""
    return await run(db.rows, """
        select id, question, sql, status, row_count as rowCount, elapsed_ms as elapsedMs, created_at as createdAt, database, schema from (
          select q.*, coalesce(p.database, '') as database, coalesce(p.schema, '') as schema,
                 lag(sql || char(0) || coalesce(p.database, '') || char(0) || coalesce(p.schema, '')) over (order by id) as earlier
          from query_log q left join query_place p on p.query_id = q.id where datasource_id = ? and sql is not null)
        where earlier is null or earlier <> sql || char(0) || database || char(0) || schema order by id desc limit 200""", ds_id)


def _save(ds_id: str, query_id: str | None, b: SaveBody) -> dict | None:
    with db.transaction():
        if query_id:
            row = db.row("update saved_queries set name = ?, sql = ?, updated_at = ? where id = ? and datasource_id = ? "
                         "returning id, name, sql, updated_at as updatedAt", b.name.strip(), b.sql, db.now(), query_id, ds_id)
        else:
            row = db.row("insert into saved_queries (id, datasource_id, name, sql, updated_at) values (?, ?, ?, ?, ?) "
                         "returning id, name, sql, updated_at as updatedAt", secrets.token_hex(8), ds_id, b.name.strip(), b.sql, db.now())
        if row:
            db.execute("insert or replace into saved_place (query_id, database, schema) values (?, ?, ?)", row["id"], b.database, b.searchSchema)
            row.update(database=b.database, schema=b.searchSchema)
        return row


@router.get("/saved")
async def saved(ds_id: str):
    return await run(db.rows, """
        select q.id, name, sql, updated_at as updatedAt, coalesce(p.database, '') as database, coalesce(p.schema, '') as schema
        from saved_queries q left join saved_place p on p.query_id = q.id where datasource_id = ? order by name""", ds_id)


@router.post("/saved", status_code=201)
async def save(ds_id: str, b: SaveBody):
    return await run(_save, ds_id, None, b)


@router.put("/saved/{query_id}")
async def resave(ds_id: str, query_id: str, b: SaveBody):
    return await run(_save, ds_id, query_id, b)


@router.delete("/saved/{query_id}", status_code=204)
async def unsave(ds_id: str, query_id: str):
    if await run(db.execute, "delete from saved_queries where id = ? and datasource_id = ?", query_id, ds_id):
        await run(db.execute, "delete from saved_place where query_id = ?", query_id)
