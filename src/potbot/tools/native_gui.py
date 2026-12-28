"""Root-pinned native display binding and a private copy of its X11 authority.

The display account is distinct from the workspace application account and the
native Syn controller. Only Root can install input authority; application and
browser clients never receive the private Xpra socket or native credentials.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.domain.errors import ScopeDeniedError
from potbot.domain.remote_provisioning import document
from potbot.tools.native_remote_services import canonical, digest, identifier, path, protected

PROFILE = "potbot.native-gui/1"
STATUS = "potbot.native-gui-status/1"


@dataclass(frozen=True)
class NativeGuiProfile:
    value: dict[str, Any]
    sha256: str

    @property
    def control_root(self) -> Path:
        return Path("/var/lib/potbot-native-gui-control") / UUID(self.value["workspace_id"]).hex

    @property
    def input_state(self) -> Path:
        return self.control_root / "input.json"

    @property
    def client_authority(self) -> Path:
        return self.control_root / "client.Xauthority"

    @property
    def status_file(self) -> Path:
        return Path(self.value["home"]) / ".potbot/native-gui-status.json"

    @classmethod
    def parse(cls, value: Any) -> NativeGuiProfile:
        if (
            type(value) is not dict
            or set(value)
            != {
                "profile",
                "workspace_id",
                "node_id",
                "environment_sha256",
                "account",
                "uid",
                "gid",
                "home",
                "workspace_gid",
                "system_python",
                "guard_entrypoint",
                "xpra_version",
                "max_session_seconds",
            }
            or value["profile"] != PROFILE
        ):
            raise ScopeDeniedError("An exact installed native GUI profile is required")
        for name in ("workspace_id", "node_id"):
            identifier(value[name])
        digest(value["environment_sha256"])
        for name in ("uid", "gid", "workspace_gid"):
            if type(value[name]) is not int or not 0 < value[name] < 2**31:
                raise ScopeDeniedError("Native GUI requires separate non-root accounts")
        if (
            value["account"] != "potbot-g-" + UUID(value["workspace_id"]).hex[:16]
            or value["gid"] == value["workspace_gid"]
            or value["xpra_version"] != "6.5.6"
        ):
            raise ScopeDeniedError("Native GUI account, installation or version changed")
        if (
            type(value["max_session_seconds"]) is not int
            or not 60 <= value["max_session_seconds"] <= 86400
        ):
            raise ScopeDeniedError("Native application lifetime needs an installed bound")
        for name in ("home", "system_python", "guard_entrypoint"):
            path(value[name])
        return cls(dict(value), hashlib.sha256(canonical(value)).hexdigest())

    @classmethod
    def read(cls, selected: Path, expected: str) -> NativeGuiProfile:
        raw = protected(selected)
        if hashlib.sha256(raw).hexdigest() != digest(expected):
            raise ScopeDeniedError("The installed native GUI profile changed")
        result = cls.parse(document(raw))
        if canonical(result.value) != raw:
            raise ScopeDeniedError("The installed native GUI profile is not canonical")
        return result

    def installation(self) -> None:
        import pwd

        selected = self.value
        user = pwd.getpwnam(selected["account"])
        home = Path(selected["home"])
        info = home.lstat()
        if (
            (user.pw_uid, user.pw_gid, user.pw_dir)
            != (selected["uid"], selected["gid"], selected["home"])
            or home.resolve(strict=True) != home
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != selected["uid"]
            or info.st_mode & 0o077
        ):
            raise ScopeDeniedError("The separate native display account changed")
        for parent in home.parents:
            info = parent.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise ScopeDeniedError("Native GUI home has a writable parent")
        protected(Path(selected["guard_entrypoint"]), maximum=65536)
        executable = Path(selected["system_python"])
        for candidate in (executable, executable.resolve(strict=True)):
            for parent in candidate.parents:
                info = parent.stat()
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise ScopeDeniedError("Native GUI interpreter parent changed")
            info = candidate.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ScopeDeniedError("Native GUI interpreter is not protected")


def owned_bytes(selected: Path, *, owner: int, maximum: int) -> bytes:
    # Status heartbeats legitimately replace their file atomically. Reopen a
    # bounded number of complete records; every new read repeats all custody,
    # mode, path, size and consistency checks before returning any bytes.
    for _attempt in range(3):
        if selected.resolve(strict=True) != selected:
            raise ScopeDeniedError("Native display state is redirected")
        descriptor = os.open(selected, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != owner
                or before.st_mode & 0o077
                or not 0 < before.st_size <= maximum
            ):
                raise ScopeDeniedError("Native display state owner or bound changed")
            if before.st_nlink == 0:
                # Atomic heartbeat replacement may unlink the old record
                # between open() and the first fstat(). Never consume that
                # inode: require a different current path and repeat every
                # custody check on the replacement in a bounded new attempt.
                current = selected.lstat()
                if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
                    continue
            if before.st_nlink != 1:
                raise ScopeDeniedError("Native display state owner or bound changed")
            raw = stream.read(maximum + 1)
            after = os.fstat(stream.fileno())
            current = selected.lstat()
            if (
                len(raw) > maximum
                or any(
                    getattr(before, name) != getattr(after, name)
                    for name in (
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
                )
                or (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino)
            ):
                continue
            return raw
    raise ScopeDeniedError("Native display state changed while reading")


class NativeGui:
    def __init__(self, profile: NativeGuiProfile) -> None:
        if os.getuid() != 0:
            raise ScopeDeniedError("The native display controller requires Root")
        profile.installation()
        self.profile = profile
        self.boot = str(UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))
        # Root-owned parents are deliberately outside the display's writable
        # home. No display/application account can replace an input lease.
        for directory in (profile.control_root.parent, profile.control_root):
            directory.mkdir(mode=0o755, exist_ok=True)
            info = directory.lstat()
            if (
                directory.resolve() != directory
                or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 0
                or info.st_mode & 0o022
            ):
                raise ScopeDeniedError("Native GUI control directory is not protected")
        self.clear_input()

    @property
    def unit_name(self) -> str:
        return "potbot-nr-" + UUID(self.profile.value["node_id"]).hex[:16] + "-gui.service"

    def clear_input(self) -> None:
        self.profile.input_state.unlink(missing_ok=True)

    def install_input(self, value: dict[str, Any]) -> None:
        # Only the Root stream manager reaches this method, after fresh view
        # and input permission checks for its single original viewer.
        selected = self.profile.input_state
        temporary = selected.with_name(".input-" + secrets.token_hex(16))
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            with os.fdopen(descriptor, "wb") as writer:
                writer.write(canonical(value))
                writer.flush()
                os.fsync(writer.fileno())
            os.replace(temporary, selected)
        finally:
            temporary.unlink(missing_ok=True)

    def snapshot(self) -> dict[str, Any]:
        profile = self.profile
        raw = owned_bytes(profile.status_file, owner=profile.value["uid"], maximum=4096)
        value = document(raw, 4096)
        if (
            set(value)
            != {
                "profile",
                "configurationSha256",
                "workspaceId",
                "nodeId",
                "guiEpoch",
                "kernelBootId",
                "pid",
                "display",
                "socket",
                "observedAt",
            }
            or canonical(value) != raw
            or value["profile"] != STATUS
            or value["configurationSha256"] != profile.sha256
            or value["workspaceId"] != profile.value["workspace_id"]
            or value["nodeId"] != profile.value["node_id"]
            or value["kernelBootId"] != self.boot
            or type(value["pid"]) is not int
            or value["pid"] <= 1
            or not re.fullmatch(r":[1-9][0-9]{2}", value["display"])
        ):
            raise ScopeDeniedError("The original native GUI binding changed")
        identifier(value["guiEpoch"])
        observed = datetime.fromisoformat(value["observedAt"])
        if (
            observed.utcoffset() is None
            or not 0 <= (datetime.now(UTC) - observed).total_seconds() <= 2
        ):
            raise ScopeDeniedError("The native GUI status is stale")
        if Path("/proc", str(value["pid"])).stat().st_uid != profile.value["uid"]:
            raise ScopeDeniedError("The native GUI service account changed")
        suffix = hashlib.sha256(os.fsencode(Path(profile.value["home"]).resolve())).hexdigest()[:16]
        expected = Path("/tmp/potbot-xpra-u" + str(profile.value["uid"])) / suffix / "sock"
        socket = path(value["socket"])
        if socket.parent != expected or socket.resolve() != socket:
            raise ScopeDeniedError("The native GUI protocol socket changed")
        for directory in (expected.parent.parent, expected.parent, expected):
            info = directory.lstat()
            if info.st_uid != profile.value["uid"] or info.st_mode & 0o077:
                raise ScopeDeniedError("The native GUI protocol parent is exposed")
        info = socket.lstat()
        if (
            not stat.S_ISSOCK(info.st_mode)
            or info.st_uid != profile.value["uid"]
            or info.st_mode & 0o077
        ):
            raise ScopeDeniedError("The native GUI protocol socket is exposed")
        return value

    def application_environment(self, epoch: str) -> dict[str, str]:
        selected = self.snapshot()
        if selected["guiEpoch"] != epoch:
            raise ScopeDeniedError("The native display restarted; review the current display")
        source = Path(self.profile.value["home"]) / ".potbot/x11/Xauthority"
        raw = owned_bytes(source, owner=self.profile.value["uid"], maximum=4096)
        destination = self.profile.client_authority
        if destination.exists() or destination.is_symlink():
            previous = protected(destination, maximum=4096)
            if previous == raw:
                return {"DISPLAY": selected["display"], "XAUTHORITY": str(destination)}
            # This is a Root-owned file in our protected control directory.
            destination.unlink()
        descriptor = os.open(
            destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o440
        )
        with os.fdopen(descriptor, "wb") as stream:
            os.fchown(stream.fileno(), 0, self.profile.value["workspace_gid"])
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return {"DISPLAY": selected["display"], "XAUTHORITY": str(destination)}
