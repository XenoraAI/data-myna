import os
import pathlib
import sqlite3
import sys
import tempfile
from contextlib import closing

import pytest
from cryptography.fernet import Fernet

os.environ.update(DM_DATA_DIR=tempfile.mkdtemp(prefix="datamyna-test-"), DM_TOKEN="test-token", DM_SECRET_KEY=Fernet.generate_key().decode())
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1] / "src"), str(pathlib.Path(__file__).resolve().parent)]


class One:
    """The answer of /run for one statement, like a request of its own: its rows, or status 400 and why."""

    def __init__(self, response):
        body = response.json()
        self.body, self.status_code = body, response.status_code
        if response.status_code == 200:
            [self.body] = body["results"]
            if self.body["error"]:
                self.body, self.status_code = {"detail": self.body["error"]}, 400

    def json(self):
        return self.body


@pytest.fixture(scope="module", autouse=True)
def no_ai_left_behind():
    """All test files share one app database. A provider and default model that one of them saves would answer, or refuse, for the next."""
    yield
    from common import config
    if config.APP_DB.exists():
        with closing(sqlite3.connect(config.APP_DB, timeout=10)) as c, c:
            if c.execute("select 1 from sqlite_master where name = 'providers'").fetchone():
                c.execute("delete from providers")
                c.execute("delete from preferences where key in ('defaultModel', 'customPlace')")
