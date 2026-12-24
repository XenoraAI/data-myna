"""MongoDB. Schema is inferred by sampling documents. Queries are aggregation pipelines,
checked against an allow-list of read-only stages."""
import json
import re
import time
from contextlib import contextmanager
from urllib.parse import quote_plus, unquote

from bson import Decimal128, ObjectId, json_util
from pymongo import MongoClient
from pymongo.errors import ConfigurationError, OperationFailure, PyMongoError, ServerSelectionTimeoutError

from urllib.parse import urlparse

from adapters.base import check_host, json_safe, reach_hint, resolve_and_reach, timed, tls_files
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

READ_STAGES = {"$match", "$project", "$group", "$sort", "$limit", "$skip", "$unwind", "$lookup", "$count",
               "$addFields", "$set", "$unset", "$facet", "$bucket", "$bucketAuto", "$sortByCount",
               "$replaceRoot", "$replaceWith", "$sample", "$graphLookup", "$densify", "$fill", "$setWindowFields"}
# $unionWith reads another collection, also from inside $lookup / $facet pipelines.
BANNED_ANYWHERE = {"$out", "$merge", "$unionWith", "$function", "$accumulator", "$where"}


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
    (setup, before collections are chosen)."""
    spec = query
    if isinstance(query, str):
        try:
            spec = json.loads(query)
        except json.JSONDecodeError as e:
            raise ConnectorError("BAD_JSON", f'Query must be JSON {{"collection": ..., "pipeline": [...]}}: {e.msg}')
    if not isinstance(spec, dict) or not spec.get("collection") or not isinstance(spec["collection"], str):
        raise ConnectorError("BAD_PIPELINE", 'Query must be JSON {"collection": ..., "pipeline": [...]}.')
    pipeline = spec.get("pipeline") or []
    check_pipeline(pipeline)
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
    bad = sorted(c for c in used if f"{db}.{c}" not in allowed and not ("." in c and c in allowed)) if allowed is not None else []
    if bad:
        raise ConnectorError("UNSAFE", f"Collection not allowed: {', '.join(bad)}. Use only the collections in the schema.")
    return json.dumps({"collection": spec["collection"], "pipeline": pipeline}, default=str)


class MongoAdapter(DatabaseAdapter):
    """Queries are {"collection", "pipeline"} JSON: aggregation pipelines, read-only stages only."""
    connector = "mongodb"
    dialect_name = "MongoDB"
    sqlglot_dialect = ""

    def databases(self) -> list[dict]:
        with self._client() as client:
            own = self.default_schema()
            names = {*(d["name"] for d in client.list_databases(nameOnly=True, authorizedDatabases=True)), own} - {""}
        return [{"name": n, "system": n in ("admin", "local", "config"), "own": n == own} for n in sorted(names)]

    def default_schema(self) -> str:
        if self.database:
            return self.database
        if self.cfg.mode == "uri" and self.cfg.uri:
            return self.cfg.chosen_database or self.cfg.database or urlparse(self.cfg.uri).path.lstrip("/")
        return self.cfg.database

    def nameless(self) -> bool:
        return not self.default_schema()

    def _uri(self) -> str:
        c = self.cfg
        if c.mode == "uri" and c.uri:
            # ponytail: mongodb+srv checks the SRV name only, not the hosts the record points at
            # split like the driver does: urlparse also ends the host list at "#" and would miss the hosts after it
            hosts = re.split(r"[/?]", c.uri.split("://", 1)[-1], maxsplit=1)[0].rsplit("@", 1)[-1].split(",")
            srv = c.uri.lower().startswith("mongodb+srv:")
            for h in hosts:
                host, _, port = h.rpartition(":") if not h.endswith("]") else (h, "", "")
                # an SRV name needs no address of its own, and a replica set may have a member that is gone
                check_host((host or h).strip("[]"), int(port) if port.isdigit() else 27017,
                           must_resolve=not srv and len(hosts) == 1)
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
        host = c.host if c.srv else f"{c.host}:{c.port or 27017}"
        params = [f"authSource={quote_plus(c.auth_source or 'admin')}"]
        if c.replica_set:
            params.append(f"replicaSet={quote_plus(c.replica_set)}")
        if c.ssl_mode != "disable":  # MongoDB: TLS is on or off, and always checks the server
            params.append("tls=true")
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
            opts = {}
            if cert:
                opts = {"tls": True, "authMechanism": "MONGODB-X509", "authSource": "$external", "tlsCertificateKeyFile": cert}
            if ca and (cert or self.cfg.mode == "uri" or self.cfg.ssl_mode != "disable"):
                opts["tlsCAFile"] = ca
            client = MongoClient(self._uri(), serverSelectionTimeoutMS=ms, connectTimeoutMS=ms,
                                 readPreference=self.cfg.read_preference or "primary", appname="datamyna", **opts)
            try:
                yield client
            except ServerSelectionTimeoutError as e:
                if "ALERT_INTERNAL_ERROR" in str(e) and ".mongodb.net" in str(e):
                    # Atlas ends the handshake like this, before it looks at any certificate, for an IP it does not know
                    raise ConnectionFailed("NETWORK_UNREACHABLE", "MongoDB Atlas refused the connection.",
                                           "Add this computer's IP address to the Atlas IP access list (Network Access), "
                                           "and check that the cluster is not paused.") from e
                if "SSL" in str(e):
                    raise ConnectionFailed("TLS_FAILED", "The TLS handshake with the MongoDB server failed.",
                                           "Upload the server's CA certificate (AWS DocumentDB: global-bundle.pem). "
                                           "For certificate sign-in, the server must also trust your certificate.") from e
                raise ConnectionFailed("NETWORK_UNREACHABLE", "Could not reach the MongoDB server.",
                                       self._reach_hint("refused" in str(e).lower())) from e
            except OperationFailure as e:
                if e.code not in _AUTH_CODES:
                    raise
                raise self._auth_error(e) from e
            finally:
                client.close()

    def _reach_hint(self, refused: bool) -> str:
        c = self.cfg
        m = re.match(r"mongodb://(?:[^/?]*@)?(localhost|127\.0\.0\.1|\[::1\])(?::(\d+))?(?:[/?]|$)", c.uri, re.I) if c.mode == "uri" else None
        host, port = (m[1], m[2]) if m else ("", "") if c.mode == "uri" else (c.host, c.port)
        if refused and host:
            return reach_hint(host, int(port or 27017), "MongoDB", True)
        return "Check that the firewall or the Atlas IP access list lets this computer in."

    def _auth_error(self, e: OperationFailure) -> ConnectionFailed:
        return ConnectionFailed("AUTH_FAILED", str((e.details or {}).get("errmsg", e)),
                                "Create a $external user whose name is the certificate's subject." if self.cfg.x509
                                else "Check the username, password and auth database.")

    def test(self) -> TestResult:
        steps = {s.id: s for s in [Step("dns", "Resolve host"), Step("net", "Reach the server"),
                                   Step("auth", "Sign in"), Step("perm", "Check read-only access"),
                                   Step("catalog", "List collections")]}
        result = TestResult(ok=False, steps=list(steps.values()))
        t_start = time.perf_counter()
        try:
            c = self.cfg
            self._uri()  # host check before any DNS/TCP probe
            if c.mode == "fields" and not c.srv:
                resolve_and_reach(c.host, int(c.port or 27017), c.timeout, steps, "MongoDB")
            else:
                steps["dns"].state = steps["net"].state = "passed"
                steps["dns"].detail = "Resolved through the driver (SRV)"
            with self._client() as client:
                with timed(steps["auth"]):
                    try:
                        info = client.server_info()
                        result.needsDatabase = self.nameless()
                        db = client.admin if result.needsDatabase else client[self._db_name(client)]
                        db.command("ping")
                    except OperationFailure as e:
                        err = self._auth_error(e)
                        steps["auth"].state, steps["auth"].detail = "failed", err.message
                        raise err
                    except ServerSelectionTimeoutError as e:
                        steps["auth"].state, steps["auth"].detail = "failed", str(e).split(",")[0]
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
                    names = db.list_collection_names()
                    steps["catalog"].state = "passed" if names else "warning"
                    steps["catalog"].detail = f"{len(names)} collections found"
            result.ok = True
            result.latencyMs = round((time.perf_counter() - t_start) * 1000)
        except ConnectorError as e:
            if e.code == "DNS_FAILED":  # found by check_host, before the DNS step
                steps["dns"].state, steps["dns"].detail = "failed", steps["dns"].detail or e.message
            result.error = {"code": e.code, "message": e.message, "hint": e.hint}
        except PyMongoError as e:
            result.error = {"code": "MONGO_ERROR", "message": str(e).split(",")[0], "hint": None}
        for s in result.steps:
            if s.state == "pending":
                s.state = "skipped"
        return result

    def introspect(self) -> list[Table]:
        with self._client() as client:
            db = client[self._db_name(client)]
            out, failed = [], None
            for name in sorted(db.list_collection_names()):
                if name.startswith("system."):
                    continue
                coll = db[name]
                fields: dict[str, tuple[str, str, int]] = {}
                n = 0
                try:
                    for doc in coll.aggregate([{"$sample": {"size": max(10, min(self.cfg.sample_size, 100000))}}], maxTimeMS=30000):
                        n += 1
                        for k, v in self._flatten(doc):
                            native, dt, seen = fields.get(k, (*_bson_type(v), 0))
                            fields[k] = (native, dt, seen + 1)
                except OperationFailure as e:  # no read right on this one, a broken view, too slow: keep the others
                    if e.code in _AUTH_CODES:
                        raise
                    logger.warning("collection %s skipped: %s", name, (e.details or {}).get("codeName") or e.code)
                    failed = e
                    continue
                try:
                    count = coll.estimated_document_count()
                except PyMongoError:
                    count = None
                t = Table(id=f"{db.name}.{name}", schema=db.name, name=name, kind="collection", rowCount=count)
                for k, (native, dt, seen) in fields.items():
                    t.columns.append(Column(name=k, nativeType=native, dataType=dt, nullable=seen < n,
                                            isPrimaryKey=k == "_id"))
                out.append(t)
            if failed and not out:
                raise failed
            return out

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
        if not coll:
            raise ConnectorError("BAD_PIPELINE", 'Add "collection".')
        check_pipeline(pipeline)
        pipeline = [*pipeline, {"$limit": max_rows + 1}]
        t0 = time.perf_counter()
        # Ending the session ends its query on the server, and everybody may end their own. Closing the client does not.
        with self._client() as client, client.start_session() as own, \
                cancel.stoppable(lambda: client.admin.command("killSessions", [own.session_id])):
            docs = list(client[self._db_name(client)][coll].aggregate(pipeline, session=own, maxTimeMS=timeout_ms or 30000))
        columns: list[str] = []
        for d in docs[:max_rows]:
            for k in d:
                if k not in columns:
                    columns.append(k)
        rows = [[_cell(d.get(c)) for c in columns] for d in docs[:max_rows]]
        return {"columns": columns, "rows": rows, "rowCount": len(rows), "truncated": len(docs) > max_rows,
                "elapsedMs": round((time.perf_counter() - t0) * 1000)}
