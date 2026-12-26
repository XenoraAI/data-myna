"""Shared adapter plumbing: network checks, value conversion, and SqlAdapter, the template every
SQL engine fills in. Every user query runs in a READ ONLY transaction with a server-side timeout,
so even a guard bypass cannot write or run forever."""
import datetime
import decimal
import ipaddress
import math
import re
import socket
import ssl
import tempfile
import time
import uuid
from abc import abstractmethod
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from common import cancel, config
from domain.errors import ConnectionFailed, ConnectorError
from domain.models import ConnectionConfig, Step, Table, TestResult
from domain.ports import DatabaseAdapter


def data_type(native: str) -> str:
    """Native DB type -> the UI's coarse ColumnDataType."""
    t = native.lower()
    if "bool" in t or t.startswith("tinyint(1)") or t == "bit(1)":
        return "boolean"
    if any(k in t for k in ("int", "serial")):
        return "integer"
    if any(k in t for k in ("numeric", "decimal", "double", "float", "real", "money")):
        return "decimal"
    if "timestamp" in t or "datetime" in t:
        return "timestamp"
    if t.startswith("date"):
        return "date"
    if "uuid" in t:
        return "uuid"
    if "json" in t:
        return "json"
    if t.endswith("[]") or t.startswith("array"):
        return "array"
    if t == "objectid":
        return "objectId"
    return "text"


# Drivers read more into a host than the resolver does: a list of hosts, a socket path, an escaped name.
_NOT_A_HOST = re.compile(r"[\s,/%@#\\]")


def dns_failed(host: str) -> ConnectionFailed:
    return ConnectionFailed("DNS_FAILED", f"Could not resolve host {host}.", "Check the host name for typos.")


def check_host(host: str, port: int = 0, must_resolve: bool = True) -> None:
    """Refuse hosts that resolve to non-public addresses (SSRF: metadata, loopback, our own network), and hosts
    that do not resolve: the driver might still connect somewhere.
    ponytail: checks at resolve time; the driver resolves again (DNS rebinding window). Pin the IP
    in the driver call if that matters."""
    if config.ALLOW_PRIVATE_DB_HOSTS:
        return
    if not host:  # drivers fall back to this machine
        raise ConnectorError("MISSING_HOST", "Enter the host.")
    if _NOT_A_HOST.search(host):
        raise dns_failed(host)
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(host, port or None, type=socket.SOCK_STREAM)}
    except (socket.gaierror, UnicodeError) as e:
        if must_resolve:
            raise dns_failed(host) from e
        return
    for a in addrs:
        if not ipaddress.ip_address(a.split("%")[0]).is_global:
            raise ConnectorError("HOST_NOT_ALLOWED", f"{host} resolves to a private or reserved address ({a}).",
                                 "Use the database's public host name.")


def reach_hint(host: str, port: int, product: str, refused: bool) -> str:
    if refused and host.strip("[]").lower() in ("localhost", "127.0.0.1", "::1"):
        return (f"Nothing is listening on {host} port {port}. Check that {product} is running. "
                "If it runs in Docker, check that Docker and the container are started.")
    return "Check the host and port, and that the firewall lets this computer in (some networks need a VPN)."


def resolve_and_reach(host: str, port: int, timeout: int, steps: dict[str, Step], product: str, address: str = "") -> None:
    """DNS + TCP steps, shared by every network connector. Raises ConnectorError on failure.
    address: what the driver connects to, if that is not simply the host."""
    address = address or host
    s = steps["dns"]
    t0 = time.perf_counter()
    try:
        addrs = socket.getaddrinfo(address, port, type=socket.SOCK_STREAM)
        s.state, s.detail = "passed", addrs[0][4][0]
    except socket.gaierror as e:
        s.state, s.detail = "failed", str(e)
        raise dns_failed(host)
    finally:
        s.durationMs = round((time.perf_counter() - t0) * 1000)

    s = steps["net"]
    t0 = time.perf_counter()
    try:
        with socket.create_connection((address, port), timeout=timeout) as sock:  # tries every address of the name
            steps["dns"].detail = sock.getpeername()[0]
        s.state = "passed"
    except OSError as e:
        s.state, s.detail = "failed", str(e)
        raise ConnectorError(
            "NETWORK_UNREACHABLE", f"Could not reach {host} on port {port}.",
            reach_hint(host, port, product, isinstance(e, ConnectionRefusedError)))
    finally:
        s.durationMs = round((time.perf_counter() - t0) * 1000)

