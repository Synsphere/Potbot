"""Pinned OpenSSH with node-bound native credential references and fixed programs."""

from __future__ import annotations

import base64
import os
import secrets
import shlex
import stat
import subprocess
import threading
import time
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from potbot.credentials import CredentialStore
from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.domain.remote_provisioning import document, inspection
from potbot.domain.remote_workspaces import RemoteNode
from potbot.domain.serialization import canonical_json, content_hash
from potbot.tools.temporary import TemporaryDirectory

MAX_PACKET = 384 * 1024 * 1024
PREPARE_FAILURES = frozenset(
    {
        "invalid_native_prepare_input",
        "native_account_changed",
        "native_account_conflict",
        "native_account_creation_failed",
        "native_checkpoint_binding_changed",
        "native_checkpoint_changed",
        "native_checkpoint_invalid",
        "native_checkpoint_not_protected",
        "native_directory_conflict",
        "native_directory_parent_not_protected",
        "native_host_boot_changed",
        "native_installation_changed",
        "native_installation_exceeds_bound",
        "native_installer_privilege_required",
        "native_manifest_changed",
        "native_models_directory_changed",
        "native_models_ignore_changed",
        "native_preparation_in_progress",
        "native_preparation_interrupted",
        "native_prepare_packet_too_large",
        "native_project_path_exists",
        "native_project_path_not_authorized",
        "native_release_cache_changed",
        "native_release_file_invalid",
        "native_release_selection_invalid",
        "offline_package_install_failed",
        "native_preparation_unconfirmed",
    }
)


class RemoteFailure(Exception):
    def __init__(self, reason: str, *, uncertain: bool = False) -> None:
        self.reason, self.uncertain = reason, uncertain
        super().__init__(reason)


def checked_prepare_reply(value: Any, nonce: str, *, mutate: bool) -> dict[str, Any]:
    """Expose only fixed native failure codes, bound to this fresh command."""
    if type(value) is dict and value.get("nonce") == nonce:
        if set(value) == {"ok", "nonce", "reason"} and value["ok"] is False:
            reason = value["reason"]
            if isinstance(reason, str) and reason in PREPARE_FAILURES:
                raise RemoteFailure(reason, uncertain=mutate)
        elif (
            set(value) == {"ok", "nonce", "receipt"}
            and value["ok"] is True
            and type(value["receipt"]) is dict
        ):
            return dict(value["receipt"])
    raise RemoteFailure("native_prepare_reply_invalid", uncertain=mutate)


def _regular(path: Path, *, private: bool) -> None:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise InvalidInputError("Select an existing native identity without redirected paths")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise InvalidInputError("Select a regular native SSH identity")
    if os.name != "nt" and private and (info.st_uid != os.getuid() or info.st_mode & 0o077):  # type: ignore[attr-defined, unused-ignore]
        raise InvalidInputError("The native SSH identity must be operator-owned and private")


@dataclass(frozen=True, repr=False)
class SSHIdentity:
    registration_sha256: str
    mode: str
    path: Path

    def validate(self, node: RemoteNode) -> None:
        if self.registration_sha256 != content_hash(node.to_dict()) or self.mode not in {
            "file",
            "agent",
        }:
            raise InvalidInputError("The SSH identity is bound to another registration")
        _regular(self.path, private=self.mode == "file")
        if self.mode == "agent" and self.path.suffix != ".pub":
            raise InvalidInputError("An agent identity selects only an existing public-key file")


def credential_name(node: RemoteNode) -> str:
    return "remote_nodes." + str(node.id) + ".ssh"


def bind_identity(store: CredentialStore, node: RemoteNode, mode: str, path: Path) -> None:
    identity = SSHIdentity(content_hash(node.to_dict()), mode, path.absolute())
    identity.validate(node)
    store.set(
        credential_name(node),
        canonical_json(
            {
                "schema": "potbot.ssh-identity-reference/1",
                "registrationSha256": identity.registration_sha256,
                "mode": mode,
                "path": str(identity.path),
            }
        ),
    )


