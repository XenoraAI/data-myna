"""Certificate (X.509) login and SSL modes: driver options, secret handling, temp files."""
import datetime
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from adapters.mongo import MongoAdapter
from adapters.postgres import PostgresAdapter
from domain.errors import ConnectorError
from domain.models import ConnectionConfig


def _pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dm_reader")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())).decode()


PEM = _pem()


@pytest.mark.parametrize("conn", [
    {"host": "db.invalid", "database": "shop", "username": "u", "password": "p"},
    {"mode": "uri", "uri": "mongodb://u:p@db.invalid/shop?authSource=admin&tls=false"
                           "&tlsCertificateKeyFile=/home/me/c.pem&tlsCAFile=/home/me/ca.pem"},
])
def test_certificate_replaces_password(conn):
    a = MongoAdapter(ConnectionConfig.model_validate({**conn, "authMechanism": "X509", "clientCert": PEM, "caCert": PEM}))
    with a._client() as client:
        opts = client.options.pool_options
        cred = opts._credentials
        assert (cred.mechanism, cred.source, cred.username) == ("MONGODB-X509", "$external", None)
        assert opts._ssl_context is not None
        path = Path(client._resolve_srv_info["keyword_opts"]["tlscertificatekeyfile"])
        assert path.exists() and path.stat().st_mode & 0o077 == 0
    assert not path.exists()


@pytest.mark.parametrize("pem", ["", PEM.split("-----BEGIN PRIVATE")[0], PEM.replace("BEGIN PRIVATE", "BEGIN ENCRYPTED PRIVATE"),
                                 _pem().split("-----BEGIN PRIVATE")[0] + "-----BEGIN PRIVATE" + PEM.split("-----BEGIN PRIVATE")[1]])
def test_unusable_certificate_is_refused(pem):
    a = MongoAdapter(ConnectionConfig(host="db.invalid", database="shop", auth_mechanism="X509", client_cert=pem))
    with pytest.raises(ConnectorError) as e, a._client():
        pass
    assert e.value.code == "BAD_CERTIFICATE"


def test_private_key_is_a_secret():
    cfg = ConnectionConfig(auth_mechanism="X509", client_cert=PEM, ca_cert="CA")
    assert "PRIVATE KEY" not in str(cfg.public()) and cfg.public()["caCert"] == "CA"
    assert ConnectionConfig.model_validate(cfg.public()).with_secrets(cfg.secrets()).client_cert == PEM


def test_password_login_with_private_ca():
    a = MongoAdapter(ConnectionConfig(mode="uri", uri="mongodb://u:p@db.invalid/shop?tls=true&tlsCAFile=/etc/passwd", ca_cert=PEM))
    with a._client() as client:
        assert client.options.pool_options._credentials.username == "u"


@pytest.mark.parametrize("uri_mode,chosen,extra,want", [
    ("sslmode=disable", "require", {}, "disable"),                      # the URI's own mode wins
    ("sslmode=require", "verify-full", {}, "verify-full"),              # but never lowers a chosen check
    ("ssl-mode=VERIFY_IDENTITY", "require", {}, "verify-full"),         # MySQL spelling
    ("sslmode=nonsense", "require", {}, "require"),
    ("sslmode=disable", "require", {"auth_mechanism": "X509"}, "require"),
    ("", "require", {"ca_cert": PEM}, "verify-ca"),
])
def test_ssl_mode(uri_mode, chosen, extra, want):
    cfg = ConnectionConfig(mode="uri", uri=f"postgresql://u:p@db.invalid/shop?{uri_mode}", ssl_mode=chosen, **extra)
    a = PostgresAdapter(cfg)
    assert a.ssl_mode(a.target()[5]) == want


def test_verify_ca_needs_a_ca():
    with pytest.raises(ConnectorError) as e:
        PostgresAdapter(ConnectionConfig(ssl_mode="verify-ca")).ssl_mode({})
    assert e.value.code == "CA_REQUIRED"
