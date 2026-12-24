"""SQL Server adapter (python-tds): standalone servers, named instances, Azure SQL, AWS RDS, Google Cloud SQL.

SQL Server has no read-only transaction. What keeps a query read-only here: the guard re-writes it from its
parse tree (one SELECT, known tables), the transaction is always rolled back, and the connection test asks
for a user that can only read."""
import ipaddress
import re
import socket
from functools import cached_property
from urllib.parse import parse_qs, unquote, urlparse

import certifi
import OpenSSL.SSL
import pytds
from cryptography import x509
from cryptography.x509.oid import NameOID
from pytds import instance_browser_client, tls, utils

from adapters.base import SqlAdapter, check_host, data_type, json_safe, tls_files
from common import cancel, config
from domain.errors import ConnectionFailed, ConnectorError
from domain.models import Column, Table

# ── driver fixes (python-tds is pinned in requirements.txt; check these when it changes) ──────────────────


class _Unchecked(str):
    """A CA path that means: encrypt, but accept any certificate. The driver has no such option, and a
    standalone server signs its own certificate unless told otherwise."""


_create_context = tls.create_context


def _context(cafile: str):
    ctx = _create_context(cafile)
    if isinstance(cafile, _Unchecked):
        ctx.set_verify(OpenSSL.SSL.VERIFY_NONE, lambda *_: True)
    return ctx


