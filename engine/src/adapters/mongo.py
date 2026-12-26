"""MongoDB. Schema is inferred by sampling documents. Queries are aggregation pipelines,
checked against an allow-list of read-only stages."""
import json
import re
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.parse import quote_plus, unquote

from bson import Decimal128, ObjectId, json_util
from pymongo import MongoClient
from pymongo.errors import ConfigurationError, ExecutionTimeout, OperationFailure, PyMongoError, ServerSelectionTimeoutError

from urllib.parse import urlparse

from adapters.base import (NO_TLS_HINT, ONLY_TLS_HINT, check_host, json_safe, reach_hint, resolve_and_reach, timed, tls_files,
                           tls_step)
from common import cancel
from common.logger import get_logger
from domain.errors import ConnectionFailed, ConnectorError
from domain.models import Column, Step, Table, TestResult
from domain.ports import DatabaseAdapter

logger = get_logger(__name__)
# The other sign-in methods (AWS, OIDC, Kerberos) use the identity of the machine we run on, not the user's.
_MECHANISMS = {"DEFAULT", "SCRAM-SHA-1", "SCRAM-SHA-256", "PLAIN", "MONGODB-X509"}
# Certificates are pasted or uploaded in the form, not read from a path in the connection string.
_FILE_OPTIONS = {"tlscertificatekeyfile", "tlscertificatekeyfilepassword", "tlscafile", "tlscrlfile"}
_AUTH_CODES = (18, 8000)  # AuthenticationFailed, Atlas "bad auth"

_ENCODE = ("In a connection string, write these characters of a user name or password as codes: "
           "@ is %40, : is %3A, / is %2F, ? is %3F, # is %23, % is %25. Or use Fields, where you type the password as it is.")

READ_STAGES = {"$match", "$project", "$group", "$sort", "$limit", "$skip", "$unwind", "$lookup", "$count",
               "$addFields", "$set", "$unset", "$facet", "$bucket", "$bucketAuto", "$sortByCount",
               "$replaceRoot", "$replaceWith", "$sample", "$graphLookup", "$densify", "$fill", "$setWindowFields"}
SYSTEM = ("admin", "local", "config")
READ_ALL = 60  # up to this many collections, the fields of all are read at once; with more, only those that are needed
# $unionWith reads another collection, also from inside $lookup / $facet pipelines.
BANNED_ANYWHERE = {"$out", "$merge", "$unionWith", "$function", "$accumulator", "$where"}


def _address(host: str) -> str:
    """What the driver connects to: for this name only IPv4."""
    return "127.0.0.1" if host.lower() == "localhost" else host


def _in_uri(host: str) -> str:
    return f"[{host}]" if ":" in host else host  # an IPv6 address


def _check_sign_in_part(uri: str) -> None:
    """user:password@ of a connection string. The driver's own errors for it are for programmers. Never quotes any of it."""
    rest = uri.partition("://")[2]
    head = re.split("[/?]", rest, maxsplit=1)[0]
    user = head.rpartition("@")[0]
    if re.search(r"<[^<>]*password>", user, re.I):
        raise ConnectorError("BAD_URI", "The connection string still has a placeholder for the password.",
                             "Put your own password in its place, without the < and >.")
    # a / or ? in the password: what is left of it stands where a port should be
    cut = "@" not in head and "@" in rest and any(not re.fullmatch(r"([^:]*|\[.*\])(:\d*)?", h) for h in head.split(","))
    if cut or "@" in user or user.count(":") > 1 or re.search(r"%(?![0-9a-f]{2})", user, re.I):
        raise ConnectorError("BAD_URI", "The user name or password in the connection string has a special character.", _ENCODE)


def _bson_type(v) -> tuple[str, str]:
    if isinstance(v, bool):
        return "bool", "boolean"
    if isinstance(v, int):
        return "int", "integer"
    if isinstance(v, Decimal128):
        return "decimal", "decimal"
    if isinstance(v, float):
        return "double", "decimal"
    if isinstance(v, ObjectId):
        return "ObjectId", "objectId"
    if isinstance(v, list):
        return "array", "array"
    if isinstance(v, dict):
        return "object", "json"
    if hasattr(v, "isoformat"):
        return "date", "timestamp"
    return "string", "text"


