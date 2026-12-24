"""Encrypts saved credentials (Fernet = AES-128-CBC + HMAC) with the key the app keeps in the OS keychain."""
import json

from cryptography.fernet import Fernet, InvalidToken

from common import config
from domain.errors import ConnectorError

HINT = "Choose Try again at the top of the window, and allow it."


def _f() -> Fernet | None:
    """None: the system's keychain gave no access."""
    return Fernet(config.DATASOURCE_SECRET_KEY) if config.DATASOURCE_SECRET_KEY else None


def need() -> None:
    """Before anything secret is taken in: it is never saved unencrypted."""
    if not _f():
        raise ConnectorError("SECRETS_LOCKED", "This can't be saved now. Keys and passwords are only saved encrypted, and your system's keychain refused access.", HINT)


def seal(secrets: dict) -> str | None:
    clean = {k: v for k, v in secrets.items() if v}
    if not clean:
        return None
    need()
    return _f().encrypt(json.dumps(clean).encode()).decode()


def open_(token: str | None) -> dict:
    if not token:
        return {}
    f = _f()
    if not f:
        raise ConnectorError("SECRETS_LOCKED", "The saved password or API key can't be opened, because your system's keychain refused access.", HINT)
    try:
        return json.loads(f.decrypt(token.encode()))
    except InvalidToken:
        raise ConnectorError("SECRET_LOST", "The saved password or API key can no longer be unlocked on this computer.",
                             "Enter it again.")


def is_locked(token: str | None) -> bool:
    try:
        open_(token)
        return False
    except ConnectorError:
        return True
