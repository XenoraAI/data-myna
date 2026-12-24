"""A saved source whose database is down: clear error, no AI retries, status Error, back to Connected later."""
import psycopg
import pymysql
import pytest

from test_agent_service import ToolLLM
from test_sql_query_service import FakeAdapter, FakeRepo, service

from adapters.factory import get_adapter
from domain.errors import ConnectionFailed
from domain.models import ConnectionConfig
from routers.errors import to_http
from service.agent_service import AgentService

SQL = '{"sql": "select sum(total) from orders", "explanation": "", "assumptions": []}'


class DownAdapter(FakeAdapter):
    def run_readonly(self, query, max_rows, timeout_ms=None):
        self.ran.append(query)
        raise ConnectionFailed("NETWORK_UNREACHABLE", "Could not reach the database at db on port 3306.", "Check it.")


class Repo(FakeRepo):
    def __init__(self, status="Connected"):
        self.status, self.patches = status, []

    def get(self, tenant_id, ds_id):
        return {**super().get(tenant_id, ds_id), "status": self.status}

    def update(self, tenant_id, ds_id, patch, synced=False):
        self.patches.append(patch)


def build(adapter, replies, status="Connected"):
    s = service(adapter, replies)
    s.repo = Repo(status)
    return s


@pytest.mark.parametrize("connector,error,code", [
    ("mysql", pymysql.err.OperationalError(2003, "Can't connect to MySQL server on '34.0.0.1' (timed out)"), "NETWORK_UNREACHABLE"),
    ("mysql", pymysql.err.OperationalError(2003, "Can't connect to MySQL server on 'h' ([SSL: CERTIFICATE_VERIFY_FAILED])"), "TLS_FAILED"),
    ("mysql", pymysql.err.OperationalError(1045, "Access denied for user 'x'@'y' (using password: YES)"), "AUTH_FAILED"),
    ("mysql", pymysql.err.OperationalError(1049, "Unknown database 'x'"), "DB_NOT_FOUND"),
    ("mysql", pymysql.err.OperationalError(1040, "Too many connections"), "DB_BUSY"),
    ("postgres", psycopg.errors.ConnectionTimeout("connection timeout expired"), "NETWORK_UNREACHABLE"),
])
def test_driver_errors_are_explained(connector, error, code):
    adapter = get_adapter(connector, ConnectionConfig(host="8.8.8.8", port="3306"))

    def connect(*a, **k):
        raise error
    adapter.connect = connect
    with pytest.raises(ConnectionFailed) as e:
        adapter.run_readonly("select 1", 1)
    detail = to_http(e.value).detail
    assert detail["code"] == code and detail["hint"]
    assert "(2003" not in detail["message"] and "10.0.0.5" not in detail["message"]


def test_quick_mode_stops_at_once_and_marks_the_source():
    adapter = DownAdapter()
    s = build(adapter, [SQL])
    with pytest.raises(ConnectionFailed):
        s.query("t-down", "ds1", "total?")
    assert len(adapter.ran) == 1  # not retried with rewritten SQL
    assert s.repo.patches == [{"status": "Error", "status_message": "Could not reach the database at db on port 3306."}]


def test_investigate_stops_and_marks_the_source():
    s = build(DownAdapter(), [])
    a = AgentService(s, ToolLLM([[("run_sql", {"sql": "select sum(total) from orders", "purpose": "x"})]]))
    with pytest.raises(ConnectionFailed):
        a.investigate("t-down", "ds1", "why?")
    assert [p["status"] for p in s.repo.patches] == ["Error"]


def test_a_working_answer_clears_the_error():
    s = build(FakeAdapter(), [SQL, "Total is 42."], status="Error")
    assert s.query("t-up", "ds1", "total?")["status"] == "ok"
    assert s.repo.patches == [{"status": "Connected", "status_message": None}]
