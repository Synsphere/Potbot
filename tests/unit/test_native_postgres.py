"""Native, user-scoped PostgreSQL install and recovery safety boundaries."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot import native_postgres
from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError


def test_native_release_artifacts_are_pinned_and_windows_compatible() -> None:
    assert native_postgres.MAMBA_VERSION == "2.9.0-0"
    assert len(native_postgres.MAMBA_RELEASES["win-64"]) == 64
    assert native_postgres.PORT > 1024
    assert "docker" not in native_postgres.provision_if_needed.__code__.co_names


def test_native_package_process_environment_is_confined(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PGDATA", "not-the-owned-cluster")
    monkeypatch.setenv("CONDA_PREFIX", "not-the-owned-packages")
    monkeypatch.setenv("MAMBA_ROOT_PREFIX", "not-the-owned-root")
    env = native_postgres._package_environment(tmp_path)
    assert "PGDATA" not in env and "CONDA_PREFIX" not in env
    assert env["MAMBA_ROOT_PREFIX"].startswith(str(tmp_path))
    assert env["PATH"].startswith(str(tmp_path / ".potbot" / "native-postgres" / "packages"))


def test_external_operator_database_is_never_adopted(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("POTBOT_ADMIN_DSN", "postgresql://external:test@localhost/unrelated")
    monkeypatch.setattr(native_postgres, "is_managed", lambda _root: False)
    monkeypatch.setattr(
        native_postgres, "_ensure_packages", lambda _root: pytest.fail("no install")
    )
    monkeypatch.setattr(
        native_postgres, "CredentialStore", lambda _profile: SimpleNamespace(get=lambda _key: None)
    )
    assert native_postgres.provision_if_needed(tmp_path) is False


def test_existing_owned_cluster_is_restarted_without_reinstallation(
    monkeypatch, tmp_path: Path
) -> None:
    calls: list[Path] = []
    monkeypatch.setattr(native_postgres, "is_managed", lambda _root: True)
    monkeypatch.setattr(native_postgres, "ensure_running", calls.append)
    monkeypatch.setattr(
        native_postgres, "_ensure_packages", lambda _root: pytest.fail("no install")
    )
    monkeypatch.setattr(
        native_postgres, "CredentialStore", lambda _profile: SimpleNamespace(get=lambda _key: None)
    )
    assert native_postgres.provision_if_needed(tmp_path)
    assert calls == [tmp_path]


def test_broken_marker_fails_closed_without_modifying_cluster(tmp_path: Path) -> None:
    parent, prefix, data, marker = native_postgres._paths(tmp_path)
    data.mkdir(parents=True)
    (data / "PG_VERSION").write_text("16\n")
    marker.write_text(json.dumps({"schema": "unknown", "port": 55436}), encoding="utf-8")
    with pytest.raises(InvalidInputError, match="differs from"):
        native_postgres._manifest(tmp_path)
    assert (data / "PG_VERSION").is_file()


def test_cluster_creation_refuses_an_existing_data_directory(monkeypatch, tmp_path: Path) -> None:
    parent, _prefix, data, _marker = native_postgres._paths(tmp_path)
    data.mkdir(parents=True)
    monkeypatch.setattr(
        native_postgres, "_ensure_packages", lambda _root: pytest.fail("no install")
    )
    with pytest.raises(InvalidInputError, match="already exists"):
        native_postgres._create_cluster(tmp_path)
    assert data.is_dir()


def test_unknown_postgres_listener_blocks_native_start(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        native_postgres,
        "_tools",
        lambda _prefix: (Path("initdb"), Path("pg_ctl"), Path("pg_config")),
    )
    monkeypatch.setattr(
        native_postgres.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=3)
    )
    monkeypatch.setattr(native_postgres, "_port_in_use", lambda: True)
    monkeypatch.setattr(
        native_postgres, "_command", lambda *a, **k: pytest.fail("should not start")
    )
    with pytest.raises(CapabilityUnavailableError, match="another process"):
        native_postgres._start_cluster(tmp_path, "secret")


def test_cold_start_allows_crash_recovery_beyond_original_timeout(monkeypatch, tmp_path):
    pg_ctl = tmp_path / "pg_ctl.exe"
    monkeypatch.setattr(native_postgres, "_tools", lambda _: (None, pg_ctl, None))
    monkeypatch.setattr(
        native_postgres.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=3)
    )
    monkeypatch.setattr(native_postgres, "_port_in_use", lambda: False)
    calls = []

    def start(command, root, *, label, timeout):
        assert root == tmp_path and label == "startup"
        assert command[:3] == [str(pg_ctl), "start", "-w"]
        wait = int(command[command.index("-t") + 1])
        assert 150 <= wait < timeout
        calls.append("started")

    monkeypatch.setattr(native_postgres, "_command", start)
    monkeypatch.setattr(native_postgres, "validate_connection", lambda _: calls.append("validated"))
    native_postgres._start_cluster(tmp_path, "secret")
    assert calls == ["started", "validated"]


def test_running_cluster_waits_for_recovery_before_validating(monkeypatch, tmp_path):
    pg_ctl = tmp_path / "pg_ctl.exe"
    pg_isready = tmp_path / "pg_isready.exe"
    monkeypatch.setattr(native_postgres, "_tools", lambda _: (None, pg_ctl, None))
    monkeypatch.setattr(native_postgres.time, "sleep", lambda _: None)
    monkeypatch.setattr(native_postgres, "_command", lambda *a, **k: pytest.fail("already running"))
    calls = []
    readiness = iter((2, 1, 0))

    def run(command, **kwargs):
        if command[0] == str(pg_ctl):
            assert command[1] == "status"
            calls.append("status")
            return SimpleNamespace(returncode=0)
        assert command[:6] == [
            str(pg_isready),
            "-q",
            "-h",
            "127.0.0.1",
            "-p",
            str(native_postgres.PORT),
        ]
        assert kwargs["timeout"] <= 5
        result = next(readiness)
        calls.append(result)
        return SimpleNamespace(returncode=result)

    monkeypatch.setattr(native_postgres.subprocess, "run", run)
    monkeypatch.setattr(native_postgres, "validate_connection", lambda _: calls.append("validated"))
    native_postgres._start_cluster(tmp_path, "secret")
    assert calls == ["status", 2, 1, 0, "validated"]


def test_already_running_cluster_cannot_wait_past_deadline(monkeypatch, tmp_path):
    monkeypatch.setattr(native_postgres, "_STARTUP_WAIT_SECONDS", 3)
    ticks = iter((0, 0, 2, 3))
    monkeypatch.setattr(native_postgres.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(native_postgres.time, "sleep", lambda delay: None)
    monkeypatch.setattr(
        native_postgres.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1)
    )
    with pytest.raises(CapabilityUnavailableError, match="did not become ready"):
        native_postgres._wait_for_running_cluster(tmp_path / "pg_ctl.exe", {})


def test_managed_password_requires_exact_original_vault_identity(monkeypatch) -> None:
    value = "postgresql://potbot_admin:password@another-host:55436/potbot"
    monkeypatch.setattr(
        native_postgres, "CredentialStore", lambda _profile: SimpleNamespace(get=lambda _key: value)
    )
    with pytest.raises(InvalidInputError, match="differs from"):
        native_postgres._password_from_vault()


@pytest.mark.parametrize(
    "mode", ["stale", "current", "external", "role-mismatch", "wrong-directory", "edited-history"]
)
def test_restart_upgrades_only_the_verified_native_prefix(monkeypatch, tmp_path, mode):
    from contextlib import contextmanager
    from uuid import uuid4

    from potbot.domain.auth import WorkspaceContext
    from potbot.domain.errors import RevisionConflictError, ScopeDeniedError
    from potbot.persistence import database
    from potbot.persistence.schema import application_migrations

    for name in ("POTBOT_DSN", "POTBOT_ADMIN_DSN"):
        monkeypatch.delenv(name, raising=False)
    admin = "postgresql://potbot_admin:private@127.0.0.1:55436/potbot?sslmode=disable"
    app = "postgresql://potbot_app_test:private@127.0.0.1:55436/potbot?sslmode=disable"
    if mode == "external":
        app += "&host=external.invalid"
    records = {"postgres.admin": admin, "postgres.application": app}
    monkeypatch.setattr(native_postgres, "is_managed", lambda root: True)
    monkeypatch.setattr(
        native_postgres, "CredentialStore", lambda _: SimpleNamespace(get=records.get)
    )
    calls = []
    monkeypatch.setattr(native_postgres, "ensure_running", lambda root: calls.append("start"))
    context = WorkspaceContext(uuid4(), uuid4())
    revisions = application_migrations()
    selected = revisions if mode == "current" else revisions[:70]
    rows = [
        {"version": item.version, "name": item.name, "checksum": item.checksum} for item in selected
    ]
    if mode == "edited-history":
        rows[-1]["checksum"] = "0" * 64

    class Application:
        def __init__(self, dsn, schema):
            assert dsn == app and schema == "potbot"

        @contextmanager
        def transaction(self, scoped):
            assert scoped == context
            calls.append("app")
            if mode == "role-mismatch":
                raise ScopeDeniedError("wrong role")
            yield None

    class Admin:
        def execute(self, sql):
            if sql.startswith("SELECT session_user"):
                return SimpleNamespace(
                    fetchone=lambda: {
                        "role": "potbot_admin",
                        "database": "potbot",
                        "host": "127.0.0.1/32",
                        "port": native_postgres.PORT,
                        "directory": str(
                            tmp_path / "foreign"
                            if mode == "wrong-directory"
                            else native_postgres._paths(tmp_path)[2]
                        ),
                    }
                )
            assert sql == "SELECT version,name,checksum FROM schema_migrations ORDER BY version"
            return SimpleNamespace(fetchall=lambda: rows)

    @contextmanager
    def admin_connection(dsn, schema):
        assert dsn == admin and schema == "potbot"
        calls.append("admin")
        yield Admin()

    def migrate(dsn, schema):
        assert dsn == admin and schema == "potbot"
        calls.append("migrate")

    monkeypatch.setattr(database, "Database", Application)
    monkeypatch.setattr(database, "admin_connection", admin_connection)
    monkeypatch.setattr(database, "migrate", migrate)
    if mode == "external":
        assert native_postgres.upgrade_owned_service_schema(tmp_path, "potbot", context) is False
        assert not calls
    elif mode in {"role-mismatch", "wrong-directory", "edited-history"}:
        errors = {
            "role-mismatch": ScopeDeniedError,
            "wrong-directory": InvalidInputError,
            "edited-history": RevisionConflictError,
        }
        with pytest.raises(errors[mode]):
            native_postgres.upgrade_owned_service_schema(tmp_path, "potbot", context)
        assert "migrate" not in calls
        if mode == "role-mismatch":
            assert "admin" not in calls
    else:
        assert native_postgres.upgrade_owned_service_schema(tmp_path, "potbot", context)
        assert calls == (
            ["start", "app", "admin", "migrate", "app"]
            if mode == "stale"
            else ["start", "app", "admin", "app"]
        )
