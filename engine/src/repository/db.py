"""The app's own database: one SQLite file in the user's data folder."""
import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from common import config
from common.logger import get_logger
from domain.errors import ConnectorError

logger = get_logger(__name__)

# One entry per schema version, applied in order. Never edit an entry that has shipped: add a new one.
MIGRATIONS = ["""
create table datasources (
  id text primary key, tenant_id text not null, name text not null collate nocase unique, description text not null default '',
  connector text not null, environment text not null default 'production', tags text, config text, secret text,
  tables text, semantic_yaml text, settings text, stats text, status text not null, status_message text,
  created_by text, server_version text, created_at text not null, updated_at text not null, last_synced_at text);
create table conversations (
  id text primary key, source text not null, title text not null, messages text not null,
  pinned integer not null default 0, created_at text not null, updated_at text not null);
create index conversations_recent on conversations (pinned desc, updated_at desc);
create table query_log (
  id integer primary key, datasource_id text not null, question text, sql text, status text,
  row_count integer, elapsed_ms integer, created_at text not null);
create index query_log_recent on query_log (datasource_id, id desc);
create table saved_queries (
  id text primary key, datasource_id text not null, name text not null, sql text not null, updated_at text not null);
create table providers (id text primary key, secret text, base_url text not null default '', models text);
create table preferences (key text primary key, value text not null);
"""]

