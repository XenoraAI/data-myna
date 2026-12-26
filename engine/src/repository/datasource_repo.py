"""Data source rows. The desktop app has one tenant, "local"; the services pass it on so they stay the same as on a server."""
import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from domain.errors import ConnectorError
from repository import db

JSON_COLS = ("tags", "config", "tables", "settings", "stats")
TIME_COLS = ("created_at", "updated_at", "last_synced_at")
HISTORY = 2000  # queries kept per source; the editor lists the last 200


def _in(col: str, v):
    return json.dumps(v) if col in JSON_COLS else v


def _out(r: dict | None) -> dict | None:
    if r is None:
        return None
    for c in JSON_COLS:
        r[c] = json.loads(r[c]) if r[c] else None
    for c in TIME_COLS:
        r[c] = datetime.fromisoformat(r[c]) if r[c] else None
    return r


def new_id() -> str:
    return "ds_" + secrets.token_hex(8)


def list_(tenant_id: str) -> list[dict]:
    return [_out(r) for r in db.rows("select * from datasources order by name")]


def get(tenant_id: str, ds_id: str) -> dict | None:
    return _out(db.row("select * from datasources where id = ?", ds_id))


def name_taken(tenant_id: str, name: str, except_id: str | None = None) -> bool:
    return bool(db.row("select 1 from datasources where name = ? and id <> ?", name, except_id or ""))


def _write(sql: str, *args) -> dict | None:
    try:
        return _out(db.row(sql, *args))
    except sqlite3.IntegrityError as e:
        raise ConnectorError("NAME_TAKEN", "A data source with that name already exists.") from e


def insert(rec: dict) -> dict:
    rec = {**rec, "created_at": db.now(), "updated_at": db.now()}
    cols = list(rec)
    return _write(f"insert into datasources ({', '.join(cols)}) values ({', '.join('?' * len(cols))}) returning *",
                  *(_in(c, rec[c]) for c in cols))


def update(tenant_id: str, ds_id: str, patch: dict, synced: bool = False) -> dict | None:
    """synced=True also stamps last_synced_at."""
    if not patch and not synced:
        return get(tenant_id, ds_id)
    patch = {**patch, "updated_at": db.now(), **({"last_synced_at": db.now()} if synced else {})}
    return _write(f"update datasources set {', '.join(f'{c} = ?' for c in patch)} where id = ? returning *",
                  *(_in(c, v) for c, v in patch.items()), ds_id)


def replace_yaml(tenant_id: str, ds_id: str, old: str, new: str, stats: dict) -> bool:
    return db.execute("update datasources set semantic_yaml = ?, stats = ?, updated_at = ? where id = ? and semantic_yaml = ?",
                      new, json.dumps(stats), db.now(), ds_id, old) > 0


def delete(tenant_id: str, ds_id: str) -> bool:
    """Removes the source with everything that belongs to it."""
    with db.transaction():
        db.execute("delete from query_place where query_id in (select id from query_log where datasource_id = ?)", ds_id)
        db.execute("delete from query_log where datasource_id = ?", ds_id)
        db.execute("delete from saved_place where query_id in (select id from saved_queries where datasource_id = ?)", ds_id)
        db.execute("delete from saved_queries where datasource_id = ?", ds_id)
        db.execute("delete from suggestion where datasource_id = ?", ds_id)
        db.execute("delete from source_place where datasource_id = ?", ds_id)
        db.execute("delete from unselected_text where datasource_id = ?", ds_id)
        db.execute("delete from source_match where ? in (left_source, right_source)", ds_id)
        db.execute("delete from answer where chat in (select id from conversations where source = ?)", ds_id)
        db.execute("delete from verified_test where source = ?", ds_id)
        db.execute("delete from conversations where source = ?", ds_id)
        return db.execute("delete from datasources where id = ?", ds_id) > 0


def log_query(tenant_id: str, ds_id: str, email: str | None, question: str | None, sql: str | None, status: str,
              row_count: int | None, elapsed_ms: int | None, place: tuple[str, str] = ("", "")) -> None:
    new = db.row("insert into query_log (datasource_id, question, sql, status, row_count, elapsed_ms, created_at) "
                 "values (?, ?, ?, ?, ?, ?, ?) returning id", ds_id, question, sql, status, row_count, elapsed_ms, db.now())
    first = db.row("select id from query_log where datasource_id = ? order by id desc limit 1 offset ?", ds_id, HISTORY - 1)
    if first:  # the oldest one that stays
        db.execute("delete from query_place where query_id in (select id from query_log where datasource_id = ? and id < ?)", ds_id, first["id"])
        db.execute("delete from query_log where datasource_id = ? and id < ?", ds_id, first["id"])
    if any(place):
        db.execute("insert or replace into query_place (query_id, database, schema) values (?, ?, ?)", new["id"], *place)


def suggestions(ds_id: str, version: str) -> list[dict] | None:
    """The starter questions that the AI gave for this version of the business context."""
    r = db.row("select topics from suggestion where datasource_id = ? and version = ?", ds_id, version)
    return json.loads(r["topics"]) if r else None


def keep_suggestions(ds_id: str, version: str, topics: list[dict]) -> None:
    db.execute("insert or replace into suggestion (datasource_id, version, topics) values (?, ?, ?)", ds_id, version, json.dumps(topics))


def queries_7d(tenant_id: str) -> dict[str, int]:
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    return {r["datasource_id"]: r["n"] for r in db.rows(
        "select datasource_id, count(*) as n from query_log where question is not null and created_at > ? group by 1", since)}
