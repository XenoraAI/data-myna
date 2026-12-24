"""Picks the adapter for a connector id. The only place that knows the concrete classes."""
from domain.errors import ConnectorError
from domain.models import ConnectionConfig
from domain.ports import DatabaseAdapter


def _registry() -> dict[str, type[DatabaseAdapter]]:
    # Imported lazily so a missing driver only breaks its own engine.
    from adapters.files import FilesAdapter
    from adapters.mariadb import MariaDBAdapter
    from adapters.mongo import MongoAdapter
    from adapters.mysql import MySQLAdapter
    from adapters.postgres import PostgresAdapter
    from adapters.sqlserver import SqlServerAdapter
    return {a.connector: a for a in (PostgresAdapter, MySQLAdapter, MariaDBAdapter, SqlServerAdapter, MongoAdapter, FilesAdapter)}


def get_adapter(connector: str, cfg: ConnectionConfig) -> DatabaseAdapter:
    cls = _registry().get(connector)
    if not cls:
        raise ConnectorError("UNSUPPORTED", f"Connector {connector} is not available yet.")
    if connector != "files" and cfg.file_path:
        cfg = cfg.model_copy(update={"file_path": ""})
    return cls(cfg)
