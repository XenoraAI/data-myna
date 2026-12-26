"""The option "Encrypted connection (TLS)": the same for Fields and a connection string, and never less than was asked for."""
import datetime
import os
import socket
import ssl
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from adapters.base import tls_hint
from adapters.mongo import MongoAdapter
from adapters.postgres import PostgresAdapter
from domain.errors import ConnectorError
from domain.models import ConnectionConfig
from service.datasource_service import DatasourceService

MONGO = os.getenv("MONGO_TEST_URL")
NOW = datetime.datetime.now(datetime.UTC)


def make(name: str, signer=None, ca=False):
    """(certificate, key), signed by itself or by signer."""
    key, subject = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert, by = signer or (None, key)
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(cert.subject if cert else subject).public_key(key.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(NOW - datetime.timedelta(1)).not_valid_after(NOW + datetime.timedelta(1))
         .add_extension(x509.BasicConstraints(ca, None), True))
    if not ca:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
    return b.sign(by, hashes.SHA256()), key


def pem(pair, key=False) -> str:
    out = pair[0].public_bytes(serialization.Encoding.PEM)
    if key:
        out += pair[1].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return out.decode()


CA = make("Test CA", ca=True)
CERTS = {"known": make("localhost", CA), "self-signed": make("localhost"), "other name": make("db.example.com", CA)}


