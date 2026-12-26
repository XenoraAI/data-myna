"""Domain models shared by every layer. No I/O here.

ConnectionConfig mirrors the UI's DatabaseConnectionConfig (camelCase on the wire)."""
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from common import config


class ConnectionConfig(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    mode: Literal["fields", "uri"] = "fields"
    uri: str = ""
    host: str = ""
    port: str = ""
    database: str = ""
    # With a connection string: the database the person chose from the list. It replaces the one in the string,
    # which is a secret and is never rewritten.
    chosen_database: str = ""
    username: str = ""
    password: str = ""
    default_schema: str = ""
    # verify-ca / verify-full also check the server certificate. A pasted URI may carry its own mode.
    ssl_mode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = "require"
    auth_mechanism: str = "DEFAULT"  # DEFAULT: username and password; X509: client certificate (SQL: password optional)
    client_cert: str = ""            # PEM text: client certificate + private key (secret)
    ca_cert: str = ""                # PEM text: CA that signed the server certificate (AWS RDS, Cloud SQL, private CAs)
    connect_timeout_sec: int = 10
    # MongoDB
    srv: bool = False
    auth_source: str = "admin"
    # A connection string that ends in "/admin" says where to sign in, not which data to use. False only for a source that
    # was saved before this was so: it changes when its connection is saved or its collections are refreshed.
    admin_signs_in: bool = False
    replica_set: str = ""
    read_preference: str = "secondaryPreferred"
    sample_size: int = 1000
    # Internal: the DuckDB file of a file source. Set by files/store.py, never by a request (adapters/factory.py)
    file_path: str = ""

    def public(self) -> dict:
        """Fields safe to store in plain text / return to the UI."""
        d = self.model_dump(by_alias=True, exclude={*self.secrets(), "file_path"})
        d["hasPassword"] = bool(self.password or self.uri)
        return d

    def secrets(self) -> dict:
        return {"password": self.password, "uri": self.uri, "client_cert": self.client_cert}

    def with_secrets(self, s: dict) -> "ConnectionConfig":
        return self.model_copy(update={k: v or s.get(k, "") for k, v in self.secrets().items()})

    @property
    def x509(self) -> bool:
        return self.auth_mechanism == "X509"

    @property
    def timeout(self) -> int:
        return max(2, min(self.connect_timeout_sec or config.CONNECT_TIMEOUT_S, 60))

@dataclass
class Step:
    id: str
    label: str
    state: str = "pending"   # pending | passed | warning | failed | skipped
    detail: str | None = None
    durationMs: int | None = None

@dataclass
class TestResult:
    ok: bool
    steps: list[Step]
    serverVersion: str | None = None
    latencyMs: int | None = None
    writeAccessDetected: bool = False
    needsDatabase: bool = False  # signed in without a database name: the person chooses one next
    error: dict | None = None

@dataclass
class Column:
    name: str
    nativeType: str
    dataType: str
    nullable: bool = True
    isPrimaryKey: bool = False
    foreignKey: dict | None = None
    comment: str = ""

@dataclass
class Table:
    id: str           # schema.name
    schema: str
    name: str
    kind: str         # table | view | collection
    rowCount: int | None
    sizeBytes: int | None = None
    comment: str = ""
    columns: list[Column] = field(default_factory=list)
    read: bool = True  # False: only the name is known so far, see DatabaseAdapter.read_fields()


# Where a person can change data in the SQL Editor.
WRITABLE = {"postgres", "mysql", "mariadb", "sqlserver", "files"}


def read_only(connector: str, settings: dict | None) -> list[str]:
    """The databases that a person made Read-only for the SQL Editor, each on its own. "" is the source's own database.
    An earlier version saved the opposite, `allowChanges`, only once somebody used its switch: without that key, off was
    just the default and counts for nothing now. With it, off in the source's own database was a choice, and stays."""
    settings = settings or {}
    if connector not in WRITABLE:
        return [""]
    if "readOnly" in settings:
        saved = settings["readOnly"]
        return [d for d in saved if isinstance(d, str)] if isinstance(saved, list) else [""]
    old = settings.get("allowChanges", True)
    return [] if old is True or (isinstance(old, list) and "" in old) else [""]


DEFAULT_CURRENCY = "INR"  # sources saved before settings.currency existed; same default as the UI


def currency_of(settings: dict | None) -> str:
    """ISO code the source's money columns are in."""
    return str((settings or {}).get("currency") or DEFAULT_CURRENCY).upper()


@dataclass
class DataSource:
    """A saved data source with its connection resolved (secrets decrypted). Built by SqlQueryService.get_database."""
    id: str
    tenant_id: str
    name: str
    connector: str
    status: str
    connection: ConnectionConfig
    semantic_yaml: str
    tables: list[str]
    settings: dict[str, Any]
    row: dict[str, Any]          # raw repository row, for fields the API echoes back
    place: tuple[str, str] = ("", "")  # SQL Editor: (database, schema) where they are not the source's own

    @property
    def currency(self) -> str:
        return currency_of(self.settings)

    @property
    def instructions(self) -> str:
        """The owner's instructions plus the currency, so SQL and answers name money correctly."""
        return f"Money amounts are in {self.currency}.\n{self.settings.get('instructions') or ''}".strip()


@dataclass
class SemanticContext:
    """What the LLM and the guard need about one data source: the parsed catalog checked against the live schema."""
    catalog: dict
    live: list[Table]
    default_schema: str
    allowed: set[str]            # schema.table ids the SQL may touch (catalog case)
    schema_text: str             # catalog rendered for the prompt
    glossary_text: str
    personal: Any = None         # security/personal.py: which columns the AI may not see
    several: bool = False        # the source has selected tables in more than one schema