def load_identity(store: CredentialStore, node: RemoteNode) -> SSHIdentity:
    try:
        raw = store.get(credential_name(node))
        if raw is None:
            raise RemoteFailure("ssh_identity_not_configured")
        value = document(raw.encode(), 4096)
        if (
            set(value) != {"schema", "registrationSha256", "mode", "path"}
            or value["schema"] != "potbot.ssh-identity-reference/1"
        ):
            raise ValueError
        identity = SSHIdentity(value["registrationSha256"], value["mode"], Path(value["path"]))
        identity.validate(node)
        return identity
    except RemoteFailure:
        raise
    except CapabilityUnavailableError:
        raise RemoteFailure("native_credential_store_locked") from None
    except Exception:
        raise RemoteFailure("ssh_identity_binding_invalid") from None


def run_bounded(
    argv: list[str], packet: bytes, environment: Mapping[str, str], timeout: int
) -> bytes:
    if len(packet) > MAX_PACKET:
        raise RemoteFailure("preparation_packet_too_large")
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=dict(environment),
        creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
    )
    output: dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
    overflow = threading.Event()

    def read(name: str, stream: Any, limit: int) -> None:
        while chunk := stream.read(4096):
            output[name].extend(chunk[: max(0, limit + 1 - len(output[name]))])
            if len(output[name]) > limit:
                overflow.set()
                process.kill()
                return

    def write() -> None:
        try:
            assert process.stdin is not None
            process.stdin.write(packet)
            process.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    assert process.stdout is not None and process.stderr is not None
    threads = [
        threading.Thread(target=read, args=("out", process.stdout, 65_536), daemon=True),
        threading.Thread(target=read, args=("err", process.stderr, 8192), daemon=True),
        threading.Thread(target=write, daemon=True),
    ]
    for thread in threads:
        thread.start()
    timed_out = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        process.wait(timeout=5)
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        raise
    finally:
        for thread in threads:
            thread.join(timeout=3)
        process.stdout.close()
        process.stderr.close()
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()
    if timed_out or overflow.is_set() or any(thread.is_alive() for thread in threads):
        raise RemoteFailure(
            "ssh_timeout" if timed_out else "ssh_response_outside_bound", uncertain=True
        )
    if process.returncode:
        diagnostic = bytes(output["err"]).lower()
        if (
            b"host key verification failed" in diagnostic
            or b"host identification has changed" in diagnostic
        ):
            reason = "ssh_host_key_mismatch"
        elif b"permission denied" in diagnostic or b"authentication failed" in diagnostic:
            reason = "ssh_authentication_failed"
        else:
            reason = "ssh_connection_failed"
        raise RemoteFailure(reason, uncertain=True)
    return bytes(output["out"])


