"""Columns of two data sources that hold the same thing, as the person confirmed. One row per pair of columns; the
smaller (source, column) comes first."""
from repository import db

_SAME = "left_source = ? and left_column = ? and right_source = ? and right_column = ?"


def add(a: tuple[str, str], b: tuple[str, str]) -> None:
    db.execute("insert or ignore into source_match (left_source, left_column, right_source, right_column) values (?, ?, ?, ?)", *min(a, b), *max(a, b))


def remove(a: tuple[str, str], b: tuple[str, str]) -> None:
    db.execute(f"delete from source_match where {_SAME}", *min(a, b), *max(a, b))


def ends(ids: list[str]) -> set[frozenset]:
    """Those between these sources, as {(source, column), (source, column)}."""
    return {frozenset({(r["left_source"], r["left_column"]), (r["right_source"], r["right_column"])})
            for r in db.rows("select * from source_match") if r["left_source"] in ids and r["right_source"] in ids}


def list_(ds_id: str) -> list[dict]:
    """Those of one source, with that source on the left."""
    out = []
    for r in db.rows("select m.*, a.name as left_name, b.name as right_name from source_match m join datasources a on a.id = left_source "
                     "join datasources b on b.id = right_source where ? in (left_source, right_source) order by a.name, b.name, left_column", ds_id):
        l, r_ = ({"source": r[f"{s}_source"], "name": r[f"{s}_name"], "column": r[f"{s}_column"]} for s in ("left", "right"))
        out.append({"left": l, "right": r_} if l["source"] == ds_id else {"left": r_, "right": l})
    return out