def _host_matches(cert, name: bytes) -> bool:
    """The driver's own check uses functions that pyOpenSSL has removed."""
    cert, host = cert.to_cryptography(), name.decode().lower().rstrip(".")
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:  # older servers name the host only in the subject
        names = [str(a.value) for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    else:
        try:
            return ipaddress.ip_address(host) in san.get_values_for_type(x509.IPAddress)
        except ValueError:
            names = san.get_values_for_type(x509.DNSName)
    return any(n.lower() == host or (n.startswith("*.") and n[2:].lower() == host.partition(".")[2]) for n in names)


def _port_for_hop(server, port, instance, timeout=5) -> int:
    """Called before every connection, also when the server redirects us (Azure): the new host is checked too."""
    check_host(server, port or 1433)
    return port or 1433


def _connect_once(work, ex_handler, max_time_sec, first_attempt_time_sec, backoff_factor=2):
    """The driver retries until the timeout, even a wrong database name, and then hides the reason."""
    return work(max_time_sec)


tls.create_context = _context
tls.validate_host = _host_matches
instance_browser_client.resolve_instance_port = _port_for_hop
utils.exponential_backoff = _connect_once

# ── connection strings ────────────────────────────────────────────────────────────────────────────────────

_PAIR = re.compile(r"""\s*([^=;]+?)\s*=\s*("(?:[^"]|"")*"|'(?:[^']|'')*'|\{[^}]*\}|[^;]*)\s*(?:;|$)""")
_KEYS = {"server": "server", "datasource": "server", "address": "server", "addr": "server", "servername": "server",
         "database": "database", "initialcatalog": "database", "databasename": "database",
         "uid": "user", "userid": "user", "user": "user", "username": "user", "pwd": "password", "password": "password",
         "port": "port", "portnumber": "port", "instancename": "instance"}


def _unquote(v: str) -> str:
    if len(v) > 1 and v[0] in "\"'" and v[-1] == v[0]:
        return v[1:-1].replace(v[0] * 2, v[0])
    return v[1:-1] if v.startswith("{") and v.endswith("}") else v


def parse_connection_string(text: str) -> dict:
    """mssql:// URL, ADO.NET / ODBC (Server=tcp:x,1433;Database=...) or JDBC (jdbc:sqlserver://x:1433;database=...)."""
    text = text.strip()
    jdbc = re.match(r"(?i)jdbc:sqlserver://([^;]*);?", text)
    out: dict = {}
    if re.match(r"(?i)(mssql|sqlserver)(\+\w+)?://", text):
        u = urlparse(text)
        q = {k.lower(): v[0] for k, v in parse_qs(u.query).items()}
        try:
            port = str(u.port or "")
        except ValueError:
            raise ConnectorError("BAD_URI", "The port in the connection string is not a number.")
        out = {"server": unquote(u.hostname or ""), "port": port, "user": unquote(u.username or ""),
               "password": unquote(u.password or ""), "database": unquote(u.path.lstrip("/")) or q.get("database", "")}
        pairs = q
    else:
        if jdbc:
            host, _, port = jdbc[1].partition(":")
            out, text = {"server": host, "port": port}, text[jdbc.end():]
        pairs = {k.lower().replace(" ", "").replace("_", ""): _unquote(v) for k, v in _PAIR.findall(text)}
        out.update({_KEYS[k]: v for k, v in pairs.items() if k in _KEYS})
    if not out.get("server"):
        raise ConnectorError("BAD_URI", "The connection string has no server name.",
                             "Example: Server=tcp:db.example.com,1433;Database=sales;User ID=dm_reader;Password=...;Encrypt=True")
    if (pairs.get("authentication") or "sqlpassword").lower().replace(" ", "") not in ("sqlpassword", "notspecified") or \
            (pairs.get("integratedsecurity") or pairs.get("trustedconnection") or "no").lower() in ("true", "yes", "sspi"):
        raise ConnectorError("UNSUPPORTED", "Windows and Microsoft Entra sign-in are not supported yet.",
                             "Use a SQL Server login with a username and password.")
    encrypt = (pairs.get("encrypt") or "").lower()
    if encrypt in ("false", "no", "optional", "0", "disable"):
        out["sslmode"] = "disable"
    elif encrypt:
        checked = (pairs.get("trustservercertificate") or "").lower() in ("false", "no", "0") or encrypt == "strict"
        out["sslmode"] = "verify-full" if checked else "require"
    return out


class SqlServerAdapter(SqlAdapter):
    connector = "sqlserver"
    dialect_name = "SQL Server"
    sqlglot_dialect = "tsql"
    default_port = 1433
    connect_errors = (pytds.Error, OpenSSL.SSL.Error, OSError)
    version_sql = "select @@version as v"

    databases_sql = """select name, case when name in ('master', 'tempdb', 'model', 'msdb') then 1 else 0 end as [system],
        case when name = db_name() then 1 else 0 end as own from sys.databases where has_dbaccess(name) = 1 order by 1"""
    # Without sys and INFORMATION_SCHEMA: the guard only lets queries on listed tables through, and these are not.
    schemas_sql = """select name, 0 as [system] from sys.schemas where schema_id < 16384
        and name not in ('sys', 'INFORMATION_SCHEMA', 'guest') order by 1"""

    def default_schema(self) -> str:
        if self.database:
            return "dbo"
        return self.cfg.default_schema or "dbo"

    # ── where to connect ───────────────────────────────────────────────────

    @cached_property
    def _parts(self) -> dict:
        """server, port, instance, database, user, password, sslmode. No network calls."""
        c = self.cfg
        if c.mode == "uri" and c.uri:
            p = parse_connection_string(c.uri)
            p["database"] = c.chosen_database or p.get("database", "")
        else:
            p = {"server": c.host, "port": c.port, "database": c.database, "user": c.username, "password": c.password}
        # As written in SSMS and the Azure portal: tcp:host\INSTANCE,port
        host, _, port = re.sub(r"(?i)^tcp:", "", p["server"].strip()).partition(",")
        host, _, instance = host.partition("\\")
        given = port.strip() or p.get("port") or ""
        if given and not given.isdigit():
            raise ConnectorError("BAD_PORT", f"'{given}' is not a port number.")
        return {**p, "server": host.strip(), "port": given, "instance": (instance or p.get("instance", "")).strip(),
                "fixed_port": bool(port.strip())}

    @cached_property
    def _port(self) -> int:
        p = self._parts
        # The form fills in 1433, so with an instance name only another port counts as chosen.
        if not p["instance"] or p["fixed_port"] or p["port"] not in ("", "1433"):
            return int(p["port"] or self.default_port)
        try:
            found = instance_browser_client.tds7_get_instances(p["server"], timeout=min(self.cfg.timeout, 5)) or {}
            return int(found[p["instance"].upper()]["tcp"])
        except (OSError, KeyError, ValueError) as e:
            raise ConnectionFailed(
                "INSTANCE_NOT_FOUND", f"Could not find the instance {p['instance']} on {p['server']}.",
                "Start the SQL Server Browser service and allow UDP port 1434, or enter the port of the instance.") from e

    def target(self) -> tuple[str, int, str, str, str, dict]:
        p = self._parts
        check_host(p["server"], 1433)
        return (p["server"], self._port, self.database or p.get("database", ""), p.get("user", ""), p.get("password", ""),
                {"sslmode": p.get("sslmode", "")})

    def uri_display(self) -> str:
        p = self._parts
        return f"{p['server']}{chr(92) + p['instance'] if p['instance'] else ''}{':' + p['port'] if p['port'] else ''}/{p.get('database', '')}"

    # ── connection ─────────────────────────────────────────────────────────

    def connect(self, readonly: bool = True, timeout_ms: int | None = None):
        if self.cfg.x509:
            raise ConnectorError("UNSUPPORTED", "SQL Server does not sign in with a client certificate.",
                                 "Use a username and password.")
        host, port, db, user, pw, params = self.target()
        mode = self.ssl_mode(params)
        with tls_files(self.cfg) as (_cert, ca):
            verify = mode.startswith("verify")
            kwargs = dict(dsn=host, port=port, database=db, user=user, password=pw, appname="datamyna",
                          login_timeout=self.cfg.timeout, timeout=(timeout_ms or config.SQL_TIMEOUT_MS) / 1000,
                          row_strategy=_named_rows, autocommit=False, validate_host=mode == "verify-full")
            try:
                # "disable" still encrypts the sign-in, like Microsoft's own drivers: the password never travels in clear.
                return pytds.connect(**kwargs, cafile=(ca or certifi.where()) if verify else _Unchecked(certifi.where()),
                                     enc_login_only=mode == "disable")
            except pytds.Error as e:
                if mode in ("disable", "prefer") and "not supported by server" in str(e):
                    return pytds.connect(**kwargs)
                raise

    def error_text(self, e: Exception) -> str:
        if isinstance(e, pytds.DatabaseError):
            return e.text
        if isinstance(e, OpenSSL.SSL.Error):
            reasons = [str(r[-1]) for r in (e.args[0] if e.args and isinstance(e.args[0], list) else [])]
            return f"SSL: {', '.join(reasons) or 'the server closed the handshake'}"
        return str(e)

    def connection_error(self, e: Exception) -> ConnectionFailed:
        msg = self.error_text(e)
        if "is not allowed to access the server" in msg:  # Azure names the address to allow
            return ConnectionFailed("FIREWALL", msg.splitlines()[0], "Add this address to the server's firewall rules in the Azure portal.")
        if "is not currently available" in msg:  # Azure serverless, resuming from pause
            return ConnectionFailed("DB_BUSY", "The database is starting up.", "Try again in a minute.")
        return super().connection_error(e)

    def tls_in_use(self, conn, cur) -> bool:
        return isinstance(conn._tds_socket.sock, tls.EncryptedSocket)

    def pretty_version(self, raw: str) -> str:
        first = raw.splitlines()[0]
        return "Azure SQL" if "Azure" in first else first.replace("Microsoft ", "").split(" (")[0].split(" - ")[0]

    # ── queries ────────────────────────────────────────────────────────────

    def explain(self, query: str) -> None:
        """T-SQL has no EXPLAIN. This compiles the query, names every error, and does not run it."""
        conn = self.open(timeout_ms=10000)
        try:
            cur = conn.cursor()
            cur.execute("exec sys.sp_describe_first_result_set @tsql = %s", (query,))
            cur.fetchall()
            conn.rollback()
        finally:
            conn.close()

    def stop_query(self, conn) -> None:
        """Closing a socket does not wake the thread that waits on it; shutting it down does. The server then ends the query."""
        sock = conn._tds_socket.sock
        getattr(sock, "_transport", sock).shutdown(socket.SHUT_RDWR)

    def quoted(self, name: str) -> str:
        return f"[{name.replace(']', ']]')}]"

    def plan(self, query: str) -> dict:
        """SHOWPLAN makes the server answer with the plan of what follows and run nothing."""
        conn = self.open(timeout_ms=config.SQL_TIMEOUT_MS)
        try:
            cur = conn.cursor()
            with cancel.stoppable(lambda: self.stop_query(conn)):
                cur.execute("set showplan_all on")
                cur.execute(query)
                rows = cur.fetchall()
        finally:
            conn.close()
        columns = ["StmtText", "EstimateRows", "TotalSubtreeCost", "Warnings"]
        rows = [[json_safe(r.get(c)) for c in columns] for r in rows]
        return {"columns": columns, "rows": rows, "rowCount": len(rows), "truncated": False, "elapsedMs": 0}

    def begin_changes(self, cur, timeout_ms: int) -> None:
        cur.execute("set xact_abort on")

    def connection_lost(self, e: Exception) -> bool:
        return not (isinstance(e, pytds.DatabaseError) and e.msg_no)

    def transaction_ended(self, conn, cur, failed: bool) -> bool:
        if failed:  # the server undid it, or this connection's end will
            return False
        cur.execute("select @@trancount as n")  # a procedure can save by itself
        return list(cur.fetchone().values())[0] == 0

    def frequent_values_sql(self, schema: str, table: str, column: str, limit: int) -> str:
        c = f'"{column}"'
        return (f"select top {limit} {c} as v from {self.table_ref(schema, table)} where {c} is not null "
                f"group by {c} order by count(*) desc")

    def write_privileges(self, cur, user: str, db: str) -> str:
        cur.execute("select is_srvrolemember('sysadmin') as sa")
        if (cur.fetchone() or {}).get("sa"):
            return "change any data (sysadmin)"
        cur.execute("""select permission_name as p from sys.fn_my_permissions(null, 'DATABASE')
                       where permission_name in ('INSERT','UPDATE','DELETE','ALTER','CONTROL')
                       union
                       select dp.permission_name collate database_default from sys.database_permissions dp
                       where dp.state in ('G','W') and dp.permission_name in ('INSERT','UPDATE','DELETE','ALTER','CONTROL')
                         and (dp.grantee_principal_id = user_id() or is_member(user_name(dp.grantee_principal_id)) = 1)""")
        found = sorted({r["p"].lower() for r in cur.fetchall()})
        return f"{', '.join(found)} data" if found else ""

    def count_tables(self, cur, db: str) -> int:
        cur.execute("select count(*) as n from sys.objects where type in ('U','V') and is_ms_shipped = 0")
        return int((cur.fetchone() or {}).get("n") or 0)

    def introspect_catalog(self, cur) -> list[Table]:
        cur.execute("""
            select o.object_id as oid, schema_name(o.schema_id) as s, o.name as name, rtrim(o.type) as type,
                   cast(d.value as nvarchar(4000)) as comment,
                   (select sum(p.rows) from sys.partitions p where p.object_id = o.object_id and p.index_id in (0, 1)) as n,
                   (select sum(a.total_pages) * 8192 from sys.partitions p join sys.allocation_units a
                      on a.container_id = p.partition_id where p.object_id = o.object_id) as size
            from sys.objects o
            left join sys.extended_properties d on d.class = 1 and d.major_id = o.object_id and d.minor_id = 0
                 and d.name = 'MS_Description'
            where o.type in ('U','V') and o.is_ms_shipped = 0
            order by 2, 3""")
        tables = {}
        for r in cur.fetchall():
            view = r["type"] == "V"
            tables[r["oid"]] = Table(id=f"{r['s']}.{r['name']}", schema=r["s"], name=r["name"], kind="view" if view else "table",
                                     rowCount=None if view or r["n"] is None else int(r["n"]),
                                     sizeBytes=int(r["size"] or 0), comment=r["comment"] or "")
        cur.execute("""
            select ic.object_id as oid, ic.column_id as cid from sys.indexes i
            join sys.index_columns ic on ic.object_id = i.object_id and ic.index_id = i.index_id
            where i.is_primary_key = 1""")
        pk = {(r["oid"], r["cid"]) for r in cur.fetchall()}
        cur.execute("""
            select f.parent_object_id as oid, min(f.parent_column_id) as cid, min(f.referenced_object_id) as roid,
                   min(col_name(f.referenced_object_id, f.referenced_column_id)) as rcol
            from sys.foreign_key_columns f group by f.constraint_object_id, f.parent_object_id having count(*) = 1""")
        fk = {(r["oid"], r["cid"]): {"table": tables[r["roid"]].id, "column": r["rcol"]}
              for r in cur.fetchall() if r["roid"] in tables}
        cur.execute("""
            select c.object_id as oid, c.column_id as cid, c.name as name, c.max_length as len, c.precision as p, c.scale as s,
                   c.is_nullable as nullable, coalesce(b.name, t.name) as type, cast(d.value as nvarchar(4000)) as comment
            from sys.columns c
            join sys.objects o on o.object_id = c.object_id and o.type in ('U','V') and o.is_ms_shipped = 0
            join sys.types t on t.user_type_id = c.user_type_id
            left join sys.types b on b.user_type_id = c.system_type_id
            left join sys.extended_properties d on d.class = 1 and d.major_id = c.object_id and d.minor_id = c.column_id
                 and d.name = 'MS_Description'
            order by c.object_id, c.column_id""")
        for r in cur.fetchall():
            t, key = tables.get(r["oid"]), (r["oid"], r["cid"])
            if t:
                t.columns.append(Column(name=r["name"], nativeType=_type_text(r), dataType=_TYPES.get(r["type"]) or data_type(r["type"]),
                                        nullable=bool(r["nullable"]), isPrimaryKey=key in pk, foreignKey=fk.get(key),
                                        comment=r["comment"] or ""))
        return list(tables.values())


# "timestamp" is a row version number here, not a time.
_TYPES = {"bit": "boolean", "uniqueidentifier": "uuid", "timestamp": "text", "time": "text"}


def _type_text(r: dict) -> str:
    t = r["type"]
    if t in ("varchar", "char", "varbinary", "binary", "nvarchar", "nchar"):
        n = r["len"] // 2 if t.startswith("n") else r["len"]
        return f"{t}({'max' if r['len'] < 0 else n})"
    return f"{t}({r['p']},{r['s']})" if t in ("decimal", "numeric") else t


def _named_rows(names):
    keys: list[str] = []
    for i, n in enumerate(names, 1):
        n = n or f"column{i}"  # T-SQL leaves "select count(*)" unnamed
        keys.append(f"{n}#{i}" if n in keys else n)  # one key per column, also when two share a name
    return lambda row: dict(zip(keys, row))