def timed(step: Step):
    """Context manager that records a step's duration."""
    class _T:
        def __enter__(self):
            self.t0 = time.perf_counter()
            return step

        def __exit__(self, *exc):
            step.durationMs = round((time.perf_counter() - self.t0) * 1000)
            return False
    return _T()


@contextmanager
def tls_files(cfg: ConnectionConfig):
    """(client certificate path, CA path) for drivers that only take files; "" when not used.
    The folder is 0700 and the files 0600 (libpq refuses a readable key); both go away on exit."""
    pem = cfg.client_cert if cfg.x509 else ""
    if cfg.x509:
        if "BEGIN CERTIFICATE" not in pem or "PRIVATE KEY" not in pem:
            raise ConnectorError("BAD_CERTIFICATE", "Add a client certificate with its private key.",
                                 "The PEM must hold both the CERTIFICATE and the PRIVATE KEY block.")
        if "ENCRYPTED" in pem:  # OpenSSL would wait for a passphrase on the terminal
            raise ConnectorError("BAD_CERTIFICATE", "The private key is protected by a passphrase.",
                                 "Remove it with: openssl pkey -in key.pem -out key-plain.pem")
    with tempfile.TemporaryDirectory() as folder:
        paths = []
        for name, text in (("client.pem", pem), ("ca.pem", cfg.ca_cert)):
            path = Path(folder, name)
            if text.strip():
                path.touch(mode=0o600)
                path.write_text(text)
            paths.append(str(path) if text.strip() else "")
        cert, ca = paths
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            if cert:
                ctx.load_cert_chain(cert)
            if ca:
                ctx.load_verify_locations(ca)
        except ssl.SSLError as e:
            raise ConnectorError("BAD_CERTIFICATE", f"The certificate could not be used: {e.reason or e}",
                                 "Check that the private key belongs to the certificate and the CA is valid PEM.")
        yield cert, ca


# MySQL clients and MySQL cloud consoles name the modes differently from libpq.
_SSL_ALIASES = {"allow": "prefer", "disabled": "disable", "preferred": "prefer", "required": "require",
                "verify_ca": "verify-ca", "verify_identity": "verify-full"}
_SSL_MODES = ("disable", "prefer", "require", "verify-ca", "verify-full")
_TLS_ERRORS = ("ssl", "tls", "certificate", "encrypt", "insecure transport")
_BUSY_ERRORS = ("too many", "connection slots")
_NETWORK_ERRORS = ("can't connect to mysql server", "timed out", "timeout expired", "connection refused",
                   "connection reset", "lost connection", "closed the connection", "failed to resolve host",
                   "could not translate host name", "no route to host", "network is unreachable")


# The names are those of the connection form (src/sources/connection-form.tsx).
_TLS_OPTION = 'Under Security options, set "Encrypted connection (TLS)" to '
NO_TLS_HINT = (_TLS_OPTION + '"Never". Then nothing is encrypted on the way, so do this only for a server on this computer or in a '
               "network that you trust. If the connection string itself asks for encryption, change it there.")
ONLY_TLS_HINT = _TLS_OPTION + '"Always". If the connection string itself turns encryption off, change it there.'


def tls_step(step: Step, on: bool) -> None:
    step.state = "passed" if on else "warning"
    step.detail = None if on else "TLS is off. Credentials and results travel unencrypted."