@contextmanager
def listening(serve):
    """A server on 127.0.0.1 only, so not on ::1."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        def accept():
            while True:
                try:
                    sock, _ = server.accept()
                except OSError:
                    return
                threading.Thread(target=serve, args=(sock,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        yield server.getsockname()[1]


def copy(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


@contextmanager
def with_tls(cert: str, tmp_path):
    """The test server behind TLS."""
    path, u = tmp_path / "server.pem", urlparse(MONGO)
    path.write_text(pem(CERTS[cert], key=True))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(path)

    def serve(sock):
        try:
            sock = ctx.wrap_socket(sock, server_side=True)
        except OSError:
            return sock.close()
        up = socket.create_connection((u.hostname, u.port or 27017))
        threading.Thread(target=copy, args=(sock, up), daemon=True).start()
        copy(up, sock)
    with listening(serve) as port:
        yield port


def mongo(form: str, port: int, mode="prefer", end="", **more) -> MongoAdapter:
    u = urlparse(MONGO)
    if form == "fields":
        more |= {"host": "localhost", "port": str(port), "username": unquote(u.username or ""), "password": unquote(u.password or "")}
    else:
        more |= {"mode": "uri", "uri": f"mongodb://{u.username}:{u.password}@localhost:{port}/?authSource=admin{end}"}
    return MongoAdapter(ConnectionConfig(ssl_mode=mode, connect_timeout_sec=3, **more))


def step(result, name):
    return next(s for s in result.steps if s.id == name)


needs_mongo = pytest.mark.skipif(not MONGO, reason="set MONGO_TEST_URL")
both = pytest.mark.parametrize("form", ["fields", "uri"])


@needs_mongo
@both
def test_without_tls_the_default_connects_and_says_so(form):
    got = mongo(form, urlparse(MONGO).port or 27017).test()
    assert got.ok, got.error
    assert step(got, "tls").state == "warning" and "unencrypted" in step(got, "tls").detail
    assert step(got, "dns").detail == "127.0.0.1"  # not "SRV", and the address that answered


@needs_mongo
@both
@pytest.mark.parametrize("more", [{"mode": "require"}, {"mode": "verify-ca", "ca_cert": pem(CA)}, {"mode": "verify-full"}, {"ca_cert": pem(CA)}])
def test_without_tls_whoever_asks_for_it_gets_no_connection(form, more):
    got = mongo(form, urlparse(MONGO).port or 27017, **more).test()
    assert not got.ok and got.error["code"] == "TLS_FAILED" and "does not offer" in got.error["message"]
    assert '"Never"' in got.error["hint"] and (step(got, "net").state, step(got, "tls").state) == ("passed", "failed")


@needs_mongo
def test_a_string_that_asks_for_tls_is_not_overruled():
    for end, more in (("&tls=true", {"mode": "disable"}), ("&ssl=true", {}), ("&tls=false", {"mode": "verify-full"}), ("&ssl=false", {"mode": "verify-full"}),
                      ("&tlsAllowInvalidCertificates=true", {})):
        got = mongo("uri", urlparse(MONGO).port or 27017, end=end, **more).test()
        assert not got.ok and "does not offer" in got.error["message"], end


@needs_mongo
@both
def test_with_tls_and_a_known_certificate(form, tmp_path):
    with with_tls("known", tmp_path) as port:
        for mode in ("prefer", "require", "verify-ca", "verify-full"):
            got = mongo(form, port, mode, ca_cert=pem(CA)).test()
            assert got.ok and step(got, "tls").state == "passed", got.error
        got = mongo(form, port, "disable").test()
        assert not got.ok and "only accepts encrypted" in got.error["message"] and '"Always"' in got.error["hint"]


@needs_mongo
@both
def test_a_certificate_that_cannot_be_checked_never_means_unencrypted(form, tmp_path):
    with with_tls("self-signed", tmp_path) as port:
        for mode in ("prefer", "require", "verify-full"):
            got = mongo(form, port, mode).test()
            assert not got.ok and "could not be checked" in got.error["message"] and "CA certificate" in got.error["hint"]
        assert mongo(form, port, ca_cert=pem(CERTS["self-signed"])).test().ok  # as the hint says
    with with_tls("other name", tmp_path) as port:
        assert "another host name" in mongo(form, port, ca_cert=pem(CA)).test().error["message"]


def test_no_answer_is_not_a_server_without_tls():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    ask = lambda p: MongoAdapter(ConnectionConfig(host="localhost", port=str(p), ssl_mode="prefer", connect_timeout_sec=2))  # noqa: E731
    assert ask(port)._offers_tls() is None and ask(port)._use_tls()  # nothing listens
    with listening(lambda sock: None) as port:  # takes the connection and says nothing
        assert ask(port)._offers_tls() is None and ask(port)._use_tls()
    with listening(lambda sock: sock.close()) as port:
        assert ask(port)._offers_tls() is False and not ask(port)._use_tls()
    assert MongoAdapter(ConnectionConfig(host="c0.example", srv=True, ssl_mode="prefer"))._use_tls()


def test_localhost_is_tried_where_the_driver_tries_it():
    """The driver uses only IPv4 for this name, so a server on ::1 is not reached by it."""
    try:
        s = socket.create_server(("::1", 0), family=socket.AF_INET6)
    except OSError:
        pytest.skip("no IPv6 here")
    with s:
        for host in ("localhost", "LOCALHOST"):
            got = MongoAdapter(ConnectionConfig(host=host, port=str(s.getsockname()[1]), ssl_mode="disable", connect_timeout_sec=2)).test()
            assert step(got, "net").state == "failed" and "Nothing is listening on" in got.error["hint"], got.error
            assert step(got, "dns").detail == "127.0.0.1"


def test_an_ipv6_address_in_the_fields():
    a = MongoAdapter(ConnectionConfig(host="::1", port="27018", database="shop"))
    assert a._uri().startswith("mongodb://[::1]:27018/shop?") and a.place() == "[::1]:27018/shop"


def test_a_ca_certificate_is_checked_with_the_default_option():
    assert PostgresAdapter(ConnectionConfig(ssl_mode="prefer", ca_cert=pem(CA))).ssl_mode({}) == "verify-ca"


@pytest.mark.parametrize("said", ["server does not support SSL, but SSL was required", "SSL is required but the server doesn't support it"])
def test_the_hint_names_the_option_as_the_form_does(said):
    assert '"Never"' in tls_hint(said) and "certificate" not in tls_hint(said)


def test_an_empty_connection_string_does_not_fall_back_to_the_fields():
    service = DatasourceService(SimpleNamespace(get_connection=lambda *a: a), SimpleNamespace())
    with pytest.raises(ConnectorError) as e:
        service.typed("t", "mongodb", {"mode": "uri", "uri": " ", "host": "db.example.com", "password": "p"})
    assert e.value.code == "MISSING_URI"
