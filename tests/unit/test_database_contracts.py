"""Pure authentication and canonical serialization contracts."""

from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    IndeterminateExecutionError,
    InvalidInputError,
    ScopeDeniedError,
    SourceUnavailableError,
)
from potbot.domain.serialization import canonical_json, content_hash
from potbot.persistence import database as database_module
from potbot.persistence.database import Database


def test_canonical_identity_ignores_object_key_order_but_preserves_sequence_order() -> None:
    assert canonical_json({"b": 2, "a": [1, 2]}) == '{"a":[1,2],"b":2}'
    assert content_hash({"b": 2, "a": [1, 2]}) == content_hash({"a": [1, 2], "b": 2})
    assert content_hash([1, 2]) != content_hash([2, 1])
    assert content_hash({"unicode": "é"}) == content_hash({"unicode": "é"})


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), {1: "bad"}, uuid4(), {"x": object()}]
)
def test_nonfinite_and_implicit_serializations_are_rejected(value: object) -> None:
    with pytest.raises(InvalidInputError):
        canonical_json(value)


def test_context_is_immutable_and_accepts_only_typed_identities() -> None:
    context = WorkspaceContext(uuid4(), uuid4())
    with pytest.raises(FrozenInstanceError):
        context.workspace_id = uuid4()  # type: ignore[misc]
    with pytest.raises(InvalidInputError):
        WorkspaceContext("not-a-uuid", uuid4())  # type: ignore[arg-type]


def test_database_identity_rejects_sql_fragments_and_hides_credentials() -> None:
    database = Database("postgresql://secret-password@localhost/example")
    assert "secret-password" not in repr(database)
    with pytest.raises(InvalidInputError):
        Database("example", "potbot; DROP SCHEMA public")


def test_administrative_help_requires_no_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from potbot.persistence.admin_cli import main

    monkeypatch.delenv("POTBOT_ADMIN_DSN", raising=False)
    monkeypatch.delenv("POTBOT_DSN", raising=False)
    with pytest.raises(SystemExit) as outcome:
        main(["--help"])
    assert outcome.value.code == 0
    assert "principal-bind" in capsys.readouterr().out


def test_administrative_missing_configuration_is_a_versioned_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from potbot.persistence.admin_cli import main

    monkeypatch.delenv("POTBOT_ADMIN_DSN", raising=False)
    assert main(["migrate"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["error"]["code"] == "invalid_input"
    assert payload["error"]["retryable"] is False


@pytest.mark.parametrize("failures", [1, 2])
def test_application_connection_retries_before_work_begins(monkeypatch, failures):
    psycopg = pytest.importorskip("psycopg")
    connections, pauses, scoped = [], [], []
    returned = SimpleNamespace()

    @contextmanager
    def connect(_self, actor, timeout):
        connections.append(timeout)
        if len(connections) <= failures:
            raise psycopg.OperationalError("transient connection stall")
        scoped.append(actor)
        yield returned

    monkeypatch.setattr(Database, "_scoped_connection", connect)
    monkeypatch.setattr(database_module.time, "sleep", pauses.append)
    actor = WorkspaceContext(uuid4(), uuid4())
    with Database("fixture").transaction(actor) as transaction:
        assert transaction is returned
    assert connections == [5, 10, 15][: failures + 1]
    assert pauses == [1, 2][:failures]
    assert scoped == [actor]


@pytest.mark.parametrize("after_work", [False, True])
def test_application_connection_refuses_to_retry_auth_or_transaction_work(monkeypatch, after_work):
    psycopg = pytest.importorskip("psycopg")
    connections, pauses = [], []

    @contextmanager
    def connect(_self, _actor, timeout):
        connections.append(timeout)
        if not after_work:
            raise psycopg.errors.InvalidPassword("authentication failed")
        yield object()

    monkeypatch.setattr(Database, "_scoped_connection", connect)
    monkeypatch.setattr(database_module.time, "sleep", pauses.append)
    error = IndeterminateExecutionError if after_work else SourceUnavailableError
    with pytest.raises(error), Database("fixture").transaction(WorkspaceContext(uuid4(), uuid4())):
        raise psycopg.OperationalError("connection lost after transaction work started")
    assert connections == [5]
    assert pauses == []


def test_application_connection_closes_when_commit_is_rejected(monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    events = []

    class RejectedCommit:
        def __enter__(self):
            return self

        def __exit__(self, error_type, _value, _traceback):
            assert error_type is None
            events.append("commit")
            raise psycopg.errors.InsufficientPrivilege("deferred constraint rejected commit")

        def execute(self, _statement, _parameters=None):
            return SimpleNamespace(fetchone=lambda: {"role": "fixture_role"})

        def close(self):
            events.append("close")

    connection = RejectedCommit()
    monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: connection)
    monkeypatch.setattr(database_module, "_restricted_login", lambda *_args: None)
    actor = WorkspaceContext(uuid4(), uuid4())
    with pytest.raises(ScopeDeniedError), Database("fixture").transaction(actor) as transaction:
        assert transaction is connection
        events.append("work")
    assert events == ["work", "commit", "close"]
