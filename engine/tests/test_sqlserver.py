"""SQL Server without a server: connection strings, instance names, secrets, TLS options, host name check."""
import datetime

import pytds
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from OpenSSL import crypto

from adapters import sqlserver
from adapters.sqlserver import SqlServerAdapter
from domain.errors import ConnectorError
from domain.models import ConnectionConfig

AZURE = ('Server=tcp:acme.database.windows.net,1433;Initial Catalog=sales;User ID=xi;Password="p;=""x";'
         "Encrypt=True;TrustServerCertificate=False;Connection Timeout=30;")


def uri(text, **kw):
    return SqlServerAdapter(ConnectionConfig(mode="uri", uri=text, **kw))


@pytest.mark.parametrize("text,want", [
    (AZURE, ("acme.database.windows.net", 1433, "sales", "xi", 'p;="x', {"sslmode": "verify-full"})),
    ("mssql://xi:p%40ss@db.example.com:1444/sales?encrypt=true&trustServerCertificate=true",
     ("db.example.com", 1444, "sales", "xi", "p@ss", {"sslmode": "require"})),
    ("jdbc:sqlserver://db.example.com:1433;databaseName=sales;user=xi;password={a;b};encrypt=false",
     ("db.example.com", 1433, "sales", "xi", "a;b", {"sslmode": "disable"})),
    ("Data Source=db.example.com\\SQLEXPRESS,1500;Database=sales;UID=xi;PWD=hunter2", ("db.example.com", 1500, "sales", "xi", "hunter2", {"sslmode": ""})),
])
def test_connection_strings(text, want):
    a = uri(text)
    assert a.target() == want
    assert want[4] not in a.uri_display() and a.uri_display().endswith("/sales")


@pytest.mark.parametrize("text", ["Database=x", "Server=x;Integrated Security=SSPI", "Server=x;Authentication=Active Directory Default", "nonsense"])
def test_unusable_connection_strings(text):
    with pytest.raises(ConnectorError):
        uri(text).target()


def test_named_instance_port(monkeypatch):
    monkeypatch.setattr(sqlserver.instance_browser_client, "tds7_get_instances", lambda *a, **k: {"SQLEXPRESS": {"tcp": "50123"}})
    port = lambda host, p="1433": SqlServerAdapter(ConnectionConfig(host=host, port=p)).target()[:2]  # noqa: E731
    assert port("db.example.com\\sqlexpress") == ("db.example.com", 50123)
    assert port("db.example.com\\sqlexpress", "1500") == ("db.example.com", 1500)
    assert port("tcp:db.example.com,1600") == ("db.example.com", 1600)
    with pytest.raises(ConnectorError) as e:
        port("db.example.com\\other")
    assert e.value.code == "INSTANCE_NOT_FOUND"


def test_private_hosts_stay_blocked(monkeypatch):
    monkeypatch.setattr("common.config.ALLOW_PRIVATE_DB_HOSTS", False)
    for host in ("127.0.0.1", "127.0.0.1\\X", "tcp:127.0.0.1,1433"):
        with pytest.raises(ConnectorError) as e:
            SqlServerAdapter(ConnectionConfig(host=host, port="1433")).target()
        assert e.value.code == "HOST_NOT_ALLOWED"
    with pytest.raises(ConnectorError):  # a redirect sent by the server
        pytds.instance_browser_client.resolve_instance_port(server="10.0.0.5", port=11000, instance="")


@pytest.mark.parametrize("msg,code", [
    ("Login failed for user 'xi'.", "AUTH_FAILED"),
    ('Cannot open database "x" requested by the login. The login failed.', "DB_NOT_FOUND"),
    ("Cannot open server 'acme' requested by the login. Client with IP address '1.2.3.4' is not allowed to access the server.", "FIREWALL"),
    ("Database 'x' on server 'y' is not currently available.  Please retry the connection later.", "DB_BUSY"),
])
def test_login_errors(msg, code):
    assert SqlServerAdapter(ConnectionConfig(host="db.example.com")).connection_error(pytds.OperationalError(msg)).code == code


def _cert(cn, *san):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.datetime.now(datetime.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
         .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1)))
    if san:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(s) for s in san]), False)
    return crypto.X509.from_cryptography(b.sign(key, hashes.SHA256()))


def test_host_name_check():
    ok = pytds.tls.validate_host
    azure = _cert("x", "*.database.windows.net")
    assert ok(cert=azure, name=b"acme.database.windows.net")
    assert not ok(cert=azure, name=b"a.b.database.windows.net") and not ok(cert=azure, name=b"evil.net") and not ok(cert=azure, name=b"x")
    assert ok(cert=_cert("db.local"), name=b"DB.local") and not ok(cert=_cert("db.local"), name=b"10.0.0.1")
