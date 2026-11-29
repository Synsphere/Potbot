"""Root-installed native services; no implicit custody unlock or identity creation.

The same bounded standard-library program can be sent over pinned SSH. Remote
requests can only start already installed, byte-matching units for their exact
Prepare receipt. Installing configuration is a separate local Root operation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

PROFILE = "potbot.native-remote-services/1"
ROOT = Path("/etc/potbot/native-remote")
UNITS = Path("/etc/systemd/system")


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def identifier(value: Any) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value or not UUID(value).int:
        raise ValueError("invalid_native_service_identity")
    return value


def digest(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid_native_service_pin")
    return value


def path(value: Any) -> Path:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"/[A-Za-z0-9_./-]{1,230}", value)
        or str(Path(value)) != value
        or ".." in Path(value).parts
    ):
        raise ValueError("invalid_native_service_path")
    return Path(value)


def protected(selected: Path, *, maximum: int = 65536) -> bytes:
    if not selected.is_absolute() or selected.resolve(strict=True) != selected:
        raise ValueError("native_service_file_redirected")
    for parent in selected.parents:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("native_service_parent_writable")
    fd = os.open(selected, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_mode & 0o022
            or before.st_nlink != 1
            or not 0 < before.st_size <= maximum
        ):
            raise ValueError("native_service_file_not_protected")
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
        names = (
            "st_dev",
            "st_ino",
            "st_uid",
            "st_gid",
            "st_mode",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if len(raw) > maximum or any(getattr(before, n) != getattr(after, n) for n in names):
            raise ValueError("native_service_file_changed")
        current = selected.lstat()
        if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError("native_service_file_replaced")
        return raw


def parse(value: Any) -> dict[str, Any]:
    fields = {
        "profile",
        "node_id",
        "workspace_id",
        "prepare_receipt_sha256",
        "manifest_sha256",
        "environment_sha256",
        "account",
        "uid",
        "gid",
        "home",
        "identity_root",
        "credential_data_root",
        "syn_python",
        "runner_python",
        "relay_config",
        "runner_profile",
    }
    if type(value) is dict and "gui" in value:
        fields.add("gui")
    if type(value) is not dict or set(value) != fields or value["profile"] != PROFILE:
        raise ValueError("invalid_native_service_profile")
    for key in ("node_id", "workspace_id"):
        identifier(value[key])
    for key in ("prepare_receipt_sha256", "manifest_sha256", "environment_sha256"):
        digest(value[key])
    if not isinstance(value["account"], str) or not re.fullmatch(
        r"potbot-[a-z0-9-]{1,24}", value["account"]
    ):
        raise ValueError("invalid_native_service_account")
    if any(type(value[key]) is not int or not 0 < value[key] < 2**31 for key in ("uid", "gid")):
        raise ValueError("invalid_native_service_owner")
    for key in (
        "home",
        "identity_root",
        "credential_data_root",
        "syn_python",
        "runner_python",
        "relay_config",
        "runner_profile",
    ):
        path(value[key])
    if (
        not path(value["identity_root"]).is_relative_to(path(value["home"]))
        or not path(value["credential_data_root"]).is_relative_to(path(value["home"]))
        or path(value["credential_data_root"]).is_relative_to(path(value["identity_root"]))
        or path(value["identity_root"]).is_relative_to(path(value["credential_data_root"]))
    ):
        raise ValueError("native_identity_outside_service_home")
    if value.get("gui") is not None:
        gui = value["gui"]
        if (
            type(gui) is not dict
            or set(gui) != {"profile", "sha256", "account", "uid", "gid", "home", "workspace_gid"}
            or gui["account"] != "potbot-g-" + UUID(value["workspace_id"]).hex[:16]
            or any(
                type(gui[key]) is not int or not 0 < gui[key] < 2**31
                for key in ("uid", "gid", "workspace_gid")
            )
            or gui["uid"] == value["uid"]
            or gui["gid"] in {value["gid"], gui["workspace_gid"]}
        ):
            raise ValueError("invalid_native_gui_service")
        path(gui["profile"])
        path(gui["home"])
        digest(gui["sha256"])
    return dict(value)


def load(selected: Path, expected: str) -> dict[str, Any]:
    raw = protected(selected)
    if hashlib.sha256(raw).hexdigest() != digest(expected):
        raise ValueError("native_service_profile_pin_changed")
    value = parse(json.loads(raw))
    if raw != canonical(value) or selected != ROOT / (value["node_id"] + ".json"):
        raise ValueError("native_service_profile_binding_changed")
    return value


def quote(value: str) -> str:
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid_native_service_argument")
    return '"' + value.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"') + '"'


def command(argv: list[str]) -> str:
    return " ".join(quote(value) for value in argv)


def units(value: Any) -> dict[str, bytes]:
    value = parse(value)
    suffix = UUID(value["node_id"]).hex[:16]
    prefix = "potbot-nr-" + suffix
    bus, custody, leaf, relay, runner = (
        prefix + "-" + kind + ".service" for kind in ("bus", "custody", "leaf", "relay", "runner")
    )
    bus_runtime, key_runtime, relay_runtime = ("pn" + suffix + kind for kind in ("b", "k", "r"))
    config = str(path(value["identity_root"]) / "agent.json")
    syn = [value["syn_python"], "-I", "-B", "-m", "syn.native_host"]
    environment = {
        "XDG_DATA_HOME": value["credential_data_root"],
        "HOME": value["home"],
        "PATH": "/usr/bin:/bin",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/" + bus_runtime + "/bus",
        "XDG_RUNTIME_DIR": "/run/" + key_runtime,
    }
    common = (
        "UMask=0077\nNoNewPrivileges=yes\nKillMode=control-group\nTimeoutStopSec=20\nRestart=no\n"
    )
    user = (
        "CapabilityBoundingSet=\nUser="
        + value["account"]
        + "\nGroup="
        + str(value["gid"])
        + "\n"
        + "".join("Environment=" + quote(k + "=" + v) + "\n" for k, v in environment.items())
    )

    def unit(description: str, body: str, dependencies: tuple[str, ...] = ()) -> bytes:
        deps = " ".join(dependencies)
        return (
            "[Unit]\nDescription=Potbot native remote "
            + description
            + "\n"
            + ("Requires=" + deps + "\nAfter=" + deps + "\nBindsTo=" + deps + "\n" if deps else "")
            + "[Service]\nType=simple\n"
            + common
            + body
        ).encode()

    selected = {
        bus: unit(
            "private credential bus",
            user
            + "RuntimeDirectory="
            + bus_runtime
            + "\nRuntimeDirectoryMode=0700\nExecStart="
            + command(
                [
                    "/usr/bin/dbus-daemon",
                    "--session",
                    "--nofork",
                    "--nopidfile",
                    "--address=unix:path=/run/" + bus_runtime + "/bus",
                ]
            )
            + "\n",
        ),
        custody: unit(
            "locked private custody",
            user
            + "RuntimeDirectory="
            + key_runtime
            + "\nRuntimeDirectoryMode=0700\nExecStartPre=+"
            + command(
                [
                    value["syn_python"],
                    "-I",
                    "-B",
                    "-m",
                    "syn.native_host",
                    "write-scope",
                    "--config",
                    config,
                ]
            )
            + "\nExecStart="
            + command([*syn, "custody", "--config", config])
            + "\n",
            (bus,),
        ),
        leaf: unit(
            "retained native Syn leaf",
            user + "ExecStart=" + command([*syn, "serve", "--config", config]) + "\n",
            (custody,),
        ),
        relay: unit(
            "authenticated native relay",
            "User=root\nCapabilityBoundingSet=CAP_DAC_OVERRIDE\nRuntimeDirectory="
            + relay_runtime
            + "\nRuntimeDirectoryMode=0700\nExecStart="
            + command(
                [
                    value["syn_python"],
                    "-I",
                    "-B",
                    "-m",
                    "syn.native_host.relay",
                    "--config",
                    value["relay_config"],
                    "--status-socket",
                    "/run/" + relay_runtime + "/relay.sock",
                ]
            )
            + "\n",
            (leaf,),
        ),
        runner: unit(
            "native workspace controller",
            "User=root\nCapabilityBoundingSet=CAP_DAC_OVERRIDE\nExecStart="
            + command(
                [
                    value["runner_python"],
                    "-I",
                    "-B",
                    "-m",
                    "potbot",
                    "remote-workspace",
                    "run-native",
                    "--profile",
                    value["runner_profile"],
                ]
            )
            + "\n",
            (relay,),
        ),
    }
    if value.get("gui") is not None:
        gui = value["gui"]
        name = prefix + "-gui.service"
        selected[name] = unit(
            "private application display",
            "CapabilityBoundingSet=\nUser="
            + gui["account"]
            + "\nGroup="
            + str(gui["gid"])
            + "\n"
            + "Environment="
            + quote("HOME=" + gui["home"])
            + "\n"
            + "Environment="
            + quote("PATH=/usr/bin:/bin")
            + "\nExecStart="
            + command(
                [
                    value["runner_python"],
                    "-I",
                    "-B",
                    "-m",
                    "potbot",
                    "remote-workspace",
                    "run-gui",
                    "--profile",
                    gui["profile"],
                    "--profile-sha256",
                    gui["sha256"],
                ]
            )
            + "\n",
        )
        raw = selected[runner].decode()
        raw = raw.replace(
            "[Service]",
            "Requires=" + name + "\nAfter=" + name + "\nBindsTo=" + name + "\n[Service]",
        )
        raw = raw.replace(
            "CapabilityBoundingSet=CAP_DAC_OVERRIDE\n",
            "CapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_CHOWN\n",
        )
        selected[runner] = raw.encode()
    return selected


def checked_installation(value: dict[str, Any]) -> None:
    import pwd

    account = pwd.getpwnam(value["account"])
    if (account.pw_uid, account.pw_gid, account.pw_dir) != (
        value["uid"],
        value["gid"],
        value["home"],
    ):
        raise ValueError("native_service_account_changed")
    directory = path(value["identity_root"])
    info = directory.stat()
    if directory.resolve() != directory or info.st_uid != value["uid"] or info.st_mode & 0o077:
        raise ValueError("native_service_identity_directory_changed")
    policy_path = directory.parent / (directory.name + ".native-host.json")
    policy = json.loads(protected(policy_path, maximum=4096))
    if (
        policy["profile"] != "syn.native-host-policy/1"
        or policy["node_id"] != value["node_id"]
        or policy["workspace_id"] != value["workspace_id"]
        or policy["owner_uid"] != value["uid"]
        or policy["execution_profile"] != "base_os"
    ):
        raise ValueError("native_service_scope_policy_changed")
    for key in ("syn_python", "runner_python"):
        executable = path(value[key])
        # A standard Root-owned venv may link its interpreter to /usr/bin.
        for selected in (executable, executable.resolve(strict=True)):
            for parent in selected.parents:
                info = parent.stat()
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise ValueError("native_service_interpreter_parent_writable")
            info = selected.lstat()
            if info.st_uid != 0 or (
                not stat.S_ISLNK(info.st_mode)
                and (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022)
            ):
                raise ValueError("native_service_interpreter_not_protected")
    target = json.loads(protected(path(value["runner_profile"])))
    if (
        target.get("profile") != "potbot.native-remote-target/1"
        or target.get("node_id") != value["node_id"]
        or target.get("workspace_id") != value["workspace_id"]
        or target.get("environment_sha256") != value["environment_sha256"]
    ):
        raise ValueError("native_service_runner_scope_changed")
    protected(path(value["relay_config"]))
    if value.get("gui") is not None:
        gui = value["gui"]
        raw = protected(path(gui["profile"]))
        display = json.loads(raw)
        user = pwd.getpwnam(gui["account"])
        if (
            hashlib.sha256(raw).hexdigest() != gui["sha256"]
            or raw != canonical(display)
            or display.get("profile") != "potbot.native-gui/1"
            or display.get("workspace_id") != value["workspace_id"]
            or display.get("node_id") != value["node_id"]
            or display.get("environment_sha256") != value["environment_sha256"]
            or any(
                display.get(key) != gui[key]
                for key in ("account", "uid", "gid", "home", "workspace_gid")
            )
            or (user.pw_uid, user.pw_gid, user.pw_dir) != (gui["uid"], gui["gid"], gui["home"])
            or target.get("gui") != {"profile": gui["profile"], "sha256": gui["sha256"]}
        ):
            raise ValueError("native_gui_service_scope_changed")


def systemctl(*argv: str) -> bytes:
    result = subprocess.run(
        ["/usr/bin/systemctl", *argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=35,
        check=False,
        env={"PATH": "/usr/bin:/bin", "LANG": "C"},
    )
    if result.returncode or len(result.stdout) > 65536:
        raise ValueError("native_service_manager_refused")
    return result.stdout


def installed(value: dict[str, Any]) -> None:
    for name, raw in units(value).items():
        if protected(UNITS / name) != raw:
            raise ValueError("native_service_unit_changed")
        observed = dict(
            row.split("=", 1)
            for row in systemctl("show", name, "--property=FragmentPath,DropInPaths")
            .decode("utf-8")
            .splitlines()
            if "=" in row
        )
        if observed.get("FragmentPath") != str(UNITS / name) or observed.get("DropInPaths"):
            raise ValueError("native_service_unit_overridden")


def install(value: dict[str, Any]) -> None:
    checked_installation(value)
    credential_data = path(value["credential_data_root"])
    for parent in credential_data.parents:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("native_credential_parent_writable")
    try:
        credential_data.mkdir(mode=0o700)
    except FileExistsError:
        pass
    else:
        os.chown(credential_data, value["uid"], value["gid"])
    info = credential_data.lstat()
    if (
        credential_data.resolve() != credential_data
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != value["uid"]
        or info.st_gid != value["gid"]
        or info.st_mode & 0o077
    ):
        raise ValueError("native_credential_directory_conflict")
    # Preflight every existing unit before creating any new file. Identical
    # files reconcile; a conflicting operator unit is never overwritten.
    selected = units(value)
    for name, raw in selected.items():
        candidate = UNITS / name
        if candidate.exists() or candidate.is_symlink():
            if protected(candidate) != raw:
                raise ValueError("native_service_unit_conflict")
    for name, raw in selected.items():
        candidate = UNITS / name
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        except FileExistsError:
            if protected(candidate) != raw:
                raise ValueError("native_service_unit_conflict") from None
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
    fd = os.open(UNITS, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    systemctl("daemon-reload")
    installed(value)


def activate(value: dict[str, Any]) -> dict[str, Any]:
    checked_installation(value)
    installed(value)
    selected = list(units(value))
    systemctl("start", *selected[:2])
    config = path(value["identity_root"]) / "agent.json"
    if not config.exists():
        return {
            "state": "enrollment_required",
            "identitiesCreated": False,
            "keystoreUnlocked": False,
        }
    # No passwords, retries or new identities. A locked retained keyring makes
    # the leaf refuse; the next explicit Connect can retry after native unlock.
    systemctl("start", *selected[2:])
    return {"state": "services_started", "identitiesCreated": False, "keystoreUnlocked": False}


def main() -> int:
    try:
        if sys.platform != "linux" or os.getuid() != 0:
            raise ValueError("native_service_root_required")
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise ValueError("native_service_request_too_large")
        packet = json.loads(raw)
        if (
            type(packet) is not dict
            or set(packet)
            != {
                "action",
                "profileSha256",
                "nodeId",
                "workspaceId",
                "prepareReceiptSha256",
                "manifestSha256",
                "environmentSha256",
                "nonce",
            }
            or packet["action"] not in {"install", "activate"}
        ):
            raise ValueError("invalid_native_service_request")
        node = identifier(packet["nodeId"])
        identifier(packet["workspaceId"])
        digest(packet["nonce"])
        value = load(ROOT / (node + ".json"), packet["profileSha256"])
        for public, private in (
            ("nodeId", "node_id"),
            ("workspaceId", "workspace_id"),
            ("prepareReceiptSha256", "prepare_receipt_sha256"),
            ("manifestSha256", "manifest_sha256"),
            ("environmentSha256", "environment_sha256"),
        ):
            if packet[public] != value[private]:
                raise ValueError("native_service_preparation_changed")
        # An SSH courier cannot install units. Installation is a deliberate
        # local Root invocation with --install; activation has a fixed scope.
        if packet["action"] == "install":
            if sys.argv[1:] != ["--install"]:
                raise ValueError("native_service_install_requires_local_confirmation")
            install(value)
            result = {
                "state": "services_installed",
                "identitiesCreated": False,
                "keystoreUnlocked": False,
            }
        else:
            if sys.argv[1:]:
                raise ValueError("invalid_native_service_arguments")
            result = activate(value)
        print(
            json.dumps({"ok": True, "nonce": packet["nonce"], "result": result}, sort_keys=True),
            flush=True,
        )
        return 0
    except Exception:
        # Native paths and system service diagnostics never cross the API.
        print('{"ok":false,"reason":"native_service_activation_unconfirmed"}', flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