def _cell(v):
    if isinstance(v, Decimal128):
        v = v.to_decimal()
    return json_safe(str(v) if isinstance(v, (dict, list)) else v)


def check_pipeline(pipeline) -> None:
    if not isinstance(pipeline, list):
        raise ConnectorError("BAD_PIPELINE", "Pipeline must be a JSON array of stages.")

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in BANNED_ANYWHERE:
                    raise ConnectorError("UNSAFE", f"{k} is not allowed.")
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for stage in pipeline:
        if not isinstance(stage, dict) or len(stage) != 1:
            raise ConnectorError("BAD_PIPELINE", "Each stage must be an object with one operator.")
        op = next(iter(stage))
        if op not in READ_STAGES:
            raise ConnectorError("UNSAFE", f"Stage {op} is not allowed.")
    walk(pipeline)


def guard(query, allowed: set[str] | None, db: str) -> str:
    """AI- or hand-written query -> canonical JSON. Read-only stages only, and only the allowed collections
    (ids are "db.collection"), including any $lookup / $graphLookup "from". allowed=None: any collection
    (setup, before collections are chosen). db: the database of the source, or "" when it uses all of them: then the
    query names its own. A name may hold dots, so the database is never read out of the collection's."""
    spec = query
    if isinstance(query, str):
        try:
            spec = json.loads(query)
        except json.JSONDecodeError as e:
            raise ConnectorError("BAD_JSON", f'Query must be JSON {{"collection": ..., "pipeline": [...]}}: {e.msg}')
    if not isinstance(spec, dict) or not spec.get("collection") or not isinstance(spec["collection"], str):
        raise ConnectorError("BAD_PIPELINE", 'Query must be JSON {"collection": ..., "pipeline": [...]}.')
    pipeline, named = spec.get("pipeline") or [], spec.get("database")
    if named is not None and (not isinstance(named, str) or not named or "." in named):  # MongoDB allows no dot there
        raise ConnectorError("BAD_PIPELINE", '"database" must be a name.')
    if not named and not db:
        raise ConnectorError("BAD_PIPELINE", 'This data source has several databases. Add "database": {"database": ..., "collection": ..., "pipeline": [...]}.')
    check_pipeline(pipeline)
    at = named or db
    used = {spec["collection"]}

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("$lookup", "$graphLookup") and isinstance(v, dict) and v.get("from"):
                    used.add(str(v["from"]))  # {db, coll} never matches an allowed id
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(pipeline)
    # The catalog's bare "fs.files" stays as it is in allowed (the dot reads as a schema), so match that too.
    bad = sorted(c for c in used if f"{at}.{c}" not in allowed and not (at == db and "." in c and c in allowed)) if allowed is not None else []
    # A source of one database keeps to it. Checked on its own: the bare "fs.files" of this database reads like a
    # collection "files" in a database "fs".
    if allowed is not None and db and at != db:
        raise ConnectorError("UNSAFE", f"This data source uses only the database {db}.")
    if bad:
        where = f" in the database {at}" if named else ""
        raise ConnectorError("UNSAFE", f"Collection not allowed: {', '.join(bad)}{where}. Use only the collections in the schema.")
    return json.dumps({**({"database": named} if named else {}), "collection": spec["collection"], "pipeline": pipeline}, default=str)