def tls_hint(msg: str) -> str:
    m = msg.lower()
    if "does not support ssl" in m or "server doesn't support it" in m or "not supported by server" in m:
        return "This server does not offer encryption. " + NO_TLS_HINT
    if "no encryption" in m or "insecure transport" in m or "required by server" in m:
        return "This server only accepts encrypted connections. " + ONLY_TLS_HINT
    if "client certificate" in m:
        return "This server asks for a client certificate. Sign in with a certificate it trusts."
    if "hostname mismatch" in m or "does not match host" in m or "not valid for" in m:
        return ("The server certificate is for another host name. Use that host name, or choose "
                "\"Always, and check the certificate\" (Google Cloud SQL by IP address needs this).")
    if "verify failed" in m or "self-signed" in m or "self signed" in m:
        return ("Under Security options, paste the CA certificate of your database provider or of whoever set up the server "
                "(AWS: global-bundle.pem, Cloud SQL: server-ca.pem).")
    return "Check that the server accepts TLS. " + _TLS_OPTION + '"Use it if the server offers it" to go without where it does not.'


def json_safe(v):
    if isinstance(v, decimal.Decimal):
        v = float(v)
    if isinstance(v, float):
        return v if math.isfinite(v) else None  # JSON has no NaN or Infinity
    if isinstance(v, (datetime.date, datetime.datetime, datetime.time, datetime.timedelta)):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).decode("utf-8", "replace")
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [json_safe(x) for x in v]
    if isinstance(v, dict):
        return {str(k): json_safe(x) for k, x in v.items()}
    return v if v is None or isinstance(v, (str, int)) else str(v)  # ranges, network addresses, driver types


