"""The app's own database: copies, a damaged file, the size of the history, and starter questions that send nothing."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from common import config
from domain.errors import ConnectorError
from repository import datasource_repo, db
from semantic import catalog

RUN = Path(__file__).resolve().parents[1] / "src" / "run.py"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "APP_DB", tmp_path / "app.db")
    yield tmp_path
    if getattr(db._local, "conn", None) and db._local.path == str(tmp_path / "app.db"):
        db._local.conn.close()
    db._local.path = None


def forget(home):
    """As if the app was closed."""
    db.connection().close()
    db._local.path = None
    db._migrated.discard(str(home / "app.db"))


def filled(home, n=300):
    db.open_checked()
    for i in range(n):
        db.set_preference(f"p{i}", "x" * 500)
    db.back_up()


def damage(home, how):
    forget(home)
    f = home / "app.db"
    raw = f.read_bytes()
    f.write_bytes({"text": b"not a database at all" * 500, "half": raw[: len(raw) // 2], "empty": b"", "middle": raw[:8192] + os.urandom(40000) + raw[48192:]}[how])
    return f.read_bytes()


@pytest.mark.parametrize("how", ["text", "half", "empty", "middle"])
def test_a_damaged_file_is_found_and_the_last_good_copy_comes_back(home, how):
    filled(home)
    bad = damage(home, how)
    for _ in range(2):  # Try again asks the same, and looking changes nothing
        with pytest.raises(ConnectorError) as e:
            db.open_checked()
        assert e.value.code == "DAMAGED" and "good copy from" in e.value.hint and (home / "app.db").read_bytes() == bad
    db.open_checked("restore")
    assert db.preference("p299") == "x" * 500
    [aside] = [p for p in home.glob("app-damaged-*.db")]
    assert aside.read_bytes() == bad and len(db._copies()) == 1


def test_a_damaged_copy_is_passed_over(home):
    filled(home)
    [good] = db._copies()
    (home / "backups" / "app-29990101-000000.db").write_bytes(b"junk" * 1000)
    damage(home, "half")
    db.open_checked("restore")
    assert db.preference("p1") and good.exists()


def test_a_restore_that_was_interrupted_is_finished(home):
    filled(home)
    forget(home)
    os.replace(home / "app.db", home / "app-restoring.db")
    db.open_checked()
    assert db.preference("p299") and not (home / "app-restoring.db").exists()


def test_without_a_copy_the_person_can_start_empty(home):
    db.open_checked()
    bad = damage(home, "text")
    for repair in ("", "restore"):
        with pytest.raises(ConnectorError) as e:
            db.open_checked(repair)
        assert e.value.code == "DAMAGED_NO_COPY"
    db.open_checked("empty")
    assert db.rows("select * from datasources") == [] and next(home.glob("app-damaged-*.db")).read_bytes() == bad


def test_a_good_file_is_never_replaced(home):
    filled(home, 5)
    db.set_preference("later", 1)
    forget(home)
    for repair in ("restore", "empty"):
        db.open_checked(repair)
        assert db.preference("later") == 1
        forget(home)
    assert not list(home.glob("app-damaged-*"))


def test_copies_are_whole_and_few(home, monkeypatch):
    filled(home)
    db.set_preference("later", 1)
    db.back_up()
    assert len(db._copies()) == 1  # not again so soon
    monkeypatch.setattr(db, "EVERY_S", 0)
    [first] = db._copies()
    for day in range(1, 6):  # as if it was made on earlier days
        shutil.copyfile(first, first.with_name(f"app-2026010{day}-120000.db"))
    conn = sqlite3.connect(home / "app.db", isolation_level=None)  # another writer in the middle of its work
    conn.execute("begin immediate")
    conn.execute("insert into preferences values ('unfinished', '1')")
    time.sleep(1.01)  # the name has the second
    db.back_up()
    conn.execute("commit")
    conn.close()
    copies = db._copies()
    assert [c.name for c in copies[2:]] == ["app-20260105-120000.db", "app-20260104-120000.db"] and first.exists() and all(db._good(c) for c in copies)
    assert os.name == "nt" or os.stat(copies[0]).st_mode & 0o077 == 0
    with sqlite3.connect(copies[0]) as c:
        got = {r[0] for r in c.execute("select key from preferences")}
    assert "later" in got and "unfinished" not in got
    time.sleep(1.01)
    db.back_up()  # the first copy of a day stays: what was deleted by mistake later that day is in it
    assert first.exists() and not copies[0].exists() and len(db._copies()) == 4
    copies = db._copies()
    forget(home)
    os.utime(home / "app.db", (0, 0))
    db.back_up()  # nothing changed
    assert db._copies() == copies and sorted((home / "backups").iterdir(), reverse=True) == copies


def test_a_newer_version_is_said_in_plain_words(home):
    db.open_checked()
    db.execute("pragma user_version = 99")
    forget(home)
    with pytest.raises(ConnectorError) as e:
        db.open_checked()
    assert e.value.code == "NEWER_DATA"


def test_the_engine_says_it_and_starts_again_with_the_choice(tmp_path):
    def start(**more):
        p = subprocess.Popen([sys.executable, str(RUN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p.stdin.write(json.dumps({"DATA_DIR": str(tmp_path), "TOKEN": "t", "SECRET_KEY": Fernet.generate_key().decode(), **more}).encode() + b"\n")
        p.stdin.flush()
        line = json.loads(p.stdout.readline())
        if "port" in line:
            for _ in range(50):
                if list((tmp_path / "backups").glob("app-*.db")):
                    break
                time.sleep(0.1)
        p.stdin.close()
        p.wait(20)
        return line
    assert "port" in start() and len(list((tmp_path / "backups").glob("app-*.db"))) == 1
    for end in ("-wal", "-shm"):
        (tmp_path / f"app.db{end}").unlink(missing_ok=True)
    (tmp_path / "app.db").write_bytes(b"junk" * 5000)
    said = start()["problem"]
    assert said["code"] == "DAMAGED" and said["message"].startswith("The file with your chats")
    assert start()["problem"]["code"] == "DAMAGED"
    assert "port" in start(REPAIR="restore") and "port" in start()


def test_the_history_keeps_the_newest(home, monkeypatch):
    monkeypatch.setattr(datasource_repo, "HISTORY", 5)
    db.open_checked()
    for i in range(12):
        datasource_repo.log_query("t", "a", None, None, f"select {i}", "ok", 1, 1, ("d", "s"))
        datasource_repo.log_query("t", "b", None, None, "select 1", "ok", 1, 1) if i < 3 else None
    assert [r["sql"] for r in db.rows("select sql from query_log where datasource_id = 'a' order by id")] == [f"select {i}" for i in range(7, 12)]
    assert db.row("select count(*) as n from query_log where datasource_id = 'b'")["n"] == 3 and db.row("select count(*) as n from query_place")["n"] == 5


def test_starter_questions_come_from_the_names():
    cat = {"tables": {"public.orders": {"columns": {"id": {}, "order_date": {}, "customer_id": {"joins": "c.id"}, "quantity": {}, "discount_amount": {}, "order_amount": {}, "status": {"values": {"paid": ""}}, "ssn": {"pii": "exclude"}}},
                      "staff": {"columns": {"id": {}, "email_status": {"pii": "mask"}, "salary_total": {"pii": "exclude"}}}, "product": {"columns": {"unit_price": {}, "category": {}}}, "empty": None}}
    assert catalog.starters(cat) == [
        {"name": "Orders", "questions": ["Total order amount by month", "Total order amount by status", "How many orders are there?"]},
        {"name": "Product", "questions": ["Average unit price by category", "How many rows are in product?"]},
        {"name": "Staff", "questions": ["How many rows are in staff?"]}, {"name": "Empty", "questions": ["How many rows are in empty?"]}]
    assert catalog.starters({}) == []