class MongoAdapter(DatabaseAdapter):
    """Queries are {"collection", "pipeline"} JSON: aggregation pipelines, read-only stages only."""
    connector = "mongodb"
    dialect_name = "MongoDB"
    sqlglot_dialect = ""

    def databases(self) -> list[dict]:
        with self._client() as client:
            own = self.default_schema()
            names = {*self._names(client), own} - {""}
        if not names:
            raise ConnectorError("CANNOT_LIST", "This login may not list the databases.", "Enter the database name.")
        return [{"name": n, "system": n in SYSTEM, "own": n == own} for n in sorted(names)]

    @staticmethod
    def _names(client) -> set[str]:
        """The databases that this login may read, as the server lists them, or else as its own rights name them."""
        try:
            if names := {d["name"] for d in client.list_databases(nameOnly=True, authorizedDatabases=True)}:
                return names
        except OperationFailure as e:
            if e.code in _AUTH_CODES:
                raise
        try:
            rights = client.admin.command("connectionStatus", showPrivileges=True)["authInfo"].get("authenticatedUserPrivileges", [])
        except OperationFailure:
            return set()
        return {p["resource"]["db"] for p in rights if p.get("resource", {}).get("db") and "find" in p.get("actions", [])}

    def default_schema(self) -> str:
        if self.database:
            return self.database
        if self.cfg.mode == "uri" and self.cfg.uri:
            named = self.cfg.chosen_database or self.cfg.database or urlparse(self.cfg.uri).path.lstrip("/")
            return "" if self._admin_signs_in() else named
        return self.cfg.database

    def _admin_signs_in(self) -> bool:
        c = self.cfg
        return c.admin_signs_in and not c.chosen_database and not c.database and urlparse(c.uri).path == "/admin"

    def _own_names(self, client) -> list[str]:
        """Every database to read when none is named, without MongoDB's own. With "/admin" in the string, collections
        that somebody made there count too."""
        names = self._names(client) - {*SYSTEM}
        if self._admin_signs_in():
            try:
                if any(not n.startswith("system.") for n in client.admin.list_collection_names(authorizedCollections=True)):
                    names.add("admin")
            except OperationFailure as e:
                self._skipped("admin", e)
        return sorted(names)

    def place(self) -> str:
        c = self.cfg
        if c.mode == "uri" and c.uri:
            hosts = re.split(r"[/?]", c.uri.split("://", 1)[-1], maxsplit=1)[0].rsplit("@", 1)[-1]
        else:
            hosts = c.host if c.srv else f"{_in_uri(c.host)}:{c.port or 27017}"
        return f"{hosts.lower()}/{self.default_schema()}"

    @property
    def _srv(self) -> bool:
        c = self.cfg
        return c.uri.lower().startswith("mongodb+srv:") if c.mode == "uri" and c.uri else c.srv

    def _hosts(self) -> list[tuple[str, int]]:
        c = self.cfg
        if c.mode != "uri" or not c.uri:
            return [(c.host, int(c.port or 27017))]
        # split like the driver does: urlparse also ends the host list at "#" and would miss the hosts after it
        out = []
        for h in re.split(r"[/?]", c.uri.split("://", 1)[-1], maxsplit=1)[0].rsplit("@", 1)[-1].split(","):
            host, _, port = h.rpartition(":") if not h.endswith("]") else (h, "", "")
            out.append(((host or h).strip("[]"), int(port) if port.isdigit() else 27017))
        return out

    def _use_tls(self) -> bool:
        """MongoDB has TLS on or off, and with TLS the driver always checks the certificate. Call _uri() first: it checks the hosts."""
        c = self.cfg
        if c.x509 or c.ssl_mode.startswith("verify"):  # never less than asked
            return True
        if c.mode == "uri" and c.uri:
            said = {n.lower(): v.lower() for n, _, v in (o.partition("=") for o in re.split("[&;]", c.uri.partition("?")[2]))}
            own = said.get("tls", said.get("ssl"))
            if own is not None:
                return own != "false"
            if any(n.startswith("tls") for n in said):  # a certificate, or how to check one
                return True
        if self._srv:
            return True
        if c.ssl_mode == "disable":
            return False
        return c.ssl_mode == "require" or bool(c.ca_cert) or self._offers_tls() is not False

    def _offers_tls(self) -> bool | None:
        """Does the server answer in TLS, whatever its certificate? None: it could not be asked, so nobody may take that for a no.
        Nothing secret is sent."""
        if self._srv:
            return None
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        for host, port in self._hosts():
            if "%2f" in host.lower():  # a socket file on this computer
                return False
            try:
                sock = socket.create_connection((_address(host), port), timeout=min(self.cfg.timeout, 5))
            except (OSError, UnicodeError):
                continue
            with sock:
                try:
                    ctx.wrap_socket(sock, server_hostname=host).close()
                    return True
                except (ssl.SSLEOFError, ssl.SSLZeroReturnError, ConnectionError):  # a server without TLS hangs up
                    return False
                except ssl.SSLError as e:
                    return e.reason not in ("WRONG_VERSION_NUMBER", "RECORD_LAYER_FAILURE")  # it answered, but not in TLS
                except OSError:
                    return None
        return None

    def _uri(self) -> str:
        c = self.cfg
        if c.mode == "uri" and c.uri:
            if not c.x509:
                _check_sign_in_part(c.uri)
            # ponytail: mongodb+srv checks the SRV name only, not the hosts the record points at
            hosts = self._hosts()
            for host, port in hosts:
                # an SRV name needs no address of its own, and a replica set may have a member that is gone
                check_host(host, port, must_resolve=not self._srv and len(hosts) == 1)
            uri = re.sub(r"//[^@/]*@", "//", c.uri) if c.x509 else c.uri  # the certificate replaces user:password
            base, _, query = uri.partition("?")
            keep = []
            for opt in re.split("[&;]", query):
                name, _, value = opt.partition("=")
                name = name.lower()
                if name == "authmechanismproperties" or (name == "authmechanism" and unquote(value).upper() not in _MECHANISMS):
                    raise ConnectorError("UNSUPPORTED", "This sign-in method is not supported.",
                                         "Use a username and password, or a client certificate.")
                if opt and name not in _FILE_OPTIONS:
                    keep.append(opt)
            return f"{base}?{'&'.join(keep)}" if keep else base
        # A separator here would add options (tlsAllowInvalidCertificates=true) or hosts that were never checked.
        if any(ch in c.host for ch in "/?#@,") or any(ch in c.database for ch in "/?#"):
            raise ConnectorError("BAD_HOST", "Host and database must be plain names. Use a connection string for several hosts.")
        check_host(c.host, int(c.port or 27017), must_resolve=not c.srv)
        scheme = "mongodb+srv" if c.srv else "mongodb"
        auth = f"{quote_plus(c.username)}:{quote_plus(c.password)}@" if c.username and not c.x509 else ""
        host = c.host if c.srv else f"{_in_uri(c.host)}:{c.port or 27017}"
        params = [f"authSource={quote_plus(c.auth_source or 'admin')}"]
        if c.replica_set:
            params.append(f"replicaSet={quote_plus(c.replica_set)}")
        return f"{scheme}://{auth}{host}/{quote_plus(c.database)}?{'&'.join(params)}"

    def _db_name(self, client) -> str:
        if self.database:
            return self.database
        if self.cfg.mode == "uri" and self.cfg.chosen_database:
            return self.cfg.chosen_database
        if self.cfg.database:
            return self.cfg.database
        try:
            return client.get_default_database().name
        except ConfigurationError:
            raise ConnectorError("DB_MISSING", "Enter the database name.")

    @contextmanager
    def _client(self):
        """An open client. The certificate files live as long as it does: the driver reads them again after
        an SRV lookup."""
        ms = self.cfg.timeout * 1000
        with tls_files(self.cfg) as (cert, ca):
            uri = re.sub("([?&;])ssl=", r"\1tls=", self._uri(), flags=re.I)  # one name, which "tls" below can replace
            self._encrypted = self._use_tls()
            opts = {"tls": self._encrypted}
            if cert:
                opts |= {"authMechanism": "MONGODB-X509", "authSource": "$external", "tlsCertificateKeyFile": cert}
            if ca and self._encrypted:
                opts["tlsCAFile"] = ca
            try:
                client = MongoClient(uri, serverSelectionTimeoutMS=ms, connectTimeoutMS=ms,
                                     readPreference=self.cfg.read_preference or "primary", appname="datamyna", **opts)
            except (ConfigurationError, ValueError) as e:
                raise self._bad_address(e) from e
            try:
                yield client
            except ServerSelectionTimeoutError as e:
                if "ALERT_INTERNAL_ERROR" in str(e) and ".mongodb.net" in str(e):
                    # Atlas ends the handshake like this, before it looks at any certificate, for an IP it does not know
                    raise ConnectionFailed("NETWORK_UNREACHABLE", "MongoDB Atlas refused the connection.",
                                           "Add this computer's IP address to the Atlas IP access list (Network Access), "
                                           "and check that the cluster is not paused.") from e
                if failed := self._tls_error(str(e)):
                    raise failed from e
                raise ConnectionFailed("NETWORK_UNREACHABLE", "Could not reach the MongoDB server.",
                                       self._reach_hint("refused" in str(e).lower())) from e
            except ConfigurationError as e:
                raise self._bad_address(e) from e
            except OperationFailure as e:
                if e.code not in _AUTH_CODES:
                    raise
                raise self._auth_error(e) from e
            finally:
                client.close()

    def _tls_error(self, said: str) -> ConnectionFailed | None:
        if not self._encrypted:
            if re.search("connection (closed|reset)", said, re.I) and self._offers_tls():
                return ConnectionFailed("TLS_FAILED", "This server only accepts encrypted connections.", ONLY_TLS_HINT)
            return None
        if "Hostname mismatch" in said or "IP address mismatch" in said:
            return ConnectionFailed("TLS_FAILED", "The certificate of the MongoDB server is for another host name.",
                                    "As host, enter the name that the certificate is for.")
        if "CERTIFICATE_VERIFY_FAILED" in said:
            return ConnectionFailed("TLS_FAILED", "The certificate of the MongoDB server could not be checked, so the app did not connect.",
                                    "Under Security options, paste the server's CA certificate (AWS DocumentDB: global-bundle.pem). "
                                    "If the server signed its own certificate, paste that one.")
        if self._offers_tls() is False:
            return ConnectionFailed("TLS_FAILED", "This MongoDB server does not offer an encrypted connection.",
                                    "Signing in with a certificate needs one. Turn on TLS at the server, or sign in with a password."
                                    if self.cfg.x509 else NO_TLS_HINT)
        if "SSL" in said:
            return ConnectionFailed("TLS_FAILED", "The TLS handshake with the MongoDB server failed.",
                                    "If the server asks for a client certificate, add one that it trusts under Security options. "
                                    "Also check that the server's TLS version is 1.2 or newer.")
        return None

    def _reach_hint(self, refused: bool) -> str:
        c = self.cfg
        m = re.match(r"mongodb://(?:[^/?]*@)?(localhost|127\.0\.0\.1|\[::1\])(?::(\d+))?(?:[/?]|$)", c.uri, re.I) if c.mode == "uri" else None
        host, port = (m[1], m[2]) if m else ("", "") if c.mode == "uri" else (c.host, c.port)
        if refused and host:
            return reach_hint(host, int(port or 27017), "MongoDB", True)
        return ("With MongoDB Atlas, add this computer's IP address to the IP access list (Network Access), and check that the cluster "
                "is not paused. Otherwise check the host, and that the firewall lets this computer in.")

    @staticmethod
    def _bad_address(e: Exception) -> ConnectorError:
        if "DNS" in str(e) or "SRV" in str(e):
            return ConnectionFailed("DNS_FAILED", "The address of the MongoDB server was not found.",
                                    "Check the host name. mongodb+srv:// is only for names such as cluster0.abcde.mongodb.net, without a port.")
        return ConnectorError("BAD_URI", "The connection string could not be read.",
                              "It looks like mongodb+srv://user:password@cluster0.abcde.mongodb.net/database. After mongodb+srv:// there is no port.")

    def _auth_error(self, e: OperationFailure) -> ConnectionFailed:
        said = str((e.details or {}).get("errmsg", e))
        if self.cfg.x509:
            return ConnectionFailed("AUTH_FAILED", said, "Create a $external user whose name is the certificate's subject.")
        if "auth" not in said.lower():  # Atlas has one code for many things
            return ConnectionFailed("AUTH_FAILED", said, "Check what this user may do.")
        uri = self.cfg.uri if self.cfg.mode == "uri" else ""
        hint = ("Check both. With MongoDB Atlas, this is a user from Database Access, not your Atlas account. " if ".mongodb.net" in (uri or self.cfg.host)
                else "Check both. ")
        if not uri:
            hint += "Check the sign-in database too: it is the one where the user was created, usually admin."
        else:
            hint += _ENCODE
            if "authsource=" not in uri.lower():
                hint += " If the user was created in another database, add authSource, such as ?authSource=admin."
        return ConnectionFailed("AUTH_FAILED", "MongoDB did not accept the user name or password.", hint)

    def test(self) -> TestResult:
        steps = {s.id: s for s in [Step("dns", "Resolve host"), Step("net", "Reach the server"),
                                   Step("tls", "Secure connection (TLS)"), Step("auth", "Sign in"), Step("perm", "Check read-only access"),
                                   Step("catalog", "List collections")]}
        result = TestResult(ok=False, steps=list(steps.values()))
        t_start = time.perf_counter()
        try:
            c = self.cfg
            self._uri()  # host check before any DNS/TCP probe
            hosts = self._hosts()
            by_name = c.mode != "uri" or not c.uri or (c.uri.lower().startswith("mongodb://") and "%2f" not in hosts[0][0].lower())
            if len(hosts) == 1 and by_name and not self._srv:
                resolve_and_reach(*hosts[0], c.timeout, steps, "MongoDB", _address(hosts[0][0]))
            else:
                steps["dns"].state = steps["net"].state = "passed"
                steps["dns"].detail = "Resolved through the driver (SRV)" if self._srv else f"{len(hosts)} servers" if len(hosts) > 1 else None
            with self._client() as client:
                with timed(steps["auth"]):
                    try:
                        info = client.server_info()
                        tls_step(steps["tls"], self._encrypted)
                        whole = not self.default_schema()  # no name: every database that this login may read
                        db = client.admin if whole else client[self._db_name(client)]
                        db.command("ping")
                        own = self._own_names(client) if whole else []
                        result.needsDatabase = whole and not own
                    except OperationFailure as e:
                        err = self._auth_error(e)
                        steps["auth"].state, steps["auth"].detail = "failed", err.message
                        raise err
                    except ServerSelectionTimeoutError:
                        steps["net"].state = "failed"  # it never came to signing in
                        raise  # _client() explains it
                    steps["auth"].state = "passed"
                result.serverVersion = f"MongoDB {info.get('version', '')}"
                if result.needsDatabase:  # the rest is about one database
                    steps["catalog"].state, steps["catalog"].detail = "skipped", "waits until a database is chosen"
                    result.ok = True
                    return result
                with timed(steps["perm"]):
                    try:
                        st = db.command("connectionStatus", showPrivileges=True)
                        roles = [r["role"] for r in st.get("authInfo", {}).get("authenticatedUserRoles", [])]
                        writes = [r for r in roles if r in ("readWrite", "dbOwner", "root", "readWriteAnyDatabase", "dbAdmin")]
                    except PyMongoError:
                        writes = []
                    if writes:
                        result.writeAccessDetected = True
                        steps["perm"].state = "warning"
                        steps["perm"].detail = f"User has {', '.join(writes)}. A user with only the read role is safer."
                    else:
                        steps["perm"].state = "passed"
                with timed(steps["catalog"]):
                    names = own if whole else db.list_collection_names(authorizedCollections=True)
                    steps["catalog"].state = "passed" if names else "warning"
                    steps["catalog"].detail = f"{len(names)} {'database' if whole else 'collection'}{'' if len(names) == 1 else 's'} found"
            result.ok = True
            result.latencyMs = round((time.perf_counter() - t_start) * 1000)
        except ConnectorError as e:
            if e.code == "DNS_FAILED":  # found by check_host, before the DNS step
                steps["dns"].state, steps["dns"].detail, steps["net"].state = "failed", e.message, "skipped"
            elif e.code == "BAD_URI":
                steps["dns"].state = steps["net"].state = "skipped"
                steps["dns"].detail = None
            elif e.code == "TLS_FAILED":  # it was reached
                steps["net"].state, steps["tls"].state = "passed", "failed"
            result.error = {"code": e.code, "message": e.message, "hint": e.hint}
        except PyMongoError as e:
            result.error = {"code": "MONGO_ERROR", "message": str(e).split(",")[0], "hint": None}
        for s in result.steps:
            if s.state == "pending":
                s.state = "skipped"
        return result

    def introspect(self) -> list[Table]:
        """With many collections only their names: see read_fields()."""
        with self._client() as client:
            whole = not self.default_schema()
            names = self._own_names(client) if whole else [self._db_name(client)]
            if not names:
                raise ConnectorError("DB_MISSING", "This login may not list the databases.", "Enter the database name.")
            failed: list[Exception] = []

            def named(db: str) -> list[Table]:
                try:
                    found = client[db].list_collection_names(authorizedCollections=True)
                except OperationFailure as e:  # one database without access: keep the others
                    self._skipped(db, e)
                    failed.append(e)
                    return []
                return [Table(id=f"{db}.{n}", schema=db, name=n, kind="collection", rowCount=None, read=False)
                        for n in sorted(found) if not n.startswith("system.")]

            with ThreadPoolExecutor(8) as pool:
                live = [t for some in pool.map(named, names) for t in some]
            if 0 < len(live) <= READ_ALL:
                failed += self._read(client, live, live)
            if failed and not live:
                raise failed[0]
            return live

    def read_fields(self, live: list[Table], ids: set[str]) -> None:
        if todo := [t for t in live if t.id in ids and not t.read]:
            with self._client() as client:
                self._read(client, live, todo)

    def _read(self, client, live: list[Table], todo: list[Table]) -> list[Exception]:
        """Fields and sizes of `todo`. What cannot be read leaves `live`."""
        def one(t: Table) -> Exception | None:
            try:
                self._sample(client[t.schema][t.name], t)
            except OperationFailure as e:  # no read right on this one, a broken view, too slow: keep the others
                self._skipped(t.id, e)
                return e

        with ThreadPoolExecutor(8) as pool:
            failed = {t.id: e for t, e in zip(todo, pool.map(one, todo)) if e}
        if failed:
            live[:] = [t for t in live if t.id not in failed]
        return list(failed.values())

    @staticmethod
    def _skipped(name: str, e: OperationFailure) -> None:
        if e.code in _AUTH_CODES:
            raise e
        logger.warning("%s skipped: %s", name, (e.details or {}).get("codeName") or e.code)

    def _sample(self, coll, t: Table) -> None:
        fields: dict[str, tuple[str, str, int]] = {}
        n = 0
        for doc in coll.aggregate([{"$sample": {"size": max(10, min(self.cfg.sample_size, 100000))}}], maxTimeMS=30000):
            n += 1
            for k, v in self._flatten(doc):
                native, dt, seen = fields.get(k, (*_bson_type(v), 0))
                fields[k] = (native, dt, seen + 1)
        try:
            t.rowCount = coll.estimated_document_count()
        except PyMongoError:
            t.rowCount = None
        t.columns = [Column(name=k, nativeType=native, dataType=dt, nullable=seen < n, isPrimaryKey=k == "_id")
                     for k, (native, dt, seen) in fields.items()]
        t.read = True

    @staticmethod
    def _flatten(doc: dict, prefix: str = "", depth: int = 0):
        for k, v in doc.items():
            key = f"{prefix}{k}"
            if isinstance(v, dict) and v and depth < 1:
                yield from MongoAdapter._flatten(v, key + ".", depth + 1)
            else:
                yield key, v

    def run_readonly(self, query: str, max_rows: int, timeout_ms: int | None = None) -> dict:
        """query: JSON {"collection": "...", "pipeline": [...]}."""
        try:
            spec = json_util.loads(query)  # Extended JSON: {"$date": "..."} becomes a datetime
        except (ValueError, TypeError) as e:
            raise ConnectorError("BAD_JSON", f"Query must be JSON: {e}")
        coll, pipeline = spec.get("collection"), spec.get("pipeline", [])
        if not (spec.get("database") or self.default_schema()):
            raise ConnectorError("BAD_PIPELINE", 'Add "database".')
        if not coll:
            raise ConnectorError("BAD_PIPELINE", 'Add "collection".')
        check_pipeline(pipeline)
        pipeline = [*pipeline, {"$limit": max_rows + 1}]
        t0 = time.perf_counter()
        # Ending the session ends its query on the server, and everybody may end their own. Closing the client does not.
        with self._client() as client, client.start_session() as own, \
                cancel.stoppable(lambda: client.admin.command("killSessions", [own.session_id])):
            limit_ms = timeout_ms or 30000
            try:
                docs = list(client[spec.get("database") or self._db_name(client)][coll].aggregate(pipeline, session=own, maxTimeMS=limit_ms))
            except ExecutionTimeout:
                raise ConnectorError("TOO_SLOW", f"MongoDB stopped the query after {limit_ms / 1000:g} seconds: {coll} is too large to read in full. "
                                     "Filter on an index, for example on a shorter period.", "Ask about a shorter period, or add an index on the date.")
        columns: list[str] = []
        for d in docs[:max_rows]:
            for k in d:
                if k not in columns:
                    columns.append(k)
        rows = [[_cell(d.get(c)) for c in columns] for d in docs[:max_rows]]
        return {"columns": columns, "rows": rows, "rowCount": len(rows), "truncated": len(docs) > max_rows,
                "elapsedMs": round((time.perf_counter() - t0) * 1000)}
