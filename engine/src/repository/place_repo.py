"""What is known about each database that a data source was connected to: the tables that were there when they were last
read, and the business context that was written for it. The context is kept when the source moves to another database."""
import json

from repository import db


def get(ds_id: str, place: str) -> dict:
    """{seen: {table id: [columns]} or None, semantic_yaml: "" when nothing is kept}"""
    r = db.row("select seen, semantic_yaml from source_place where datasource_id = ? and place = ?", ds_id, place)
    return {"seen": json.loads(r["seen"]) if r and r["seen"] else None, "semantic_yaml": r["semantic_yaml"] if r else ""}


def saw(ds_id: str, place: str, tables: dict[str, list[str]]) -> None:
    db.execute("insert into source_place (datasource_id, place, seen) values (?, ?, ?) "
               "on conflict (datasource_id, place) do update set seen = excluded.seen", ds_id, place, json.dumps(tables))


def keep(ds_id: str, place: str, semantic_yaml: str) -> None:
    db.execute("insert into source_place (datasource_id, place, semantic_yaml) values (?, ?, ?) "
               "on conflict (datasource_id, place) do update set semantic_yaml = excluded.semantic_yaml", ds_id, place, semantic_yaml)


def unselected(ds_id: str, place: str) -> str:
    """What was written about tables that are not selected now, as business context. "": nothing."""
    r = db.row("select semantic_yaml from unselected_text where datasource_id = ? and place = ?", ds_id, place)
    return r["semantic_yaml"] if r else ""


def keep_unselected(ds_id: str, place: str, semantic_yaml: str) -> None:
    db.execute("insert into unselected_text (datasource_id, place, semantic_yaml) values (?, ?, ?) "
               "on conflict (datasource_id, place) do update set semantic_yaml = excluded.semantic_yaml", ds_id, place, semantic_yaml)
