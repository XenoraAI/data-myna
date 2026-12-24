"""For the CI workflow: waits until every test database that is set answers. `walk` also makes the tables the app walk opens."""
import os
import sys
import time
from urllib.parse import unquote, urlsplit

import psycopg
import pymongo
import pymysql
import pytds


def connect(name, url):
    u = urlsplit(url)
    if name == "PG_TEST_URL":
        return psycopg.connect(url, autocommit=True, connect_timeout=3)
    if name == "MONGO_TEST_URL":
        return pymongo.MongoClient(url, serverSelectionTimeoutMS=3000).admin.command("ping")
    if name == "MSSQL_TEST_URL":
        return pytds.connect(u.hostname, "master", u.username, unquote(u.password), port=u.port or 1433, login_timeout=3)
    return pymysql.connect(host=u.hostname, port=u.port or 3306, user=u.username, password=unquote(u.password), connect_timeout=3)


for name in ("PG_TEST_URL", "MYSQL_TEST_URL", "MARIADB_TEST_URL", "MSSQL_TEST_URL", "MONGO_TEST_URL"):
    until = time.time() + 120
    while url := os.getenv(name):
        try:
            connect(name, url)
            print(name, "answers")
            break
        except Exception as e:
            if time.time() > until:
                sys.exit(f"{name}: no answer after two minutes ({type(e).__name__})")
            time.sleep(2)

if "walk" in sys.argv:
    with connect("PG_TEST_URL", os.environ["PG_TEST_URL"]) as c:
        for table in ("walk_city", "walk_area"):
            c.execute(f"create table if not exists {table} (id int primary key, name text)")
