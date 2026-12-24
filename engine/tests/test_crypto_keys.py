"""Saved secrets without the key, and after a new one."""
import pytest
from cryptography.fernet import Fernet

from common import config
from domain.errors import ConnectorError
from domain.models import ConnectionConfig
from security import crypto
from service.datasource_service import with_saved_secrets


def test_without_a_key_nothing_is_saved_or_opened(monkeypatch):
    sealed = crypto.seal({"password": "made-up"})
    monkeypatch.setattr(config, "DATASOURCE_SECRET_KEY", "")
    for call in (lambda: crypto.seal({"password": "x"}), lambda: crypto.open_(sealed), crypto.need):
        with pytest.raises(ConnectorError) as e:
            call()
        assert e.value.code == "SECRETS_LOCKED"
    assert crypto.is_locked(sealed) and not crypto.is_locked(None)
    assert crypto.seal({"password": ""}) is None and crypto.open_(None) == {}  # files, or a server without a key


def test_a_password_entered_again_takes_the_place_of_a_locked_one(monkeypatch):
    row = {"connector": "postgres", "config": {"host": "db", "port": "5432", "username": "u"}, "secret": crypto.seal({"password": "old"})}
    given = ConnectionConfig.model_validate(row["config"])
    assert with_saved_secrets(row, "postgres", given).password == "old"
    monkeypatch.setattr(config, "DATASOURCE_SECRET_KEY", Fernet.generate_key().decode())
    with pytest.raises(ConnectorError):
        with_saved_secrets(row, "postgres", given)
    assert with_saved_secrets(row, "postgres", given.model_copy(update={"password": "new"})).password == "new"