class SqlAdapter(DatabaseAdapter):
    """Template for SQL engines. Subclasses supply the driver-specific hooks below; the test flow,
    read-only execution, EXPLAIN and value sampling are shared."""

    default_port: int = 0
    connect_errors: tuple[type[Exception], ...] = ()
    version_sql = "select version() as v"
    quote_char: str = '"'
    databases_sql = ""  # name, system, own
    schemas_sql = ""    # name, system

    # ── hooks ──────────────────────────────────────────────────────────────
    @abstractmethod
    def connect(self, readonly: bool = True, timeout_ms: int | None = None):
        """Open a DB-API connection with dict rows; read-only and time-limited when asked."""

    @abstractmethod
    def tls_in_use(self, conn, cur) -> bool: ...

    @abstractmethod
    def pretty_version(self, raw: str) -> str: ...

    @abstractmethod
    def write_privileges(self, cur, user: str, db: str) -> str:
        """Plain-English description of write access ("" when read-only)."""

    @abstractmethod
    def count_tables(self, cur, db: str) -> int: ...

    @abstractmethod
    def introspect_catalog(self, cur) -> list[Table]: ...

    def begin_readonly(self, cur, timeout_ms: int) -> None:
        """Start the read-only transaction for a user query (Postgres does it in connect options)."""

    def stop_query(self, conn) -> None:
        """Called from another thread while the query runs. Closing the connection ends it on any server."""
        conn.close()

    def user_cursor(self, conn):
        """Cursor for a user query. Rows by position, so two columns with one name keep their own values."""
        return conn.cursor()

    def table_ref(self, schema: str, table: str) -> str:
        q = self.quote_char
        return f"{q}{schema}{q}.{q}{table}{q}"

    # ── shared ─────────────────────────────────────────────────────────────
    def target(self) -> tuple[str, int, str, str, str, dict]:
        """(host, port, db, user, password, query params) from fields or URI."""
        c = self.cfg
        if c.mode == "uri" and c.uri:
            u = urlparse(c.uri)
            out = (u.hostname or "", u.port or self.default_port, u.path.lstrip("/"),
                   unquote(u.username or ""), unquote(u.password or ""),
                   {k: v[0] for k, v in parse_qs(u.query).items()})
        else:
            out = (c.host, int(c.port or self.default_port), c.database, c.username, c.password, {})
        check_host(out[0], out[1])
        db = self.database or (c.mode == "uri" and c.chosen_database)
        return (*out[:2], db, *out[3:]) if db else out

    def place(self) -> str:
        host, port, db = self.target()[:3]
        return f"{host.lower()}:{port}/{db}/{self.default_schema()}"

    def nameless(self) -> bool:
        return not self.target()[2]

    sign_in_databases = ("",)  # where to sign in without a name; "": the server decides

    def sign_in(self):
        """open(), also when no database is named yet."""
        if not self.nameless():
            return self.open(readonly=True, timeout_ms=10000)
        for name in (self.target()[3] if n == "<user>" else n for n in self.sign_in_databases):
            self.database = name
            try:
                return self.open(readonly=True, timeout_ms=10000)
            except ConnectionFailed as e:
                m = e.message.lower()
                if not (e.code == "DB_NOT_FOUND" or "permission denied for database" in m or "no pg_hba.conf entry" in m):
                    raise
            finally:
                self.database = ""
        raise ConnectionFailed("DB_MISSING", "This login cannot sign in without a database name.", "Enter the database name.")

    def ssl_mode(self, params: dict) -> str:
        """The mode to use. A URI's own mode wins, except over a chosen verify-* (never check less than asked)."""
        c = self.cfg
        uri = (params.get("sslmode") or params.get("ssl-mode") or "").lower()
        uri = _SSL_ALIASES.get(uri, uri)
        mode = uri if uri in _SSL_MODES and not c.ssl_mode.startswith("verify") else c.ssl_mode
        if c.x509 and mode in ("disable", "prefer"):
            mode = "require"  # a certificate only exists inside TLS
        if c.ca_cert and mode in ("prefer", "require"):
            mode = "verify-ca"  # a CA is there to be checked
        if mode == "verify-ca" and not c.ca_cert:
            raise ConnectorError("CA_REQUIRED", "To check the certificate, the app needs the server's CA certificate.",
                                 'Paste it, or choose "Always, and check certificate and host name" to use the public certificate authorities.')
        return mode

    def run_user_query(self, cur, query: str, params=None) -> None:
        cur.execute(query, params) if params else cur.execute(query)

    # ── for the SQL Editor (adapters/changes.py, adapters/structure.py) ─────
    saves_structure_at_once = False  # MySQL: CREATE, ALTER and DROP end the transaction

    def quoted(self, name: str) -> str:
        q = self.quote_char
        return q + name.replace(q, q * 2) + q

    def begin_changes(self, cur, timeout_ms: int) -> None:
        """Start a transaction that may write (the connection was opened with readonly=False)."""

    def connection_lost(self, e: Exception) -> bool:
        """Did the connection break, or did the server answer with an error?"""
        return True

    def transaction_ended(self, conn, cur, failed: bool) -> bool:
        """After a statement: did it save the transaction by itself?"""
        return False

    def error_place(self, e: Exception) -> int | None:
        """Where in the query the server found the error, counted from 0."""
        return None

    def plan(self, query: str) -> dict:
        """How the server would run this read. It is not run."""
        return self.run_readonly("EXPLAIN " + query, config.SQL_MAX_ROWS)

    def stream_cursor(self, conn):
        """Like user_cursor, for a result too large for memory."""
        return self.user_cursor(conn)

    def stream(self, query: str, timeout_ms: int = config.EXPORT_TIMEOUT_MS):
        """Every row of a read: first the column names, then lists of rows as the driver returns them."""
        conn = self.open(readonly=True, timeout_ms=timeout_ms)
        try:
            self.begin_readonly(conn.cursor(), timeout_ms)
            cur = self.stream_cursor(conn)
            with cancel.stoppable(lambda: self.stop_query(conn)):
                cur.execute(query)
                yield [d[0] or f"column{i}" for i, d in enumerate(cur.description or [], 1)]
                while batch := cur.fetchmany(2000):
                    cancel.check()
                    yield [list(r.values() if isinstance(r, dict) else r) for r in batch]
        finally:
            conn.close()

    def open(self, readonly: bool = True, timeout_ms: int | None = None):
        """connect(), with the driver's error turned into a ConnectionFailed people can act on."""
        try:
            return self.connect(readonly, timeout_ms)
        except self.connect_errors as e:
            raise self.connection_error(e) from e

    def error_text(self, e: Exception) -> str:
        return str(e.args[-1] if e.args else "")  # PyMySQL: (code, message)

    def connection_error(self, e: Exception) -> ConnectionFailed:
        raw = self.error_text(e).strip()
        msg = raw.splitlines()[0] if raw else type(e).__name__
        m = msg.lower()
        if any(k in m for k in _TLS_ERRORS):
            return ConnectionFailed("TLS_FAILED", msg, tls_hint(msg))
        if any(k in m for k in _BUSY_ERRORS):
            return ConnectionFailed("DB_BUSY", "The database has no free connections.", "Try again in a minute.")
        if isinstance(e, OSError) or any(k in m for k in _NETWORK_ERRORS):
            host, port, *_ = self.target()
            return ConnectionFailed("NETWORK_UNREACHABLE", f"Could not reach the database at {host} on port {port}.",
                                    reach_hint(host, port, self.dialect_name.split(" 8")[0], "refused" in m))
        if ("does not exist" in m and "database" in m) or "unknown database" in m or "cannot open database" in m:
            return ConnectionFailed("DB_NOT_FOUND", msg, "Check the database name.")
        return ConnectionFailed("AUTH_FAILED", msg,
                                "Check that the username belongs to this certificate. Some servers also need the password."
                                if self.cfg.x509 else "Check the username and password.")

    def test(self) -> TestResult:
        steps = {s.id: s for s in [
            Step("dns", "Resolve host"),
            Step("net", "Reach the server"),
            Step("tls", "Secure connection (TLS)"),
            Step("auth", "Sign in"),
            Step("perm", "Check read-only access"),
            Step("catalog", "Read schema catalog"),
        ]}
        result = TestResult(ok=False, steps=list(steps.values()))
        t_start = time.perf_counter()
        try:
            host, port, db, user, _pw, _ = self.target()
            if not host:
                raise ConnectorError("MISSING_HOST", "Enter the host.")
            resolve_and_reach(host, port, self.cfg.timeout, steps, self.dialect_name.split(" 8")[0])

            with timed(steps["auth"]):
                try:
                    result.needsDatabase = self.nameless()
                    conn = self.sign_in()
                except ConnectionFailed as e:
                    failed = steps["tls" if e.code == "TLS_FAILED" else "auth"]
                    failed.state, failed.detail = "failed", e.message
                    raise
                steps["auth"].state = "passed"
            try:
                if True:  # no `with conn`: pymysql's closes the connection
                    cur = conn.cursor()
                    # TLS
                    tls_on = self.tls_in_use(conn, cur)
                    tls_step(steps["tls"], tls_on)
                    # version
                    cur.execute(self.version_sql)
                    result.serverVersion = self.pretty_version(str(list(cur.fetchone().values())[0]))
                    if result.needsDatabase:  # these two are about one database
                        steps["perm"].state = steps["catalog"].state = "skipped"
                        steps["catalog"].detail = "waits until a database is chosen"
                        result.ok = True
                        return result
                    # write access
                    with timed(steps["perm"]):
                        writes = self.write_privileges(cur, user, db)
                        if writes:
                            result.writeAccessDetected = True
                            steps["perm"].state = "warning"
                            steps["perm"].detail = (f'"{user}" can {writes}. DataMyna only runs read-only queries, '
                                                    "but a dedicated read-only user is safer.")
                        else:
                            steps["perm"].state = "passed"
                    with timed(steps["catalog"]):
                        n = self.count_tables(cur, db)
                        steps["catalog"].state = "passed" if n else "warning"
                        steps["catalog"].detail = f"{n} tables and views visible" if n else "No tables visible to this user"
                    conn.rollback()
            finally:
                conn.close()
            result.ok = True
            result.latencyMs = round((time.perf_counter() - t_start) * 1000)
        except ConnectorError as e:
            if e.code == "DNS_FAILED":  # found by check_host, before the DNS step
                steps["dns"].state, steps["dns"].detail = "failed", steps["dns"].detail or e.message
            result.error = {"code": e.code, "message": e.message, "hint": e.hint}
        for s in result.steps:
            if s.state == "pending":
                s.state = "skipped"
        return result

    def databases(self) -> list[dict]:
        return [{"name": r["name"], "system": bool(r["system"]), "own": bool(r["own"])} for r in self._listed(self.databases_sql)]

    def schemas(self) -> list[dict]:
        return [{"name": r["name"], "system": bool(r["system"])} for r in self._listed(self.schemas_sql)]

    def _listed(self, sql: str) -> list[dict]:
        if not sql:
            return []
        conn = self.sign_in()
        try:
            cur = conn.cursor()
            cur.execute(sql)
            return list(cur.fetchall())
        finally:
            conn.close()

    def introspect(self) -> list[Table]:
        conn = self.open(readonly=True, timeout_ms=30000)
        try:
            out = self.introspect_catalog(conn.cursor())
            conn.rollback()
            return out
        finally:
            conn.close()

    def run_readonly(self, query: str, max_rows: int, timeout_ms: int | None = None) -> dict:
        timeout_ms = timeout_ms or config.SQL_TIMEOUT_MS
        conn = self.open(readonly=True, timeout_ms=timeout_ms)
        t0 = time.perf_counter()
        try:
            cur = self.user_cursor(conn)
            self.begin_readonly(cur, timeout_ms)
            with cancel.stoppable(lambda: self.stop_query(conn)):
                self.run_user_query(cur, query)
                while cur.description is None and cur.nextset():  # a procedure can do something else before it shows its rows
                    pass
                columns = [d[0] or f"column{i}" for i, d in enumerate(cur.description or [], 1)]
                fetched = cur.fetchmany(max_rows + 1)
            conn.rollback()
            rows = [[json_safe(v) for v in (r.values() if isinstance(r, dict) else r)] for r in fetched[:max_rows]]
            return {"columns": columns, "rows": rows, "rowCount": len(rows), "truncated": len(fetched) > max_rows,
                    "elapsedMs": round((time.perf_counter() - t0) * 1000)}
        finally:
            conn.close()

    def explain(self, query: str) -> None:
        conn = self.open(readonly=True, timeout_ms=10000)
        try:
            cur = conn.cursor()
            self.begin_readonly(cur, 10000)  # MySQL may run part of a query to plan it
            with cancel.stoppable(lambda: self.stop_query(conn)):
                self.run_user_query(cur, "EXPLAIN " + query)
            conn.rollback()
        finally:
            conn.close()

    def frequent_values_sql(self, schema: str, table: str, column: str, limit: int) -> str:
        c = f"{self.quote_char}{column}{self.quote_char}"
        return (f"select {c} as v from {self.table_ref(schema, table)} where {c} is not null "
                f"group by 1 order by count(*) desc limit {limit}")

    def distinct_values(self, schema: str, table: str, column: str, limit: int = 12) -> list[str] | None:
        try:
            res = self.run_readonly(self.frequent_values_sql(schema, table, column, limit + 1), limit + 1, timeout_ms=3000)
        except Exception:
            return None
        vals = [str(r[0]) for r in res["rows"]]
        return vals if len(vals) <= limit else None