class OpenSSH:
    def __init__(
        self, store: CredentialStore, directory: Path, *, executable: Path | None = None
    ) -> None:
        self.store, self.directory = store, directory.absolute()
        self.executable = executable or (
            Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/OpenSSH/ssh.exe"
            if os.name == "nt"
            else Path("/usr/bin/ssh")
        )

    def execute(self, node: RemoteNode, program: str, packet: bytes, *, timeout: int = 40) -> bytes:
        identity = load_identity(self.store, node)
        if not self.executable.is_absolute() or not self.executable.is_file():
            raise RemoteFailure("native_openssh_unavailable")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.directory.resolve(strict=True) != self.directory:
            raise RemoteFailure("native_private_storage_redirected")
        with TemporaryDirectory(prefix="ssh-", dir=self.directory) as temporary:
            known = Path(temporary) / "known_hosts"
            alias = "potbot-" + node.id.hex + "-" + str(node.generation)
            known.write_text(alias + " " + node.ssh_public_key + "\n", encoding="ascii")
            known.chmod(0o600)
            name = known.as_posix()
            if '"' in name or "\n" in name:
                raise RemoteFailure("native_private_storage_invalid")
            options = [
                "BatchMode=yes",
                "StrictHostKeyChecking=yes",
                "HostKeyAlgorithms=ssh-ed25519",
                "HostKeyAlias=" + alias,
                'UserKnownHostsFile="' + name + '"',
                "GlobalKnownHostsFile=none",
                "UpdateHostKeys=no",
                "VerifyHostKeyDNS=no",
                "CheckHostIP=no",
                "IdentitiesOnly=yes",
                "PreferredAuthentications=publickey",
                "PasswordAuthentication=no",
                "KbdInteractiveAuthentication=no",
                "GSSAPIAuthentication=no",
                "NumberOfPasswordPrompts=0",
                "ForwardAgent=no",
                "ClearAllForwardings=yes",
                "PermitLocalCommand=no",
                "RequestTTY=no",
                "ControlMaster=no",
                "ControlPath=none",
                "ProxyCommand=none",
                "ProxyJump=none",
                "ConnectionAttempts=1",
                "ConnectTimeout=10",
                "ServerAliveInterval=5",
                "ServerAliveCountMax=2",
                "LogLevel=ERROR",
                "AddKeysToAgent=no",
            ]
            if identity.mode == "file":
                options.append("IdentityAgent=none")
            argv = [str(self.executable), "-F", "none", "-T", "-a", "-x"]
            for option in options:
                argv.extend(["-o", option])
            argv.extend(
                [
                    "-i",
                    str(identity.path),
                    "-p",
                    str(node.port),
                    "-l",
                    node.username,
                    "--",
                    node.hostname,
                    program,
                ]
            )
            environment = {
                name: value
                for name, value in os.environ.items()
                if name.upper()
                in {
                    "SYSTEMROOT",
                    "WINDIR",
                    "SYSTEMDRIVE",
                    "PROGRAMDATA",
                    "APPDATA",
                    "LOCALAPPDATA",
                    "TEMP",
                    "TMP",
                    "PATH",
                    "USERPROFILE",
                    "HOME",
                    "LANG",
                    "LC_ALL",
                }
                or name.upper() == "SSH_AUTH_SOCK"
                and identity.mode == "agent"
            }
            return run_bounded(argv, packet, environment, timeout)

    def inspect(self, node: RemoteNode, root: str) -> dict[str, Any]:
        nonce = secrets.token_hex(32)
        code = Path(__file__).with_name("remote_probe_program.py").read_text(encoding="utf-8")
        started = time.monotonic()
        raw = self.execute(
            node,
            "/usr/bin/python3 -I -B -c " + shlex.quote(code),
            canonical_json({"nonce": nonce, "projectRoot": root}).encode(),
        )
        try:
            result = document(raw, 65_536)
            if (
                set(result) != {"schema", "nonce", "projectRoot", "observation"}
                or result["schema"] != "potbot.ssh-probe/1"
                or result["nonce"] != nonce
                or result["projectRoot"] != root
                or time.monotonic() - started > 45
            ):
                raise ValueError
            now = datetime.now(UTC)
            return inspection(
                {
                    "schema": "potbot.ssh-inspection/1",
                    "registrationSha256": content_hash(node.to_dict()),
                    "projectRoot": root,
                    "observation": result["observation"],
                    "nonce": nonce,
                    "observedAt": now.isoformat(),
                    "expiresAt": (now + timedelta(minutes=5)).isoformat(),
                    "sshFingerprint": node.ssh_fingerprint,
                    "authenticatedSSH": True,
                    "remoteRouteQualified": False,
                },
                node,
                root,
            )
        except Exception:
            raise RemoteFailure("ssh_observation_invalid") from None

    def prepare(self, node: RemoteNode, packet: bytes, *, mutate: bool) -> dict[str, Any]:
        code = Path(__file__).with_name("remote_prepare_program.py").read_text(encoding="utf-8")
        # Keep the fixed program below the Windows CreateProcess command bound.
        encoded = base64.b64encode(zlib.compress(code.encode())).decode("ascii")
        launcher = (
            "import base64,zlib;exec(compile(zlib.decompress(base64.b64decode('"
            + encoded
            + "')), '<potbot-native-prepare>', 'exec'))"
        )
        raw = self.execute(
            node,
            "sudo -n -- /usr/bin/python3 -I -B -c " + shlex.quote(launcher),
            packet,
            timeout=600 if mutate else 40,
        )
        try:
            return document(raw, 65_536)
        except Exception:
            raise RemoteFailure("native_prepare_reply_invalid", uncertain=mutate) from None
