"""Portable, least-privilege persistent service management for the existing uv launchers.

The three start.* launchers install uv/Python and call ``potbot service install``.
Services run as the installing user so OS-vault credentials remain accessible.
Systemd user units, launchd user agents and Windows per-user scheduled tasks
are distinct managers; no SYSTEM/root task or shell-script service wrapper is used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import queue
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.api.observability import EventLogger
from potbot.credentials import CredentialStore, credential_profile, resolve_postgres_dsn
from potbot.dependencies import project_root
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    CapabilityUnavailableError,
    DomainError,
    InvalidInputError,
    RevisionConflictError,
)
from potbot.models.hosted_policy import HostedPolicy

UNIT_NAME = "potbot.service"
MAC_NAME = "uk.co.potbot.service"
WINDOWS_NAME = "Potbot-User-Service"


@dataclass(frozen=True)
class ServiceConfig:
    workspace_id: str
    principal_id: str
    provider_policy: str
    schema: str = "potbot"
    host: str = "127.0.0.1"
    port: int = 8765
    allowed_origins: tuple[str, ...] = ()
    log_content: bool = False
    credential_profile: str = "default"
    operator_manifest: str | None = None
    scoped_worker_launcher: bool = False
    native_cog_config: str | None = None
    remote_api_bridge_config: str | None = None
    debugger_forwarding: str | None = None
    frontend_enabled: bool = False
    workflow_revalidation: bool = False
    inventory_profile: str | None = None
    native_owner_browser: bool = False
    home_creator_native_config: str | None = None
    home_creator_native_exclusive: bool = False
    home_creator_native_qwen_dragon_memory_pressure: bool = False

    @classmethod
    def load(cls, path: Path) -> ServiceConfig:
        try:
            with path.open("rb") as reader:
                raw = reader.read(8193)
        except OSError:
            raise InvalidInputError("Service configuration is unavailable or invalid.") from None
        return cls.from_bytes(raw)

    @classmethod
    def from_bytes(cls, raw: bytes) -> ServiceConfig:
        try:
            if len(raw) > 8192:
                raise ValueError
            record = json.loads(raw)
            record["allowed_origins"] = tuple(record.get("allowed_origins", []))
            config = cls(**record)
            config.validate()
            return config
        except (ValueError, TypeError, KeyError, AttributeError):
            raise InvalidInputError("Service configuration is unavailable or invalid.") from None

    def validate(self) -> None:
        from potbot.api.server_cli import _origins
        from potbot.persistence.database import _identifier

        try:
            UUID(self.workspace_id)
            UUID(self.principal_id)
            _identifier(self.schema)
            if not 1 <= self.port <= 65535:
                raise ValueError
            args = argparse.Namespace(
                host=self.host, port=self.port, allowed_origin=list(self.allowed_origins)
            )
            _origins(args)
            if (
                credential_profile({"POTBOT_CREDENTIAL_PROFILE": self.credential_profile})
                != self.credential_profile
            ):
                raise ValueError
            if type(self.log_content) is not bool or type(self.workflow_revalidation) is not bool:
                raise ValueError
            if type(self.native_owner_browser) is not bool or (
                self.native_owner_browser and (sys.platform != "win32" or not self.frontend_enabled)
            ):
                raise ValueError
            if type(self.frontend_enabled) is not bool or (
                self.frontend_enabled and self.host not in {"localhost", "127.0.0.1", "::1"}
            ):
                raise ValueError
            if not Path(self.provider_policy).is_absolute():
                raise ValueError
            if self.inventory_profile is not None and (
                not isinstance(self.inventory_profile, str)
                or not 1 <= len(self.inventory_profile) <= 4096
                or any(ord(char) < 32 or ord(char) == 127 for char in self.inventory_profile)
                or not Path(self.inventory_profile).is_absolute()
            ):
                raise ValueError
            if self.operator_manifest is not None and (
                not isinstance(self.operator_manifest, str)
                or not Path(self.operator_manifest).is_absolute()
                or not sys.platform.startswith("linux")
            ):
                raise ValueError
            if type(self.scoped_worker_launcher) is not bool or (
                self.scoped_worker_launcher and self.operator_manifest is None
            ):
                raise ValueError
            if self.native_cog_config is not None and (
                not self.scoped_worker_launcher
                or not isinstance(self.native_cog_config, str)
                or not Path(self.native_cog_config).is_absolute()
            ):
                raise ValueError
            if type(self.home_creator_native_exclusive) is not bool or (
                self.home_creator_native_exclusive and self.home_creator_native_config is None
            ):
                raise ValueError
            if type(self.home_creator_native_qwen_dragon_memory_pressure) is not bool:
                raise ValueError
            if self.home_creator_native_qwen_dragon_memory_pressure:
                import socket

                if not (
                    self.home_creator_native_exclusive
                    and self.frontend_enabled
                    and self.home_creator_native_config is not None
                    and sys.platform == "win32"
                    and socket.gethostname().casefold() == "dragon"
                ):
                    raise ValueError
            if self.home_creator_native_config is not None and (
                sys.platform != "win32"
                or self.host not in {"localhost", "127.0.0.1", "::1"}
                or self.operator_manifest is not None
                or not isinstance(self.home_creator_native_config, str)
                or not Path(self.home_creator_native_config).is_absolute()
            ):
                raise ValueError
            if self.remote_api_bridge_config is not None and (
                sys.platform != "win32"
                or not isinstance(self.remote_api_bridge_config, str)
                or not Path(self.remote_api_bridge_config).is_absolute()
            ):
                raise ValueError
            if self.debugger_forwarding is not None and (
                not sys.platform.startswith("linux")
                or not isinstance(self.debugger_forwarding, str)
                or not Path(self.debugger_forwarding).is_absolute()
            ):
                raise ValueError
        except (ValueError, TypeError):
            raise InvalidInputError(
                "Service configuration contains invalid scope or listener settings."
            ) from None


def service_home() -> Path:
    return project_root() / ".potbot" / "service"


def config_path() -> Path:
    return service_home() / "config.json"


def _configuration_snapshot() -> tuple[ServiceConfig, str]:
    with config_path().open("rb") as source:
        raw = source.read(8193)
    return ServiceConfig.from_bytes(raw), hashlib.sha256(raw).hexdigest()


def _atomic_configuration(config: ServiceConfig, *, expected_sha256: str | None = None) -> None:
    from potbot.instance import _Gate

    config.validate()
    directory = service_home()
    if directory.exists() and directory.is_symlink():
        raise InvalidInputError("Service directory cannot be a symbolic link.")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        directory.chmod(0o700)
    with _Gate(directory):
        target = config_path()
        if target.is_symlink():
            raise InvalidInputError("Service configuration cannot be a symbolic link.")
        if expected_sha256 is not None:
            _, actual = _configuration_snapshot()
            if actual != expected_sha256:
                raise RevisionConflictError("Service configuration changed; review again.")
        temporary = directory / (".config-" + secrets.token_hex(8))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as writer:
                json.dump(asdict(config), writer, sort_keys=True)
                writer.write("\n")
                writer.flush()
                os.fsync(writer.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def _manager() -> str:
    if sys.platform == "win32":
        return "windows_task"
    if sys.platform == "darwin":
        return "launchd"
    if sys.platform.startswith("linux"):
        return "systemd_user"
    raise InvalidInputError("Persistent service installation is unsupported on this platform.")


def _service_command() -> list[str]:
    # Resolving a venv's interpreter symlink selects the base Python and loses its packages.
    return [os.path.abspath(sys.executable), "-m", "potbot.startup", "service", "run"]


def _systemd_unit(*, scoped_worker_launcher: bool = False) -> str:
    def quote(arg: str) -> str:
        if "\n" in arg or "\r" in arg:
            raise InvalidInputError("Service executable path must fit on one unit-file line.")
        return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'

    command = " ".join(quote(part) for part in _service_command())
    vault = "Environment=POTBOT_CREDENTIAL_PROFILE=" + credential_profile() + "\n"
    directory = str(project_root())
    if "\n" in directory or "\r" in directory or directory != directory.rstrip():
        raise InvalidInputError("Project path cannot be represented in a systemd unit.")
    # WorkingDirectory takes a single path. Quotes would become part of that path.
    directory = directory.replace("%", "%%")
    monitor_environment = ""
    if scoped_worker_launcher:
        from potbot.tools.scoped_provision import ENV_FILE

        monitor_environment = f"EnvironmentFile=-{ENV_FILE}\n"
    return (
        "[Unit]\nDescription=Potbot API and hosted inference worker\n"
        "After=network-online.target\nWants=network-online.target\n\n"
        "[Service]\nType=simple\nWorkingDirectory="
        + directory
        + "\n"
        + vault
        + monitor_environment
        + "ExecStart="
        + command
        + "\nRestart=on-failure\nRestartSec=5\nTimeoutStopSec=30\n"
        "NoNewPrivileges=true\n\n[Install]\nWantedBy=default.target\n"
    )


def _run_manager(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, timeout=40, check=False)


def _managed(command: list[str]) -> None:
    try:
        result = _run_manager(command)
        if result.returncode:
            # Manager errors can echo arbitrary environment/user paths. Never print
            # stderr from systemctl, launchctl or schtasks without redaction.
            raise InvalidInputError(
                "Service manager rejected the operation; inspect its local diagnostics."
            )
    except (OSError, subprocess.TimeoutExpired):
        raise InvalidInputError("The native service manager is unavailable.") from None


def install_manager(*, scoped_worker_launcher: bool = False) -> None:
    manager = _manager()
    if manager == "systemd_user":
        unit = Path.home() / ".config" / "systemd" / "user" / UNIT_NAME
        unit.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        unit.write_text(
            _systemd_unit(scoped_worker_launcher=scoped_worker_launcher), encoding="utf-8"
        )
        _managed(["systemctl", "--user", "daemon-reload"])
        _managed(["systemctl", "--user", "enable", UNIT_NAME])
    elif manager == "launchd":
        plist = Path.home() / "Library" / "LaunchAgents" / (MAC_NAME + ".plist")
        plist.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        content = {
            "Label": MAC_NAME,
            "ProgramArguments": _service_command(),
            "WorkingDirectory": str(project_root()),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": str(service_home() / "launchd.log"),
            "StandardErrorPath": str(service_home() / "launchd.log"),
        }
        plist.write_bytes(plistlib.dumps(content))
    else:
        # A per-user ONLOGON task has vault access; SYSTEM would not. The Python
        # supervisor restarts both children when they exit unexpectedly.
        argument = subprocess.list2cmdline(_service_command())
        _managed(
            [
                "schtasks",
                "/Create",
                "/F",
                "/SC",
                "ONLOGON",
                "/TN",
                WINDOWS_NAME,
                "/TR",
                argument,
                "/RL",
                "LIMITED",
            ]
        )


def manager_action(action: str) -> None:
    if action == "stop":
        from potbot.instance import request_stop, wait_stopped

        # /End and TerminateProcess skip Python finally blocks. Ask the live
        # owner to stop and prove it relinquished its kernel lease first.
        if request_stop("service", root=project_root()):
            if not wait_stopped("service", root=project_root(), timeout=60):
                raise CapabilityUnavailableError(
                    "Potbot is still stopping; its instance lock remains held."
                )
            return
    manager = _manager()
    if manager == "systemd_user":
        _managed(["systemctl", "--user", action, UNIT_NAME])
    elif manager == "launchd":
        domain = f"gui/{os.getuid()}"
        label = f"{domain}/{MAC_NAME}"
        plist = str(Path.home() / "Library" / "LaunchAgents" / (MAC_NAME + ".plist"))
        if action == "start":
            existing = _run_manager(["launchctl", "print", label])
            if existing.returncode == 0:
                _managed(["launchctl", "kickstart", "-k", label])
            else:
                _managed(["launchctl", "bootstrap", domain, plist])
        elif action == "stop":
            _managed(["launchctl", "bootout", label])
        else:
            raise InvalidInputError("Unknown launchd operation.")
    elif action in {"start", "stop"}:
        _managed(["schtasks", "/Run" if action == "start" else "/End", "/TN", WINDOWS_NAME])
    else:
        raise InvalidInputError("Unknown service manager operation.")


def remove_manager() -> None:
    manager = _manager()
    if manager == "systemd_user":
        _managed(["systemctl", "--user", "disable", "--now", UNIT_NAME])
        (Path.home() / ".config" / "systemd" / "user" / UNIT_NAME).unlink(missing_ok=True)
        _managed(["systemctl", "--user", "daemon-reload"])
    elif manager == "launchd":
        try:
            manager_action("stop")
        except InvalidInputError:
            pass
        (Path.home() / "Library" / "LaunchAgents" / (MAC_NAME + ".plist")).unlink(missing_ok=True)
    else:
        _managed(["schtasks", "/Delete", "/F", "/TN", WINDOWS_NAME])


def _token_store() -> tuple[bool, str | None]:
    # Refuse plaintext fallback on a headless machine with no native vault.
    store = CredentialStore(credential_profile())
    existing = store.get("api.access_token")
    if existing:
        return False, None
    generated = secrets.token_urlsafe(48)
    store.set("api.access_token", generated)
    return True, generated


def install(args: argparse.Namespace) -> dict[str, Any]:
    if config_path().exists() and not args.replace:
        raise InvalidInputError("Service already configured; use --replace to change settings.")
    policy = HostedPolicy.read(args.provider_policy.resolve())
    if args.download_embeddings:
        from potbot.api.observability import TransferProgress
        from potbot.dependencies import ConsoleProgress, ensure_standard_model, project_root

        logger = EventLogger(log_path=service_home() / "downloads.jsonl")
        console, telemetry = ConsoleProgress(), TransferProgress(logger)

        def progress(event: Any) -> None:
            console(event)
            telemetry(event)

        logger.emit("model.install.start", model="Qwen/Qwen3-Embedding-0.6B")
        ensure_standard_model(project_root(), progress=progress)
        logger.emit("model.install.completed", model="Qwen/Qwen3-Embedding-0.6B", verified=True)
    if args.migrate:
        from potbot.persistence.database import migrate

        migrate(resolve_postgres_dsn("admin"), args.schema)
    from potbot.persistence.database import Database

    context = WorkspaceContext(args.workspace_id, args.principal_id)
    with Database(resolve_postgres_dsn(), args.schema).transaction(context):
        pass
    config = ServiceConfig(
        str(args.workspace_id),
        str(args.principal_id),
        str(args.provider_policy.resolve()),
        schema=args.schema,
        host=args.host,
        port=args.port,
        allowed_origins=tuple(args.allowed_origin),
        log_content=args.log_content,
        credential_profile=credential_profile(),
        operator_manifest=str(args.operator_manifest.resolve(strict=True))
        if args.operator_manifest is not None
        else None,
        scoped_worker_launcher=getattr(args, "scoped_worker_launcher", False),
        native_cog_config=str(args.native_cog_config.absolute())
        if getattr(args, "native_cog_config", None) is not None
        else None,
        remote_api_bridge_config=str(args.remote_api_bridge_config.absolute())
        if getattr(args, "remote_api_bridge_config", None) is not None
        else None,
        home_creator_native_exclusive=getattr(args, "home_creator_native_exclusive", False),
        home_creator_native_config=str(args.home_creator_native_config.absolute())
        if getattr(args, "home_creator_native_config", None) is not None
        else None,
        inventory_profile=str(args.inventory_profile.absolute())
        if getattr(args, "inventory_profile", None) is not None
        else None,
        debugger_forwarding=str(args.debugger_forwarding.absolute())
        if getattr(args, "debugger_forwarding", None) is not None
        else None,
    )
    config.validate()
    if config.inventory_profile is not None:
        from potbot.tools.local_inventory import InventoryProfile

        InventoryProfile.read(Path(config.inventory_profile), UUID(config.workspace_id))
    if config.remote_api_bridge_config is not None:
        from potbot.syn_release.contracts import document
        from potbot.syn_release.remote_api_bridge import BridgeSettings
        from potbot.tools.remote_release_material import read_regular

        BridgeSettings.parse(
            document(read_regular(Path(config.remote_api_bridge_config), 4096)), context
        )
    if config.debugger_forwarding is not None:
        from potbot.debugging.service import read_registration

        read_registration(Path(config.debugger_forwarding), UUID(config.workspace_id))
    if config.native_cog_config is not None:
        from potbot.controller.native_cog_dispatch import read_profile

        profile, _ = read_profile(Path(config.native_cog_config))
        if profile["workspace_id"] != config.workspace_id:
            raise InvalidInputError("Native Cog configuration belongs to another workspace.")
    if config.operator_manifest is not None:
        from potbot.tools.operator_cli import parse_manifest

        selected = parse_manifest(Path(config.operator_manifest))
        if str(selected.workspace_id) != config.workspace_id:
            raise InvalidInputError("Operator manifest belongs to a different workspace")
    # Server-side disclosure policy always governs external provider use.
    if not policy.rules or not policy.allow_prompt_disclosure:
        print(
            "[Potbot setup] No hosted models enabled by provider policy; "
            "the API will list potbot but inference will remain unavailable.",
            file=sys.stderr,
        )
    created, key = _token_store()
    _atomic_configuration(config)
    install_manager(scoped_worker_launcher=config.scoped_worker_launcher)
    if not args.no_start:
        manager_action("start")
    # Only display the new token once, to the installing user's terminal, never
    # when stdout is redirected to a log/CI pipeline.
    if created and key and sys.stdout.isatty():
        print("Potbot API key (shown once; store safely): " + key, file=sys.stdout)
    return {
        "installed": True,
        "manager": _manager(),
        "started": not args.no_start,
        "api_base_url": f"http://{config.host}:{config.port}/v1",
        "dashboard": f"http://{config.host}:{config.port}",
        "api_key": "stored_in_native_vault" if created else "existing_native_vault_key",
        "api_key_displayed": bool(created and sys.stdout.isatty()),
        "credential_retrieval": "start.* credentials api-show (interactive terminal only)",
    }


# Only fixed stage identifiers are accepted from the child process; never
# copy arbitrary child output or custody credentials into the GUI status file.
_XPRA_STAGES = {
    "custody-quiesce",
    "custody-prepare",
    "custody-network",
    "custody-authority",
    "custody-tcp",
    "custody-auth",
    "custody-tcp-failed",
    "custody-auth-failed",
    "custody-ready",
    "wsl-launch",
    "secret-service",
    "operator-starting",
    "operator-health",
    "xpra-starting",
    "xpra-wsl-ready",
    "runtime-failed",
    "custody-firewall",
    "custody-firewall-admin",
    "custody-firewall-declined",
    "custody-firewall-failed",
    "database-prepare",
    "database-firewall",
    "database-firewall-admin",
    "database-firewall-declined",
    "database-firewall-failed",
    "database-health",
    "database-ready",
    "database-failed",
}
_XPRA_STARTUP_FAILURES = {
    "custody-tcp-failed",
    "custody-auth-failed",
    "custody-firewall-declined",
    "custody-firewall-failed",
    "database-firewall-declined",
    "database-firewall-failed",
    "database-failed",
    "wsl-preparation-failed",
}


def _xpra_display_stage(stage: str, *, ready: bool, blocked: bool, timed_out: bool) -> str:
    """Distinguish a retryable child failure from an exhausted restart budget."""
    if ready:
        return "ready"
    if blocked:
        return stage if stage in _XPRA_STARTUP_FAILURES | {"startup-timeout"} else "restart-limit"
    if stage == "xpra-wsl-ready":
        return "host-bridge-unreachable"
    if timed_out:
        return "startup-timeout"
    return stage


def _xpra_health(workspace: str, token: str) -> bool:
    request = urllib.request.Request(
        "http://127.0.0.1:8766/v1/xpra/status",
        headers={"Authorization": "Bearer " + token},
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=3) as response:
            raw = response.read(8193)
        value = json.loads(raw) if len(raw) <= 8192 else None
        return (
            isinstance(value, dict)
            and value.get("workspaceId") == workspace
            and value.get("available") is True
        )
    except (OSError, ValueError):
        return False


def _write_xpra_status(home: Path, workspace: str, stage: str, ready: bool) -> None:
    from potbot.core_runtime import _private_write

    try:
        _private_write(
            home / "xpra-status.json",
            {
                "workspace": workspace,
                "stage": stage,
                "ready": ready,
                "updated": time.time(),
            },
            # A replaceable heartbeat must not stall supervision on a disk flush.
            durable=False,
        )
    except OSError:
        # Windows may briefly hold the status file open in the desktop reader.
        # The next supervisor tick retries; this is not a runtime authority file.
        pass


def _supervise(config: ServiceConfig) -> int:
    """Keep every mandatory Potbot core component under one service owner."""
    from potbot.instance import InstanceLease, StartupCancelled

    stopped = threading.Event()
    with InstanceLease("service", root=project_root(), stop_event=stopped) as lease:
        previous_handlers = {}

        def halt(_sig: int, _frame: Any) -> None:
            stopped.set()

        for name in ("SIGTERM", "SIGINT"):
            if hasattr(signal, name):
                signum = getattr(signal, name)
                previous_handlers[signum] = signal.getsignal(signum)
                signal.signal(signum, halt)
        try:
            lease.check_stop()
            if config.credential_profile != credential_profile():
                raise InvalidInputError(
                    "Service credential profile does not match the running user."
                )
            from potbot.native_postgres import upgrade_owned_service_schema

            # Owned PostgreSQL has an independent lifetime. Upgrade a verified
            # native schema *before* starting any API/worker/GUI children.
            # External endpoints remain explicitly operator-administered.
            upgrade_owned_service_schema(
                project_root(),
                config.schema,
                WorkspaceContext(UUID(config.workspace_id), UUID(config.principal_id)),
            )
            lease.check_stop()
            if os.name == "nt":
                from potbot.windows_process_job import contain_service_process

                contain_service_process()
                # Windows releases this only when the process exits and its job
                # tears down descendants, including grandchildren and uv.
                lease.retain_until_exit()
            return _supervise_owned(config, lease)
        except StartupCancelled:
            return 0
        finally:
            for signum, previous in previous_handlers.items():
                signal.signal(signum, previous)


def _begin_windows(config: ServiceConfig, token: str) -> queue.Queue[tuple[bool, Any]]:
    """Allow stop to exit a Windows supervisor during lengthy WSL preparation.

    The worker is daemonized, and both job and instance lease stay alive until
    process teardown. It cannot spawn children after a new owner is admitted.
    """
    from potbot.windows_core_runtime import prepare_windows_core_runtime

    result: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def prepare() -> None:
        try:
            result.put((True, prepare_windows_core_runtime(config, token)))
        except BaseException as error:
            result.put((False, error))

    threading.Thread(target=prepare, daemon=True).start()
    return result


def _prepare_windows(config: ServiceConfig, token: str, lease: Any) -> Any:
    """Operator-bound installations require preparation before other children."""
    result = _begin_windows(config, token)
    while True:
        lease.check_stop()
        try:
            succeeded, value = result.get(timeout=0.1)
        except queue.Empty:
            continue
        lease.check_stop()
        if succeeded:
            return value
        raise value


def _api_allowed_origins(config: ServiceConfig) -> tuple[str, ...]:
    if not config.frontend_enabled:
        return config.allowed_origins

    from potbot.api.server_cli import _origins
    from potbot.core_runtime import UI_BROWSER_ORIGINS

    # Explicit --allowed-origin flags replace the API's listener defaults.
    # Preserve those defaults (or the operator's explicit list) when adding the
    # supervised frontend, whose server sends its own origin on protected calls.
    existing = _origins(
        argparse.Namespace(
            host=config.host, port=config.port, allowed_origin=config.allowed_origins
        )
    )
    return tuple(dict.fromkeys((*existing, *UI_BROWSER_ORIGINS)))


def _defer_creator_competing_helpers(commands: dict[str, list[str]]) -> list[str]:
    """Opt-in launch layout only; never stop or adopt an already-running owner."""
    removed = [
        name for name in commands if name == "ollama-cpu" or name.startswith("ollama-managed-")
    ]
    for name in removed:
        commands.pop(name)
    return sorted(removed)


def _supervise_owned(config: ServiceConfig, lease: Any) -> int:
    if config.credential_profile != credential_profile():
        raise InvalidInputError("Service credential profile does not match the running user.")
    stopped = lease.stopped
    if config.inventory_profile is not None:
        from potbot.tools.local_inventory import InventoryProfile

        InventoryProfile.read(Path(config.inventory_profile), UUID(config.workspace_id))
    home = service_home()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    if home.is_symlink():
        raise InvalidInputError("Operator service home must not be a symbolic link")
    if os.name == "posix":
        home.chmod(0o700)
    events = EventLogger(log_path=home / "supervisor.jsonl")
    policy = config.provider_policy
    xpra_policy: Path | None = None
    xpra_token: str | None = None
    xpra_approval_key: str | None = None
    xpra_home: Path | None = None
    pending: queue.Queue[tuple[bool, Any]] | None = None
    xpra_remote_command: tuple[str, ...] | None = None
    xpra_remote_environment: dict[str, str] | None = None
    if config.frontend_enabled:
        xpra_token = secrets.token_urlsafe(48)
        xpra_approval_key = secrets.token_urlsafe(48)
        if os.name == "nt" and config.operator_manifest is None:
            # Home's Windows API and hosted jobs do not use the WSL operator.
            # Admit the bridge only after its signed preparation succeeds.
            pending = _begin_windows(config, xpra_token)
        elif os.name == "nt":
            remote = _prepare_windows(config, xpra_token, lease)
            xpra_remote_command = remote.command
            xpra_remote_environment = remote.environment
        else:
            from potbot.core_runtime import prepare_core_runtime

            xpra_policy, xpra_home = prepare_core_runtime(config)
    lease.check_stop()
    common = [
        "--workspace-id",
        config.workspace_id,
        "--principal-id",
        config.principal_id,
        "--schema",
        config.schema,
    ]
    commands = {
        "api": _service_command()[:2]
        + [
            "potbot.startup",
            "serve",
            *common,
            "--provider-policy",
            policy,
            "--host",
            config.host,
            "--port",
            str(config.port),
            "--log-file",
            str(home / "api.jsonl"),
            *(["--log-content"] if config.log_content else []),
            *(
                ["--allow-qwen-dragon-memory-pressure"]
                if config.home_creator_native_qwen_dragon_memory_pressure
                else []
            ),
            *(
                ["--home-creator-native-config", config.home_creator_native_config]
                if config.home_creator_native_config
                else []
            ),
            *(
                ["--inventory-profile", config.inventory_profile]
                if config.inventory_profile
                else []
            ),
            *(
                part
                for origin in _api_allowed_origins(config)
                for part in ("--allowed-origin", origin)
            ),
        ],
        "worker": _service_command()[:2]
        + ["potbot.startup", "jobs", "worker", *common, "--provider-policy", policy],
        "atomic-scheduler": _service_command()[:2]
        + [
            "potbot.startup",
            "atomic-graphs",
            *common,
            "worker",
            "--interval",
            "2",
            "--graphs",
            "20",
            "--leaves",
            "8",
        ],
    }
    if (
        os.name == "nt"
        and config.operator_manifest is None
        and (project_root() / ".potbot/local-cpu-research/runtime.json").is_file()
    ):
        # Run independently of WSL preparation and API readiness. The helper
        # rechecks the provider policy and file pins before every launch.
        commands = {
            "ollama-cpu": _service_command()[:2]
            + ["potbot.models.ollama_service", "--provider-policy", policy],
            **commands,
        }
    managed_ports: tuple[int, ...] = ()
    if os.name == "nt" and config.operator_manifest is None:
        from potbot.models.ollama_managed import configured_ports

        managed_ports = configured_ports(project_root(), Path(policy))

        commands = {
            **{
                f"ollama-managed-{port}": _service_command()[:2]
                + [
                    "potbot.models.ollama_managed",
                    "--provider-policy",
                    policy,
                    "--port",
                    str(port),
                ]
                for port in managed_ports
            },
            **commands,
        }
    if config.home_creator_native_exclusive:
        deferred = _defer_creator_competing_helpers(commands)
        managed_ports = ()
        events.emit("service.home_creator_native_exclusive", deferred_components=deferred)
    if config.workflow_revalidation:
        commands["workflow-revalidation"] = _service_command()[:2] + [
            "potbot.startup",
            "worker",
            *common,
            "revalidate",
        ]
    rebenchmark = home / "rebenchmark.json"
    if rebenchmark.is_file():
        commands["home-rebenchmark"] = _service_command()[:2] + [
            "scripts.benchmark_home_rechecks",
            *common,
            "--profile",
            str(rebenchmark),
            "--provider-policy",
            policy,
        ]
    if config.debugger_forwarding is not None:
        commands["debugger"] = _service_command()[:2] + [
            "potbot.debugging.service",
            *common,
            "--registration",
            config.debugger_forwarding,
        ]
    if config.frontend_enabled:
        assert xpra_token is not None
        if xpra_remote_command is not None:
            commands["xpra"] = list(xpra_remote_command)
        elif pending is None:
            from potbot.core_runtime import UI_BROWSER_ORIGINS

            assert xpra_policy is not None and xpra_home is not None
            commands["xpra"] = _service_command()[:2] + [
                "potbot.tools.x11_workspace_server",
                "--workspace-id",
                config.workspace_id,
                "--sandbox-root",
                str(xpra_home),
                *(part for origin in UI_BROWSER_ORIGINS for part in ("--browser-origin", origin)),
                "--port",
                "8766",
                "--apps-policy",
                str(xpra_policy),
            ]
        commands["frontend"] = _service_command()[:2] + ["potbot.frontend_worker"]
    children: dict[str, subprocess.Popen[str]] = {}
    env = dict(os.environ)
    from potbot.models.frontend_owner_pin import ENV_NAMES as FRONTEND_OWNER_ENV
    from potbot.models.owner_pin_registry import ENV_NAMES

    for name in (*ENV_NAMES, *FRONTEND_OWNER_ENV):
        env.pop(name, None)
    from potbot.models.placement_runtime import REQUIRED_ENV
    from potbot.models.placement_runtime import status as placement_runtime_status

    placement_runtime = placement_runtime_status(project_root())
    if placement_runtime.required:
        env[REQUIRED_ENV] = "1"
        # No raw manager-owned listener is started under strict broker mode
        # while exclusive backend custody is unavailable. Never stop or adopt
        # an already running third-party process to make this true.
        for component in tuple(commands):
            if component == "ollama-cpu" or component.startswith("ollama-managed-"):
                commands.pop(component)
        managed_ports = ()
        events.emit("service.placement_runtime_held", reason=placement_runtime.reason)
    else:
        env.pop(REQUIRED_ENV, None)
    env.pop("POTBOT_XPRA_APPROVAL_KEY", None)
    home_browser_grant = env.pop("POTBOT_HOME_BROWSER_GRANT_PATH", None)
    home_browser_artifacts = env.pop("POTBOT_HOME_BROWSER_ARTIFACT_ROOT", None)
    if (home_browser_grant is None) != (home_browser_artifacts is None):
        raise InvalidInputError(
            "Home browser requires both private grant path and ArtifactStore root"
        )
    if home_browser_grant is not None and (
        xpra_token is None
        or not Path(home_browser_grant).is_absolute()
        or not Path(home_browser_artifacts or "").is_absolute()
    ):
        raise InvalidInputError(
            "Home browser requires a managed Xpra bridge and absolute host paths"
        )
    env.pop("POTBOT_HOME_BROWSER_GRANT", None)
    env.pop("POTBOT_HOME_XPRA_TOKEN", None)
    env.pop("POTBOT_ADMIN_DSN", None)  # Privileged migration authority never reaches workers.
    env.pop("POTBOT_NATIVE_COG_CONFIG", None)
    env.pop("POTBOT_REMOTE_API_BRIDGE", None)
    env["POTBOT_CREDENTIAL_PROFILE"] = config.credential_profile
    env["POTBOT_PROJECT_ROOT"] = str(project_root())
    env["POTBOT_LOG_FILE"] = str(home / "worker.jsonl")
    env["POTBOT_LOG_CONTENT"] = "1" if config.log_content else "0"
    child_envs: dict[str, dict[str, str]] = {}
    operator_attachment = None
    scoped_endpoint: Path | None = None
    if config.operator_manifest is not None:
        from potbot.tools.operator_attachment_s13 import (
            OperatorAttachmentClient,
            mount_fingerprint,
        )
        from potbot.tools.operator_cli import parse_manifest
        from potbot.tools.scoped_launcher import DEFAULT_SOCKET

        paths = parse_manifest(Path(config.operator_manifest))
        if str(paths.workspace_id) != config.workspace_id:
            raise InvalidInputError("Operator manifest workspace differs from service scope")
        socket_path = home / "operator.sock"
        if config.scoped_worker_launcher:
            scoped_endpoint = DEFAULT_SOCKET
            env["POTBOT_OPERATOR_SCOPED_LAUNCHER"] = str(scoped_endpoint)
        if config.native_cog_config is not None:
            env["POTBOT_NATIVE_COG_CONFIG"] = config.native_cog_config
            env["POTBOT_OPERATOR_MANIFEST"] = config.operator_manifest
        for mount in (
            paths.rootfs,
            paths.home,
            paths.model_staging,
            paths.shared_models,
            paths.shared_tools,
            paths.ai_config_dir,
            paths.ai_history_dir,
        ):
            physical = mount.resolve(strict=True)
            if socket_path == physical or socket_path.is_relative_to(physical):
                raise InvalidInputError("Managed service socket overlaps a guest mount")
            if config.scoped_worker_launcher and (
                DEFAULT_SOCKET == physical or DEFAULT_SOCKET.is_relative_to(physical)
            ):
                raise InvalidInputError("Scoped worker launcher socket overlaps a guest mount")
        operator_attachment = OperatorAttachmentClient(
            socket_path=socket_path,
            workspace_id=paths.workspace_id,
            image_digest=paths.image_digest,
            qualification_sha256=paths.qualification_sha256,
            mounts_sha256=mount_fingerprint(paths.ai_config_dir, paths.ai_history_dir),
        )
        env.update(
            {
                "POTBOT_OPERATOR_REQUIRED": "1",
                "POTBOT_OPERATOR_SOCKET": str(socket_path),
                "POTBOT_OPERATOR_WORKSPACE_ID": str(paths.workspace_id),
                "POTBOT_OPERATOR_IMAGE_DIGEST": paths.image_digest,
                "POTBOT_OPERATOR_QUALIFICATION_SHA256": paths.qualification_sha256,
                "POTBOT_OPERATOR_MOUNTS_SHA256": operator_attachment.mounts_sha256,
            }
        )
        commands = {
            "operator": _service_command()[:2]
            + [
                "potbot.startup",
                "operator",
                "run",
                "--manifest",
                config.operator_manifest,
                "--socket-path",
                str(socket_path),
            ],
            **commands,
        }
    if config.remote_api_bridge_config is not None:
        for component in ("api", "worker"):
            child_envs[component] = {
                **env,
                "POTBOT_REMOTE_API_BRIDGE": config.remote_api_bridge_config,
            }
    if xpra_token is not None:
        from potbot.core_runtime import frontend_bridge_environment

        assert xpra_approval_key is not None
        child_envs["api"] = {
            **child_envs.get("api", env),
            "POTBOT_XPRA_APPROVAL_KEY": xpra_approval_key,
        }
        if xpra_remote_environment is not None:
            child_envs["xpra"] = {
                **xpra_remote_environment,
                "POTBOT_XPRA_APPROVAL_KEY": xpra_approval_key,
            }
        elif pending is None:
            xpra_env = dict(env)
            xpra_env["POTBOT_XPRA_BRIDGE_TOKEN"] = xpra_token
            xpra_env["POTBOT_XPRA_APPROVAL_KEY"] = xpra_approval_key
            xpra_env["POTBOT_GUI_AUDIT_REQUIRED"] = "1"
            child_envs["xpra"] = xpra_env
        if home_browser_grant is not None and home_browser_artifacts is not None:
            commands["api"].extend(["--home-browser-artifact-root", home_browser_artifacts])
            child_envs["api"] = {
                **child_envs.get("api", env),
                "POTBOT_HOME_BROWSER_GRANT_PATH": home_browser_grant,
                "POTBOT_HOME_XPRA_TOKEN": xpra_token,
            }
        frontend_env = dict(env)
        frontend_env.update(frontend_bridge_environment(config, xpra_token))
        child_envs["frontend"] = frontend_env
    # Only the manager gets a signer; API/workers get the public roster. Never
    # place the private key in the common environment inherited by tool workers.
    for child_env in child_envs.values():
        for name in (*ENV_NAMES, *FRONTEND_OWNER_ENV):
            child_env.pop(name, None)
    if config.home_creator_native_config is not None and "frontend" in commands:
        from potbot.evaluation.routing_resources import ProbeDeferred
        from potbot.instance import runtime_home
        from potbot.models.frontend_owner_pin import FrontendPublication

        try:
            owner_root = runtime_home() / "frontend-owners"
            owner_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            publication = FrontendPublication.create(owner_root, lease.generation, commands)
            child_envs["frontend"] = {
                **child_envs.get("frontend", env),
                **publication.publisher(),
            }
            child_envs["api"] = {
                **child_envs.get("api", env),
                **publication.readers(),
            }
        except (DomainError, ProbeDeferred, ImportError, OSError, ValueError, TypeError):
            events.emit("service.home_native_frontend_proof_held")
    if managed_ports:
        from potbot.instance import runtime_home
        from potbot.models.owner_pin_registry import create_publication_epoch

        try:
            owner_root = runtime_home() / "placement-owners"
            owner_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            if (
                owner_root.resolve(strict=True) != owner_root
                or owner_root.is_symlink()
                or owner_root.is_junction()
            ):
                raise InvalidInputError("Invalid placement owner root")
            publication = create_publication_epoch(owner_root, managed_ports)
            for port in managed_ports:
                component = f"ollama-managed-{port}"
                child_envs[component] = {
                    **child_envs.get(component, env),
                    **publication.manager(port),
                }
            for component in ("api", "worker", "atomic-scheduler"):
                if component in commands:
                    child_envs[component] = {
                        **child_envs.get(component, env),
                        **publication.readers(),
                    }
        except (DomainError, ImportError, OSError, ValueError):
            events.emit("service.placement_owner_publication_held")
    threads: list[threading.Thread] = []
    xpra_stage = "wsl-preparing" if pending is not None else "starting"
    xpra_failures = 0
    xpra_started = 0.0
    xpra_blocked = False
    xpra_lock = threading.Lock()
    if xpra_token is not None:
        _write_xpra_status(home, config.workspace_id, xpra_stage, False)

    def watch(name: str, process: subprocess.Popen[str]) -> None:
        nonlocal xpra_stage
        assert process.stdout is not None
        for line in process.stdout:
            if name == "xpra" and line.startswith("POTBOT_CORE_STAGE="):
                stage = line.strip().removeprefix("POTBOT_CORE_STAGE=")
                if stage in _XPRA_STAGES:
                    with xpra_lock:
                        if children.get(name) is process:
                            xpra_stage = stage
            events.emit("service.console", source=name, line=line.rstrip("\n")[:8192])

    worker_blocked = False
    debugger_exit_reported = False
    try:
        while not stopped.is_set():
            if pending is not None and not pending.empty():
                succeeded, prepared = pending.get_nowait()
                pending = None
                lease.check_stop()
                if succeeded:
                    commands["xpra"] = list(prepared.command)
                    assert xpra_approval_key is not None
                    child_envs["xpra"] = {
                        **prepared.environment,
                        "POTBOT_XPRA_APPROVAL_KEY": xpra_approval_key,
                    }
                else:
                    xpra_stage = "wsl-preparation-failed"
                    xpra_blocked = True
                    events.emit(
                        "service.xpra_blocked",
                        reason=type(prepared).__name__,
                        recovery_required=True,
                    )
            for name, command in commands.items():
                previous = children.get(name)
                if name == "xpra" and xpra_blocked:
                    continue
                if name == "operator" and previous is not None:
                    # Never silently adopt a replacement operator epoch.
                    if previous.poll() is not None or (
                        operator_attachment is not None and not operator_attachment.healthy()
                    ):
                        raise CapabilityUnavailableError("Managed operator disappeared")
                    continue
                if name != "operator" and operator_attachment is not None:
                    operator_attachment.require_healthy()
                if name == "debugger" and previous is not None:
                    if previous.poll() is not None and not debugger_exit_reported:
                        debugger_exit_reported = True
                        events.emit("service.debugger_stopped", recovery_required=True)
                    continue
                if previous is not None and previous.poll() is None:
                    continue
                if name == "worker" and scoped_endpoint is not None:
                    if worker_blocked:
                        continue
                    from potbot.tools.worker_telemetry import qualify_scoped_worker

                    try:
                        qualify_scoped_worker(scoped_endpoint)
                    except (DomainError, OSError, ValueError) as error:
                        worker_blocked = True
                        events.emit("service.worker_blocked", reason=type(error).__name__)
                        continue
                    events.emit("service.worker_accounting_ready")
                if stopped.is_set():
                    break
                if name == "xpra":
                    if previous is not None:
                        xpra_failures += 1
                        with xpra_lock:
                            terminal = xpra_stage in _XPRA_STARTUP_FAILURES
                        if terminal or xpra_failures >= 3:
                            xpra_blocked = True
                            events.emit("service.xpra_blocked", recovery_required=True)
                            continue
                    with xpra_lock:
                        xpra_stage = "starting"
                    xpra_started = time.monotonic()
                if previous is not None:
                    events.emit("service.restart", component=name, return_code=previous.returncode)
                process = subprocess.Popen(
                    command,
                    cwd=project_root(),
                    env=child_envs.get(name, env),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                )
                children[name] = process
                thread = threading.Thread(target=watch, args=(name, process), daemon=True)
                thread.start()
                threads.append(thread)
                events.emit("service.started", component=name, pid=process.pid)
                if name == "operator":
                    assert operator_attachment is not None
                    # Admit no API/worker before the real operator attests.
                    for _ in range(80):
                        if process.poll() is not None or stopped.is_set():
                            break
                        if operator_attachment.healthy():
                            break
                        stopped.wait(0.1)
                    operator_attachment.require_healthy()
            if operator_attachment is not None:
                operator_attachment.require_healthy()
            if xpra_token is not None:
                xpra_process = children.get("xpra")
                ready = bool(
                    not xpra_blocked
                    and xpra_process is not None
                    and xpra_process.poll() is None
                    and _xpra_health(config.workspace_id, xpra_token)
                )
                with xpra_lock:
                    stage = xpra_stage
                if ready:
                    xpra_failures = 0
                # Report a whole-launch timeout without forcibly reaping an
                # operator that might own indeterminate workspace operations.
                timed_out = bool(
                    xpra_process is not None
                    and xpra_process.poll() is None
                    and time.monotonic() - xpra_started > 900
                )
                stage = _xpra_display_stage(
                    stage,
                    ready=ready,
                    blocked=xpra_blocked,
                    timed_out=timed_out,
                )
                _write_xpra_status(home, config.workspace_id, stage, ready)
            stopped.wait(0.5 if operator_attachment is not None else 5)
    finally:
        # Stop API and worker before asking the history owner to exit.
        for name, process in children.items():
            if name != "operator" and process.poll() is None:
                process.terminate()
        for name, process in children.items():
            if name == "operator":
                continue
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        operator_process = children.get("operator")
        if operator_process is not None and operator_process.poll() is None:
            operator_process.terminate()
            try:
                operator_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                # Indeterminate workspace leases block clean operator shutdown;
                # do not forcibly reap the owner and destroy recovery evidence.
                events.emit("service.operator_stop_blocked", recovery_required=True)
                # Keep the service lease until this owner really exits. A new
                # supervisor must not overlap an indeterminate operator epoch.
                operator_process.wait()
        if xpra_token is not None:
            _write_xpra_status(home, config.workspace_id, "stopped", False)
        events.emit("service.stopped")
        events.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot service", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    install_parser = commands.add_parser("install", help="provision the user service and start it")
    install_parser.add_argument("--workspace-id", required=True, type=UUID)
    install_parser.add_argument("--principal-id", required=True, type=UUID)
    install_parser.add_argument("--provider-policy", required=True, type=Path)
    install_parser.add_argument(
        "--operator-manifest",
        type=Path,
        default=None,
        help="opt into Linux/WSL2 managed operator startup",
    )
    install_parser.add_argument(
        "--scoped-worker-launcher",
        action="store_true",
        help="require the administrator-provisioned Linux TASKSTATS launcher for Cog workers",
    )
    install_parser.add_argument(
        "--native-cog-config", type=Path, help="administrator-owned native Cog worker profile"
    )
    install_parser.add_argument(
        "--remote-api-bridge-config",
        type=Path,
        help="Windows Home's explicitly pinned managed-WSL native API and remote Cog bridge",
    )
    install_parser.add_argument(
        "--debugger-forwarding", type=Path, help="administrator-owned debugger session registration"
    )
    install_parser.add_argument(
        "--inventory-profile", type=Path, help="workspace-bound bounded local inventory profile"
    )
    install_parser.add_argument(
        "--home-creator-native-config",
        type=Path,
        help="explicit Windows host native owner configuration, applies on startup",
    )
    install_parser.add_argument(
        "--home-creator-native-exclusive",
        action="store_true",
        help="defer this supervisor's competing Ollama helpers in the selected native profile layout",
    )
    install_parser.add_argument("--schema", default="potbot")
    install_parser.add_argument("--host", default="127.0.0.1")
    install_parser.add_argument("--port", type=int, default=8765)
    install_parser.add_argument("--allowed-origin", action="append", default=[])
    install_parser.add_argument(
        "--migrate", action="store_true", help="run migrations using stored admin DSN"
    )
    install_parser.add_argument("--no-start", action="store_true")
    install_parser.add_argument(
        "--download-embeddings",
        action="store_true",
        help="download and verify the pinned local Qwen embedding model",
    )
    install_parser.add_argument("--replace", action="store_true")
    install_parser.add_argument(
        "--log-content", action="store_true", help="opt in to sensitive prompt and response logging"
    )
    inventory = commands.add_parser(
        "inventory", help="select or disable the local inventory profile for the next service start"
    )
    inventory_choice = inventory.add_mutually_exclusive_group(required=True)
    inventory_choice.add_argument("--profile", type=Path)
    inventory_choice.add_argument("--disable", action="store_true")
    creator_native = commands.add_parser(
        "home-creator-native", help="select exact Windows owner profile for the next service start"
    )
    creator_choice = creator_native.add_mutually_exclusive_group(required=True)
    creator_choice.add_argument("--config", type=Path)
    creator_choice.add_argument("--disable", action="store_true")
    creator_native.add_argument(
        "--allow-qwen-dragon-memory-pressure",
        action="store_true",
        help="exact Dragon creator Qwen only: allow allocation attempt below conservative RAM/VRAM floors",
    )
    creator_native.add_argument(
        "--exclusive",
        action="store_true",
        help="defer this supervisor's managed Ollama helpers on next start (no other processes stopped)",
    )
    revalidation = commands.add_parser(
        "revalidation", help="configure the scoped revalidation worker"
    )
    revalidation.add_argument("setting", choices=("enable", "disable"))
    native_owner = commands.add_parser(
        "native-owner",
        help="opt in to the separately provisioned native owner broker on next startup",
    )
    native_owner.add_argument("setting", choices=("enable", "disable"))

    for command in ("start", "stop", "status", "uninstall", "run", "logs"):
        commands.add_parser(command)
    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            result = install(args)
        elif args.command == "run":
            return _supervise(ServiceConfig.load(config_path()))
        elif args.command == "inventory":
            from potbot import service_inventory

            config = ServiceConfig.load(config_path())
            host = "[" + config.host + "]" if ":" in config.host else config.host
            scope = (config.workspace_id, config.principal_id, f"http://{host}:{config.port}")
            selected = service_inventory.review(*scope, args.profile if not args.disable else None)
            result = service_inventory.apply(*scope, selected)
        elif args.command == "home-creator-native":
            config, expected = _configuration_snapshot()
            if config.credential_profile != credential_profile():
                raise InvalidInputError(
                    "Service credential profile does not match the running user."
                )
            target = None
            if args.disable and (args.exclusive or args.allow_qwen_dragon_memory_pressure):
                raise InvalidInputError(
                    "Exclusive layout requires a selected native configuration."
                )
            if not args.disable:
                from potbot.models.native_owner_session import NativeOwnerConfig

                target = str(args.config.resolve(strict=True))
                NativeOwnerConfig.read(Path(target))
            replacement = replace(
                config,
                home_creator_native_config=target,
                home_creator_native_exclusive=args.exclusive,
                home_creator_native_qwen_dragon_memory_pressure=args.allow_qwen_dragon_memory_pressure,
            )
            replacement.validate()
            changed = replacement != config
            if changed:
                _atomic_configuration(replacement, expected_sha256=expected)
            result = {
                "home_creator_native_configured": target is not None,
                "home_creator_native_exclusive": args.exclusive,
                "managed_ollama_helpers_deferred": args.exclusive,
                "qwen_dragon_memory_pressure_configured": args.allow_qwen_dragon_memory_pressure,
                "changed": changed,
                "applies_on_next_start": True,
            }
        elif args.command == "native-owner":
            config, expected = _configuration_snapshot()
            if config.credential_profile != credential_profile():
                raise InvalidInputError(
                    "Service credential profile does not match the running user."
                )
            enabled = args.setting == "enable"
            changed = config.native_owner_browser != enabled
            if changed:
                _atomic_configuration(
                    replace(config, native_owner_browser=enabled), expected_sha256=expected
                )
            result = {
                "native_owner_browser_configured": enabled,
                "changed": changed,
                "applies_on_next_start": True,
                "root_policy_required": enabled,
            }
        elif args.command == "revalidation":
            config, expected = _configuration_snapshot()
            if config.credential_profile != credential_profile():
                raise InvalidInputError(
                    "Service credential profile does not match the running user."
                )
            enabled = args.setting == "enable"
            changed = config.workflow_revalidation != enabled
            if changed:
                _atomic_configuration(
                    replace(config, workflow_revalidation=enabled), expected_sha256=expected
                )
            result = {
                "workflow_revalidation_configured": enabled,
                "changed": changed,
                "applies_on_next_start": True,
            }
        elif args.command == "uninstall":
            remove_manager()
            result = {
                "installed": False,
                "configuration_retained": True,
                "credentials_retained": True,
            }
        elif args.command in {"start", "stop"}:
            ServiceConfig.load(config_path())
            manager_action(args.command)
            result = {"action": args.command, "manager": _manager()}
        elif args.command == "logs":
            directory = service_home()
            for name in ("supervisor", "api", "worker", "frontend"):
                path = directory / (name + ".jsonl")
                if path.is_file():
                    with path.open(encoding="utf-8") as reader:
                        from collections import deque

                        for line in deque(reader, maxlen=20):
                            print(f"[{name}] {line}", end="")
            return 0
        else:
            configured = config_path().exists()
            result = {"configured": configured, "manager": _manager()}
            if configured:
                config = ServiceConfig.load(config_path())
                result["api_base_url"] = f"http://{config.host}:{config.port}/v1"
                result["workflow_revalidation_configured"] = config.workflow_revalidation
                result["native_owner_browser_configured"] = config.native_owner_browser
                result["home_rebenchmark_configured"] = (
                    service_home() / "rebenchmark.json"
                ).is_file()
                result["inventory_profile_configured"] = config.inventory_profile is not None
                try:
                    from urllib.request import urlopen

                    with urlopen(
                        f"http://{config.host}:{config.port}/health", timeout=2
                    ) as response:
                        result["running"] = response.status == 200
                except (OSError, ValueError):
                    result["running"] = False
        print(json.dumps({"schema_version": 1, "data": result}, sort_keys=True))
        return 0
    except (DomainError, OSError, ValueError) as error:
        code = error.code.value if isinstance(error, DomainError) else "service_unavailable"
        message = (
            str(error)
            if isinstance(error, DomainError)
            else "The service operation failed; inspect the local supervisor log."
        )
        print(
            json.dumps({"error": {"code": code, "message": message}}),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
