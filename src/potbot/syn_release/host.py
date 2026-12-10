"""Explicit native host provisioning. Windows owns one managed WSL2 distro.

No credential/identity is fabricated, imported or unlocked by Potbot. Native
keystore initialization/unlock is a separate private Syn terminal operation.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.tools.temporary import create_directory

DISTRO = "Potbot-SynOperator"
UBUNTU = "Ubuntu-24.04"
OPERATOR_USER = "synoperator"
PREREQUISITE_REVISION = 7
_NATIVE_STAGE = re.compile(r"^POTBOT_NATIVE_FAILED_STAGE=([a-z0-9-]+)$", re.MULTILINE)
_PENDING = "registration-pending"
_HOST_PHASES = {
    "windows-platform",
    "wsl-registration",
    "native-prerequisites",
    "native-keystore",
    "storage-migration",
}


class WslRestartRequired(CapabilityUnavailableError):
    """The Windows installer returned an explicit reboot result."""


@dataclass(frozen=True)
class WslRegistration:
    identifier: str
    location: Path
    version: int
    state: int = 1


def _registered_distro() -> WslRegistration | None:
    """Read the actual per-user registration, including its storage and identity."""
    winreg = import_module("winreg")

    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss"
        )
    except FileNotFoundError:
        return None
    matches = []
    with key:
        for index in range(winreg.QueryInfoKey(key)[0]):
            name = winreg.EnumKey(key, index)
            with winreg.OpenKey(key, name) as entry:
                try:
                    distro, _ = winreg.QueryValueEx(entry, "DistributionName")
                except FileNotFoundError:
                    continue
                if not isinstance(distro, str) or distro.casefold() != DISTRO.casefold():
                    continue
                location, _ = winreg.QueryValueEx(entry, "BasePath")
                version, _ = winreg.QueryValueEx(entry, "Version")
                state, _ = winreg.QueryValueEx(entry, "State")
                if (
                    not isinstance(location, str)
                    or not Path(location).is_absolute()
                    or type(version) is not int
                    or type(state) is not int
                ):
                    raise StateMismatchError("Managed WSL registration is invalid")
                matches.append(WslRegistration(UUID(name).hex, Path(location), version, state))
    if len(matches) > 1:
        raise StateMismatchError("Managed WSL registration is ambiguous")
    return next(iter(matches), None)


def is_windows() -> bool:
    return os.name == "nt"


# All executable shell text is fixed reviewed source; no model/user field is
# interpolated into root commands. Only this newly provisioned distro is used.
PROVISION_UBUNTU = r"""set -eu
stage="preflight"
native_stage() {
    stage="$1"
    printf "[Potbot host] %s\\n" "$stage" >&2
}
native_finish() {
    code=$?
    if [ "$code" -ne 0 ]; then
        printf "POTBOT_NATIVE_FAILED_STAGE=%s\\n" "$stage" >&2
    fi
    exit "$code"
}
trap native_finish 0
native_stage "preflight"
test "$(id -u)" = 0
. /etc/os-release
test "$ID" = ubuntu
test "$VERSION_ID" = 24.04
export DEBIAN_FRONTEND=noninteractive
workspace_group="$(getent group 69 | cut -d: -f1 || true)"
if [ -z "$workspace_group" ]; then
    if getent group potbot-workspace >/dev/null 2>&1; then
        echo "potbot-workspace exists with an unexpected GID" >&2
        exit 1
    fi
    groupadd --gid 69 potbot-workspace
    workspace_group=potbot-workspace
fi
test "$(getent group "$workspace_group" | cut -d: -f3)" = 69
if ! id synoperator >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash --gid "$workspace_group" synoperator
else
    usermod --gid "$workspace_group" synoperator
fi
test "$(id -u synoperator)" -ne 0
test "$(id -g synoperator)" = 69