_local = threading.local()
_ready = threading.Lock()
_migrated: set[str] = set()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _open() -> sqlite3.Connection:
    conn = sqlite3.connect(config.APP_DB, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma journal_mode = wal")
    return conn


# Where a query in the history or a saved query runs, if not in the source's own place, columns that match between
# sources, what the Quality page lists, and what is known of each database a source was connected to. Tables on the side, not a migration: an older version of the app does not
# see them, and can still open the data.
_SIDE = """
create table if not exists query_place (query_id integer primary key, database text not null, schema text not null);
create table if not exists saved_place (query_id text primary key, database text not null, schema text not null);
create table if not exists source_match (left_source text not null, left_column text not null, right_source text not null,
  right_column text not null, primary key (left_source, left_column, right_source, right_column));
create table if not exists suggestion (datasource_id text primary key, version text not null, topics text not null);
create table if not exists answer (chat text not null, id text not null, others text not null, question text not null, sql text, status text not null,
  repairs integer not null, error text, model text, vote integer, reason text, note text, created_at text not null, resolved_at text, primary key (chat, id));
create table if not exists verified_test (source text not null, question text not null, sql text not null, result text not null, primary key (source, question));
create table if not exists source_place (datasource_id text not null, place text not null, seen text, semantic_yaml text not null default '', primary key (datasource_id, place));
create table if not exists unselected_text (datasource_id text not null, place text not null, semantic_yaml text not null, primary key (datasource_id, place));"""


def _migrate(conn: sqlite3.Connection) -> None:
    _tables(conn)
    conn.executescript(_SIDE)


def _tables(conn: sqlite3.Connection) -> None:
    version = conn.execute("pragma user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise ConnectorError("NEWER_DATA", "This data was saved by a newer version of DataMyna.", "Update the app to open it. Nothing was changed.")
    if version == len(MIGRATIONS):
        return
    if version:  # an update must never cost anyone their data
        conn.execute("pragma wal_checkpoint(truncate)")
        shutil.copyfile(config.APP_DB, config.APP_DB.with_suffix(f".v{version}.bak"))
    for n, script in enumerate(MIGRATIONS[version:], version + 1):
        conn.executescript(f"begin; {script}; pragma user_version = {n}; commit;")


def connection() -> sqlite3.Connection:
    """This thread's connection."""
    path = str(config.APP_DB)
    if getattr(_local, "path", None) != path:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        conn = _open()
        with _ready:
            if path not in _migrated:
                _migrate(conn)
                _migrated.add(path)
        _local.conn, _local.path = conn, path
    return _local.conn


# ── copies, and a damaged file ────────────────────────────────────────────
KEEP = 3  # days with a copy
EVERY_S = 1800


def _good(path: Path) -> bool:
    """A whole database of this app. Opened read-only: looking must not change a damaged file."""
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as c:
            return c.execute("pragma quick_check(1)").fetchone()[0] == "ok" and bool(c.execute("pragma user_version").fetchone()[0])
    except sqlite3.OperationalError as e:
        if "locked" in str(e) or "unable to open" in str(e) or "disk I/O" in str(e):
            raise  # not a matter of what is inside
        return False
    except sqlite3.DatabaseError:
        return False


def _copies() -> list[Path]:
    """The newest first."""
    return sorted((config.DATA_DIR / "backups").glob("app-*.db"), reverse=True)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y%m%d-%H%M%S")


def _made(copy: Path) -> datetime:
    return datetime.strptime(copy.stem, "app-%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)


def back_up() -> None:
    """A consistent copy, also while the app writes, if something changed since the last one. The first and the newest
    copy of each of the last days stay: what was deleted by mistake during a day is still in its first one."""
    copies = _copies()
    files = [f for f in (config.APP_DB, config.APP_DB.with_name(config.APP_DB.name + "-wal")) if f.exists()]
    if copies and (time.time() - _made(copies[0]).timestamp() < EVERY_S or max(f.stat().st_mtime for f in files) < copies[0].stat().st_mtime):
        return
    folder = config.DATA_DIR / "backups"
    folder.mkdir(exist_ok=True)
    unfinished = folder / "unfinished.db"
    unfinished.unlink(missing_ok=True)
    os.close(os.open(unfinished, os.O_CREAT | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(config.APP_DB, timeout=10)) as src, closing(sqlite3.connect(unfinished)) as dst:
        src.backup(dst)
        dst.execute("pragma journal_mode = delete")  # one file, without a second one beside it
    if not _good(unfinished):  # never in place of a good one
        unfinished.unlink()
        raise sqlite3.DatabaseError("the copy is damaged")
    os.replace(unfinished, folder / f"app-{_stamp(datetime.now(timezone.utc))}.db")
    days = list(dict.fromkeys(_made(c).date() for c in _copies()))[:KEEP]
    for day in {_made(c).date() for c in _copies()}:
        of_day = [c for c in _copies() if _made(c).date() == day]
        for c in of_day[1:-1] if day in days else of_day:
            c.unlink()


def keep_copies() -> None:
    """Runs beside the app for as long as it is open."""
    while True:
        try:
            back_up()
        except (OSError, sqlite3.Error) as e:  # a full disk must not stop the app
            logger.warning("no backup of the app's database: %s", e)
        time.sleep(EVERY_S)


def _put_aside() -> None:
    """The damaged file stays, under another name, with what SQLite keeps beside it."""
    name = f"app-damaged-{_stamp(datetime.now(timezone.utc))}.db"
    for end in ("-wal", "-shm", ""):
        file = config.APP_DB.with_name(config.APP_DB.name + end)
        if file.exists():
            os.replace(file, config.APP_DB.with_name(name + end))


def open_checked(repair: str = "") -> None:
    """Before the app starts. repair: what the person chose for a damaged file, "restore" or "empty"."""
    file, fresh = config.APP_DB, config.APP_DB.with_name("app-restoring.db")
    if fresh.exists() and not file.exists():  # stopped in the middle of the last step below
        os.replace(fresh, file)
    if file.exists() and not (_good(file) if file.stat().st_size else not _copies()):
        copy = next((c for c in _copies() if _good(c)), None)
        if repair == "restore" and copy:
            shutil.copyfile(copy, fresh)
            _put_aside()
            os.replace(fresh, file)
        elif repair == "empty":
            _put_aside()
        elif copy:
            raise ConnectorError("DAMAGED", "The file with your chats, data sources and settings is damaged.",
                                 f"There is a good copy from {_made(copy).astimezone():%d %B %Y, %H:%M}. What was added after that is not in it. The damaged file is kept.")
        else:
            raise ConnectorError("DAMAGED_NO_COPY", "The file with your chats, data sources and settings is damaged, and there is no good copy.",
                                 f"You can start with empty settings. The damaged file is kept in {config.DATA_DIR}, and your databases and files are not touched.")
    connection()  # creates or upgrades it


def rows(sql: str, *args) -> list[dict]:
    return [dict(r) for r in connection().execute(sql, args).fetchall()]


def row(sql: str, *args) -> dict | None:
    return next(iter(rows(sql, *args)), None)


def execute(sql: str, *args) -> int:
    return connection().execute(sql, args).rowcount


@contextmanager
def transaction():
    conn = connection()
    conn.execute("begin immediate")
    try:
        yield
        conn.execute("commit")
    except BaseException:
        conn.execute("rollback")
        raise


def preference(key: str, default=None):
    r = row("select value from preferences where key = ?", key)
    return json.loads(r["value"]) if r else default


def set_preference(key: str, value) -> None:
    execute("insert into preferences values (?, ?) on conflict (key) do update set value = excluded.value", key, json.dumps(value))
