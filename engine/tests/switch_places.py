"""Four small databases on the throwaway servers of test_editor_places.py, for tests that change the database of a source."""
from urllib.parse import urlsplit

import pymongo

from domain.models import ConnectionConfig
from routers.app import queries
from test_editor_places import URLS

HOME = {"postgres": "public", "sqlserver": "dbo"}
SHOP = {"customers": ("id name status", [(1, "Ann", "active"), (2, "Bo", "closed"), (3, "Cy", "active"), (4, "Di", "closed")]),
        "orders": ("id customer_id amount state", [(1, 1, 10, "paid"), (2, 2, 20, "open"), (3, 1, 30, "paid"), (4, 2, 40, "open")])}
PLACES = {
    "dm_one": SHOP,
    "dm_copy": {**SHOP, "orders": (SHOP["orders"][0], [(1, 1, 7, "sent"), (2, 1, 8, "lost"), (3, 1, 9, "sent"), (4, 1, 9, "lost")])},
    "dm_other": {"patients": ("id name", [(1, "Eve")]), "visits": ("id patient_id", [(1, 1)])},
    "dm_mixed": {"customers": ("id full_name country", [(1, "Flo", "NO"), (2, "Gil", "SE")]), "orders": SHOP["orders"], "invoices": ("id amount", [(1, 5)])},
}


def home(kind: str, place: str) -> str:
    return HOME.get(kind, place)


def connection(kind: str, place: str, mode: str = "fields") -> dict:
    u = urlsplit(URLS[kind])
    if mode == "uri":
        return {"mode": "uri", "uri": u._replace(path=f"/{place}").geturl(), "sslMode": "disable" if kind == "mongodb" else "prefer"}
    return {"mode": "fields", "host": u.hostname, "port": str(u.port), "username": u.username, "password": u.password, "database": place, "sslMode": "disable" if kind == "mongodb" else "prefer"}


def sql(kind: str, place: str, *statements: str) -> None:
    a = queries.get_connection(kind, ConnectionConfig.model_validate(connection(kind, place)))
    conn = a.connect(readonly=False)
    try:
        if kind == "postgres":
            conn.rollback()
        conn.autocommit(True) if callable(conn.autocommit) else setattr(conn, "autocommit", True)
        with conn.cursor() as c:
            for s in statements:
                c.execute(s)
    finally:
        conn.close()


def make(kind: str) -> None:
    drop(kind)
    if kind == "mongodb":
        with pymongo.MongoClient(URLS[kind]) as m:
            for place, tables in PLACES.items():
                for t, (cols, rows) in tables.items():
                    m[place][t].insert_many([dict(zip(cols.split(), r)) for r in rows])
        return
    start = {"postgres": "postgres", "sqlserver": "master"}.get(kind, "mysql")
    for place, tables in PLACES.items():
        sql(kind, start, f"create database {place}")
        for t, (cols, rows) in tables.items():
            types = ["int primary key" if c == "id" else "varchar(20)" if type(v) is str else "int" for c, v in zip(cols.split(), rows[0])]
            more = ", foreign key (customer_id) references customers(id)" if t == "orders" else ""
            sql(kind, place, f"create table {t} ({', '.join(map(' '.join, zip(cols.split(), types)))}{more})",
                f"insert into {t} values {', '.join(map(str, rows))}")


def drop(kind: str) -> None:
    if kind == "mongodb":
        with pymongo.MongoClient(URLS[kind]) as m:
            for place in PLACES:
                m.drop_database(place)
        return
    start = {"postgres": "postgres", "sqlserver": "master"}.get(kind, "mysql")
    for place in PLACES:
        if kind == "sqlserver":
            sql(kind, start, f"if db_id('{place}') is not null alter database {place} set single_user with rollback immediate")
        sql(kind, start, f"drop database if exists {place}" + (" with (force)" if kind == "postgres" else ""))