native_stage "wsl-policy"
# This is a Potbot-owned distro. Its WSL policy is part of the mandatory
# sandbox boundary, not an optional administrator example.
test ! -L /etc/wsl.conf
wsl_config="$(mktemp /etc/.potbot-wsl.conf.XXXXXX)"
cat > "$wsl_config" <<'POTBOT_WSL_CONF'
[boot]
systemd=true

[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false

[user]
default=synoperator
POTBOT_WSL_CONF
chmod 0644 "$wsl_config"
chown root:root "$wsl_config"
wsl_config_changed=0
if [ ! -f /etc/wsl.conf ] || ! cmp -s "$wsl_config" /etc/wsl.conf; then
    install -o root -g root -m 0644 "$wsl_config" /etc/wsl.conf
    wsl_config_changed=1
fi
rm -f "$wsl_config"

native_stage "legacy-keyring"
# Windows retains operator custody. Keep its legacy host service disabled;
# restricted Syn Agents start their own private native credential daemon.
# Removing the binary would prevent those genuine Agent sessions from starting.
systemctl --global mask gnome-keyring-daemon.service gnome-keyring-daemon.socket >/dev/null 2>&1 || true
pkill -u synoperator -f "gnome-keyring-daemon" >/dev/null 2>&1 || true
pkill -u synoperator -f "gcr-prompter" >/dev/null 2>&1 || true

native_stage "packages"
apt-get update
apt-get install --yes --no-install-recommends ca-certificates python3.12 python3.12-venv python3.12-dev \
    dbus-user-session gnome-keyring build-essential libgmp-dev
native_stage "service-home"
install -d -m 0700 -o synoperator -g "$workspace_group" /home/synoperator/.local
install -d -m 0700 -o synoperator -g "$workspace_group" /home/synoperator/.local/share
install -d -m 0700 -o synoperator -g "$workspace_group" /home/synoperator/.local/share/potbot
command -v dbus-run-session >/dev/null
command -v gnome-keyring-daemon >/dev/null
loginctl enable-linger synoperator
native_stage "complete"
printf 'POTBOT_WSL_CONFIG_CHANGED=%s\n' "$wsl_config_changed"
printf 'syn-native-prerequisites-ready\n'
trap - 0
"""

_ACCOUNTING_PROBE = """
import gzip, json, os

required = ("CONFIG_TASKSTATS", "CONFIG_TASK_XACCT", "CONFIG_TASK_IO_ACCOUNTING")
try:
    with gzip.open("/proc/config.gz", "rt", encoding="utf-8") as config:
        text = config.read(2 * 1024 * 1024 + 1)
    if len(text) > 2 * 1024 * 1024:
        raise ValueError
except (OSError, ValueError):
    result = {"accounting": "unknown", "missing_options": []}
else:
    settings = set(text.splitlines())
    missing = [option for option in required if option + "=y" not in settings]
    result = {"accounting": "unsupported" if missing else "available", "missing_options": missing}
print(json.dumps({**result, "kernel": os.uname().release}))
"""


def _decode(raw: bytes) -> str:
    return raw.decode("utf-16-le" if b"\0" in raw else "utf-8", errors="replace").lstrip("\ufeff")


def _terminate_owned_distro(wsl: str) -> None:
    try:
        run_host([wsl, "--terminate", DISTRO], timeout=60)
        return
    except CapabilityUnavailableError:
        pass
    running = run_host([wsl, "--list", "--running", "--quiet"], timeout=30)
    names = {line.strip().casefold() for line in running.splitlines() if line.strip()}
    if DISTRO.casefold() in names:
        raise CapabilityUnavailableError(
            "Managed WSL policy restart could not stop the owned distribution"
        )


def windows_environment() -> dict[str, str]:
    names = (
        "SystemRoot",
        "WINDIR",
        "SystemDrive",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "TEMP",
        "TMP",
    )
    environment = {name: os.environ[name] for name in names if name in os.environ}
    environment["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    return environment


def run_host(argv: list[str], *, timeout: int = 30) -> str:
    # Output goes to a bounded caller-controlled process, never a hidden shell.
    # Provisioning has a fixed wall-clock cap and cannot unregister a distro.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
            creationflags=flags,
            env=windows_environment() if os.name == "nt" else None,
        )
    except subprocess.TimeoutExpired:
        raise CapabilityUnavailableError(
            "Native host setup timed out; rerun host-setup to check the retained state"
        ) from None
    if len(result.stdout) + len(result.stderr) > 4 * 1024 * 1024:
        raise StateMismatchError("Native setup diagnostics exceeded their bound")
    # Accept Win32 reboot results and their HRESULT forms without parsing
    # localized WSL output. A successful process may also print reboot advice.
    if argv[1:2] == ["--install"] and result.returncode & 0xFFFFFFFF in {
        1641,
        3010,
        0x80070669,
        0x80070BC2,
    }:
        raise WslRestartRequired(
            "Windows reported a restart is required; restart, then rerun host-setup."
        )
    if result.returncode != 0:
        stderr = _decode(result.stderr)
        stages = _NATIVE_STAGE.findall(stderr)
        if stages:
            raise CapabilityUnavailableError(
                f"Managed WSL native prerequisites failed during {stages[-1]}"
            )
        raise CapabilityUnavailableError(
            "Native host setup needs local administrator/restart or package-manager attention"
        )
    return _decode(result.stdout)


_STORAGE_PROFILE = "potbot.syn-wsl-storage/1"
_MOVE_PROFILE = "potbot.syn-wsl-storage-move/1"


def _storage_path(value: object) -> Path:
    if not isinstance(value, str) or not value or "\0" in value:
        raise StateMismatchError("Managed WSL storage needs an explicit local path")
    path = Path(value)
    if (
        not path.is_absolute()
        or value.startswith(("\\\\", "//"))
        or path.is_symlink()
        or path.resolve() != path
    ):
        raise StateMismatchError("Managed WSL storage cannot use redirected or network paths")
    if os.name == "nt":
        library = import_module("ctypes")
        function = library.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        function.argtypes = [library.c_wchar_p]
        function.restype = library.c_uint
        if function(path.anchor) != 3:
            raise StateMismatchError("Managed WSL storage requires a fixed local volume")
        for parent in (path, *path.parents):
            if parent.exists() and getattr(parent.stat(), "st_file_attributes", 0) & 0x4C00:
                raise StateMismatchError(
                    "Managed WSL storage cannot be redirected, compressed or encrypted"
                )
    return path


def _pin(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _selected_storage(receipt: Path, default: Path) -> Path:
    if not receipt.exists() and not receipt.is_symlink():
        return default
    if receipt.is_symlink() or receipt.resolve() != receipt:
        raise StateMismatchError("Managed WSL ownership receipt requires a local file")
    record = json.loads(receipt.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise StateMismatchError("Managed WSL ownership receipt is invalid")
    return _storage_selection(record, default)


def _storage_selection(record: dict[str, Any], default: Path) -> Path:
    selected = record.get("storage")
    if selected is None:
        return default
    if (
        not isinstance(selected, dict)
        or set(selected)
        != {
            "profile",
            "location",
            "registration_id",
            "source_location",
            "source_receipt_sha256",
            "vhdx_sha256",
            "vhdx_bytes",
        }
        or selected.get("profile") != _STORAGE_PROFILE
        or not isinstance(selected.get("registration_id"), str)
        or re.fullmatch(r"[0-9a-f]{32}", selected["registration_id"]) is None
        or selected["registration_id"] != record.get("registration_id")
        or not _pin(selected.get("source_receipt_sha256"))
        or not _pin(selected.get("vhdx_sha256"))
        or type(selected.get("vhdx_bytes")) is not int
        or not 0 < selected["vhdx_bytes"] < 2**63
    ):
        raise StateMismatchError("Managed WSL storage selection is invalid")
    location = _storage_path(selected["location"])
    previous = _storage_path(selected["source_location"])
    if not location.is_dir() or location == previous or record.get("location") != str(location):
        raise StateMismatchError("Managed WSL storage selection differs from its receipt")
    return location


def _storage_move(record: dict[str, Any]) -> dict[str, Any]:
    move = record.get("storage_move")
    if (
        record.get("state") != "installing"
        or record.get("setup_phase") != "storage-migration"
        or not isinstance(move, dict)
        or set(move)
        != {"profile", "source", "destination", "registration_id", "source_receipt_sha256"}
        or move.get("profile") != _MOVE_PROFILE
        or not isinstance(move.get("registration_id"), str)
        or re.fullmatch(r"[0-9a-f]{32}", move["registration_id"]) is None
        or move["registration_id"] != record.get("registration_id")
        or not _pin(move.get("source_receipt_sha256"))
    ):
        raise StateMismatchError("Managed WSL storage migration checkpoint is invalid")
    source, destination = _storage_path(move["source"]), _storage_path(move["destination"])
    if (
        str(source) != record.get("location")
        or source == destination
        or source.is_relative_to(destination)
        or destination.is_relative_to(source)
    ):
        raise StateMismatchError("Managed WSL storage migration paths overlap or changed")
    return move


def _verified_vhd(path: Path, expected: str, size: int) -> None:
    if not _pin(expected) or type(size) is not int or not 0 < size < 2**63:
        raise StateMismatchError("Storage retention needs the complete offline disk hash and size")
    if path.is_symlink() or path.resolve() != path:
        raise StateMismatchError("Relocated WSL disk cannot be redirected")
    before = path.stat()
    identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    if not stat.S_ISREG(before.st_mode) or before.st_size != size:
        raise StateMismatchError("Relocated WSL disk has a different type or size")
    with path.open("rb") as reader:
        opened = os.fstat(reader.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != identity:
            raise StateMismatchError("Relocated WSL disk changed before verification")
        actual = hashlib.file_digest(reader, "sha256").hexdigest()
        after = os.fstat(reader.fileno())
    current = path.stat()
    if (
        actual != expected
        or (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != identity
        or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != identity
    ):
        raise StateMismatchError("Relocated WSL disk changed or failed complete verification")


class WslOperatorHost:
    def __init__(self, root: Path | None = None):
        if not is_windows():
            raise CapabilityUnavailableError("Managed WSL setup is a Windows host operation")
        self.root = root or Path(os.environ["LOCALAPPDATA"]) / "Potbot" / "SynOperator"
        if (
            not self.root.is_absolute()
            or self.root.is_symlink()
            or self.root.resolve() != self.root
        ):
            raise StateMismatchError("Managed WSL storage requires a fixed local operator path")
        self.wsl = str(Path(os.environ["SystemRoot"]) / "System32/wsl.exe")
        self.receipt = self.root / "host.json"
        self.location = _selected_storage(self.receipt, self.root / "distro")

    @contextmanager
    def _setup_lock(self) -> Iterator[None]:
        path = self.root / ".setup.lock"
        if path.is_symlink() or path.resolve() != path:
            raise StateMismatchError("Managed WSL setup lock requires a local file")
        with path.open("a+b") as lock:
            lock.seek(0)
            try:
                if os.name == "nt":
                    windows_lock = import_module("msvcrt")
                    windows_lock.locking(lock.fileno(), windows_lock.LK_NBLCK, 1)
                else:
                    posix_lock = import_module("fcntl")
                    posix_lock.flock(lock.fileno(), posix_lock.LOCK_EX | posix_lock.LOCK_NB)
            except OSError:
                raise StateMismatchError("Another managed WSL setup is in progress") from None
            yield

    def _read_receipt(self) -> dict[str, Any]:
        if self.receipt.is_symlink() or self.receipt.resolve() != self.receipt:
            raise StateMismatchError("Managed WSL ownership receipt requires a local file")
        record = json.loads(self.receipt.read_text(encoding="utf-8"))
        if (
            not isinstance(record, dict)
            or record.get("profile") != "potbot.syn-wsl-host/1"
            or record.get("distro") != DISTRO
            or record.get("distribution") != UBUNTU
            or record.get("location") != str(self.location)
            or _storage_selection(record, self.root / "distro") != self.location
        ):
            raise StateMismatchError("Managed WSL ownership receipt is invalid")
        if (
            record.get("state") not in (_PENDING, "installing", "ready")
            or record.get("user") != OPERATOR_USER
        ):
            raise StateMismatchError("Managed WSL lifecycle/owner is invalid")
        phase = record.get("setup_phase")
        pending = record.get("pending_controller_sha256")
        if (
            (phase is not None and (not isinstance(phase, str) or phase not in _HOST_PHASES))
            or type(record.get("restart_required", False)) is not bool
            or (
                pending is not None
                and (not isinstance(pending, str) or re.fullmatch(r"[0-9a-f]{64}", pending) is None)
            )
        ):
            raise StateMismatchError("Managed WSL setup checkpoint is invalid")
        if phase == "storage-migration":
            _storage_move(record)
        elif "storage_move" in record:
            raise StateMismatchError("Storage migration is outside its lifecycle phase")
        return record

    def _write_receipt(self, record: dict[str, Any]) -> None:
        temporary = self.root / (uuid4().hex + ".json")
        try:
            with temporary.open("x", encoding="utf-8") as output:
                output.write(json.dumps(record, sort_keys=True) + "\n")
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(self.receipt)
        finally:
            temporary.unlink(missing_ok=True)

    def _require_registration(
        self, registration: WslRegistration | None, record: dict[str, Any]
    ) -> WslRegistration:
        if registration is None:
            raise StateMismatchError("Registered operator distro is missing; no silent replacement")
        if (
            registration.location.resolve() != self.location
            or self.location.resolve() != self.location
            or record.get("registration_id", registration.identifier) != registration.identifier
        ):
            raise StateMismatchError("Managed WSL registration differs from the ownership receipt")
        if registration.version != 2:
            raise StateMismatchError("Managed operator requires a WSL2 registration")
        if registration.state != 1:
            raise CapabilityUnavailableError(
                "Managed WSL registration is not settled; retry host-setup"
            )
        return registration

    @contextmanager
    def _setup_session(self) -> Iterator[None]:
        create_directory(self.root)
        with self._setup_lock():
            yield

    def prepare_storage_move(
        self, destination: Path, *, expected_receipt_sha256: str
    ) -> dict[str, Any]:
        """Fence new dispatch before an operator-owned offline move; move no data."""
        destination = _storage_path(str(destination))
        with self._setup_session():
            record = self._read_receipt()
            if record.get("setup_phase") == "storage-migration":
                move = _storage_move(record)
                if move["source_receipt_sha256"] != expected_receipt_sha256 or move[
                    "destination"
                ] != str(destination):
                    raise StateMismatchError("A different storage migration is already pending")
                return dict(move)
            raw = self.receipt.read_bytes()
            if (
                not _pin(expected_receipt_sha256)
                or hashlib.sha256(raw).hexdigest() != expected_receipt_sha256
                or json.loads(raw) != record
            ):
                raise StateMismatchError("Managed WSL ownership changed; review it before moving")
            self._require_registration(_registered_distro(), record)
            if (
                record["state"] != "ready"
                or record.get("setup_phase") is not None
                or record.get("pending_controller_sha256") is not None
                or record.get("restart_required", False)
            ):
                raise StateMismatchError(
                    "Only a settled managed WSL host can enter storage maintenance"
                )
            if (
                destination.exists()
                or destination.is_symlink()
                or not destination.parent.is_dir()
                or destination.is_relative_to(self.root)
                or self.root.is_relative_to(destination)
            ):
                raise StateMismatchError(
                    "Storage move needs a new destination outside operator custody"
                )
            move = {
                "profile": _MOVE_PROFILE,
                "source": str(self.location),
                "destination": str(destination),
                "registration_id": record["registration_id"],
                "source_receipt_sha256": expected_receipt_sha256,
            }
            pending = {
                **record,
                "state": "installing",
                "setup_phase": "storage-migration",
                "storage_move": move,
            }
            _storage_move(pending)
            self._write_receipt(pending)
            return dict(move)

    def retain_storage_move(
        self, *, expected_receipt_sha256: str, vhdx_sha256: str, vhdx_bytes: int
    ) -> dict[str, Any]:
        """Retain only a stopped, byte-verified move of the same registered distro.

        The caller owns quiescence, protected destination ACLs, native --move and
        rollback. This method never stops, imports, unregisters or creates it.
        """
        with self._setup_session():
            record = self._read_receipt()
            move = _storage_move(record)
            if move["source_receipt_sha256"] != expected_receipt_sha256:
                raise StateMismatchError("Storage migration source receipt changed")
            destination = _storage_path(move["destination"])
            registration = _registered_distro()
            if (
                registration is None
                or registration.identifier != move["registration_id"]
                or registration.location.resolve() != destination
                or registration.version != 2
                or registration.state != 1
            ):
                raise StateMismatchError(
                    "Relocated WSL registration differs from its retained owner"
                )

            def stopped() -> None:
                running = run_host([self.wsl, "--list", "--running", "--quiet"])
                if DISTRO.casefold() in {line.strip().casefold() for line in running.splitlines()}:
                    raise StateMismatchError(
                        "Stop the owned distro before verifying its storage move"
                    )

            stopped()
            _verified_vhd(destination / "ext4.vhdx", vhdx_sha256, vhdx_bytes)
            stopped()
            selected = {
                "profile": _STORAGE_PROFILE,
                "location": str(destination),
                "registration_id": registration.identifier,
                "source_location": str(self.location),
                "source_receipt_sha256": expected_receipt_sha256,
                "vhdx_sha256": vhdx_sha256,
                "vhdx_bytes": vhdx_bytes,
            }
            ready = {
                key: value
                for key, value in record.items()
                if key not in {"setup_phase", "storage_move"}
            }
            ready.update(state="ready", location=str(destination), storage=selected)
            self._write_receipt(ready)
            self.location = destination
            self._require_registration(registration, ready)
            return ready

    def cancel_storage_move(self, *, expected_receipt_sha256: str) -> dict[str, Any]:
        """Remove the fence only while the original registered storage still exists."""
        with self._setup_session():
            record = self._read_receipt()
            move = _storage_move(record)
            if move["source_receipt_sha256"] != expected_receipt_sha256:
                raise StateMismatchError("Storage migration source receipt changed")
            self._require_registration(_registered_distro(), record)
            if not (self.location / "ext4.vhdx").is_file():
                raise StateMismatchError("Original WSL disk is unavailable; reconcile the move")
            ready = {
                key: value
                for key, value in record.items()
                if key not in {"setup_phase", "storage_move"}
            }
            ready["state"] = "ready"
            self._write_receipt(ready)
            return ready

    def setup(self) -> dict[str, Any]:
        with self._setup_session():
            return self._setup()

    def _checkpoint(self, record: dict[str, Any], phase: str, **fields: Any) -> dict[str, Any]:
        updated = {**record, **fields, "setup_phase": phase}
        updated.pop("restart_required", None)
        if updated != record:
            self._write_receipt(updated)
        return updated

    def _install(self, args: list[str], record: dict[str, Any]) -> None:
        try:
            run_host([self.wsl, "--install", *args], timeout=1800)
        except WslRestartRequired:
            self._write_receipt({**record, "restart_required": True})
            raise

    def _setup(
        self, *, controller_sha256: str | None = None, replace_pending: bool = False
    ) -> dict[str, Any]:
        registration = _registered_distro()
        if self.receipt.exists() or self.receipt.is_symlink():
            record = self._read_receipt()
        else:
            if registration is not None:
                raise StateMismatchError("Existing named WSL distro has no ownership receipt")
            record = {
                "profile": "potbot.syn-wsl-host/1",
                "installation_id": uuid4().hex,
                "distro": DISTRO,
                "distribution": UBUNTU,
                "user": OPERATOR_USER,
                "state": _PENDING,
                "location": str(self.location),
            }
            self._write_receipt(record)
        if record.get("setup_phase") == "storage-migration":
            raise CapabilityUnavailableError(
                "Complete or cancel the owned storage migration before host-setup"
            )
        pending = record.get("pending_controller_sha256")
        if controller_sha256 is not None:
            if pending is not None and pending != controller_sha256 and not replace_pending:
                raise StateMismatchError(
                    "Resume with the pending controller digest or explicitly replace the pending selection"
                )
            selected = record.get("controller")
            selected_sha256 = selected.get("wheel_sha256") if isinstance(selected, dict) else None
            if pending != controller_sha256 and (
                pending is not None or selected_sha256 != controller_sha256
            ):
                record = {**record, "pending_controller_sha256": controller_sha256}
                self._write_receipt(record)
        if registration is None and record["state"] == _PENDING and "registration_id" not in record:
            if self.location.exists() or self.location.is_symlink():
                raise StateMismatchError("Unregistered managed WSL storage needs reconciliation")
            try:
                versions = run_host([self.wsl, "--version"])
            except CapabilityUnavailableError:
                versions = ""
            if not re.search(r"\b\d+\.\d+\.\d+(?:\.\d+)?\s*$", versions, re.MULTILINE):
                record = self._checkpoint(record, "windows-platform")
                self._install(["--no-distribution", "--web-download"], record)
                raise CapabilityUnavailableError(
                    "WSL platform setup ran. Complete any requested Windows restart, "
                    "then rerun host-setup."
                )
            record = self._checkpoint(record, "wsl-registration")
            self._install(
                [
                    "--distribution",
                    UBUNTU,
                    "--name",
                    DISTRO,
                    "--location",
                    str(self.location),
                    "--version",
                    "2",
                    "--no-launch",
                    "--web-download",
                ],
                record,
            )
            registration = _registered_distro()
            if registration is None:
                raise CapabilityUnavailableError(
                    "WSL has not registered the operator distro. Complete any requested "
                    "Windows restart, then rerun host-setup."
                )
        registration = self._require_registration(registration, record)
        prerequisites_complete = (
            record.get("prerequisite_revision") == PREREQUISITE_REVISION
            and record["state"] == "ready"
        )
        if not prerequisites_complete:
            record = self._checkpoint(
                record,
                "native-prerequisites",
                state="installing",
                registration_id=registration.identifier,
            )
            confirmation = run_host(
                [
                    self.wsl,
                    "--distribution",
                    DISTRO,
                    "--user",
                    "root",
                    "--cd",
                    "/",
                    "--exec",
                    "/bin/sh",
                    "-c",
                    PROVISION_UBUNTU,
                ],
                timeout=1200,
            )
            lines = confirmation.splitlines()
            if lines[-1:] != ["syn-native-prerequisites-ready"]:
                raise CapabilityUnavailableError("Native prerequisites did not confirm completion")
            config_markers = [
                line for line in lines if line.startswith("POTBOT_WSL_CONFIG_CHANGED=")
            ]
            if config_markers not in (
                ["POTBOT_WSL_CONFIG_CHANGED=0"],
                ["POTBOT_WSL_CONFIG_CHANGED=1"],
            ):
                raise CapabilityUnavailableError(
                    "Managed WSL policy did not confirm its migration state"
                )
            if config_markers == ["POTBOT_WSL_CONFIG_CHANGED=1"]:
                _terminate_owned_distro(self.wsl)
            record = self._checkpoint(
                record,
                "native-prerequisites",
                prerequisite_revision=PREREQUISITE_REVISION,
            )
        ready = {
            **record,
            "state": "ready",
            "registration_id": registration.identifier,
            "prerequisite_revision": PREREQUISITE_REVISION,
            "custody": "windows-dpapi-host",
            "keystore_unlocked": False,
            "operator_identity_created": False,
        }
        ready.pop("setup_phase", None)
        ready.pop("restart_required", None)
        if ready != record:
            self._write_receipt(ready)
        return ready

    def command(self, executable: str, arguments: list[str]) -> list[str]:
        if not executable.startswith("/") or "\0" in executable:
            raise StateMismatchError("WSL dispatch requires an absolute native executable")
        record = self._read_receipt()
        if record["state"] != "ready":
            raise StateMismatchError("Managed WSL host is not ready")
        self._require_registration(_registered_distro(), record)
        return [
            self.wsl,
            "--distribution",
            DISTRO,
            "--user",
            OPERATOR_USER,
            "--cd",
            "/",
            "--exec",
            executable,
            *arguments,
        ]

    def status(self) -> dict[str, Any]:
        """Report prerequisites without creating a controller or authorizing workers."""
        result: dict[str, Any] = {
            "profile": "potbot.syn-wsl-status/1",
            "host_state": "absent",
            "worker_qualification": "required",
        }
        if not (self.receipt.exists() or self.receipt.is_symlink()):
            if _registered_distro() is not None:
                raise StateMismatchError("Existing named WSL distro has no ownership receipt")
            return result
        record = self._read_receipt()
        result["host_state"] = record["state"]
        if phase := record.get("setup_phase"):
            result["setup_phase"] = phase
        if record.get("restart_required"):
            result["restart_required"] = True
        if pending := record.get("pending_controller_sha256"):
            result["pending_controller_sha256"] = pending
            if record["state"] == "ready":
                result["setup_phase"] = "controller-install"
        if isinstance(selected := record.get("controller"), dict):
            result["controller_sha256"] = selected.get("wheel_sha256")
        if record["state"] == "ready":
            output = run_host(
                self.command("/usr/bin/python3.12", ["-I", "-B", "-c", _ACCOUNTING_PROBE])
            )
            result["worker_prerequisites"] = json.loads(output)
        return result


def native_host_setup() -> dict[str, Any]:
    if platform.system() == "Windows":
        return WslOperatorHost().setup()
    if platform.system() == "Darwin":
        return {
            "profile": "potbot.syn-native-host/1",
            "host": "macos",
            "custody": "macos-keychain",
            "keystore_unlocked": False,
            "operator_identity_created": False,
        }
    if platform.system() == "Linux":
        # Native desktop Linux reuses its own user/session. Administrative
        # package installation is explicit; this fixed route targets apt hosts.
        argv = [
            "/usr/bin/apt-get",
            "install",
            "--yes",
            "gnome-keyring",
            "dbus-user-session",
            "libsecret-tools",
            "build-essential",
            "libgmp-dev",
            "python3-dev",
        ]
        if os.getuid() != 0:
            argv = ["/usr/bin/sudo", *argv]
        result = subprocess.run(argv, check=False)
        if result.returncode:
            raise CapabilityUnavailableError("Native credential-service package setup failed")
        return {
            "profile": "potbot.syn-native-host/1",
            "host": "linux",
            "custody": "linux-secret-service",
            "keystore_unlocked": False,
            "operator_identity_created": False,
        }
    raise CapabilityUnavailableError("No qualified operator host profile")
