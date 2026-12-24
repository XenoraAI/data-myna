import os
import pathlib
import sys
import tempfile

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
