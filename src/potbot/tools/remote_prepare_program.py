"""Fixed standalone native bootstrap helper; never enrolls or starts Syn.

Transported only by the protected native operator after local signature checks.
All input is public. SSH credentials, database URLs and Syn keys never enter it.
"""

import base64
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

if sys.platform != "linux":
    raise RuntimeError("This fixed program runs only on the reviewed native Linux host")

MAX_PACKET = 384 * 1024 * 1024
MAX_RELEASE_BYTES = 256 * 1024 * 1024
MAX_RELEASE_FILES = 256
JOURNAL = Path("/var/lib/potbot-native-preparation")


class Refused(Exception):
    pass


def canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def sha(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def uuid(value: Any) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value or not UUID(value).int:
        raise Refused("invalid_native_prepare_input")
    return value


def digest(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise Refused("invalid_native_prepare_input")
    return value


def directory(
    path: Path, mode: int = 0o755, uid: int = 0, gid: int = 0, *, create: bool = True
) -> None:
    """Traverse with directory descriptors; never follow a replaceable symlink."""
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    created = False
    try:
        for part in path.parts[1:]:
            created = False
            parent = os.fstat(descriptor)
            if parent.st_uid != 0 or parent.st_mode & 0o022:
                raise Refused("native_directory_parent_not_protected")
            try:
                next_descriptor = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
                )
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, mode=0o755, dir_fd=descriptor)
                created = True
                next_descriptor = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
                )
            os.close(descriptor)
            descriptor = next_descriptor
        found = os.fstat(descriptor)
        if created:
            os.fchown(descriptor, uid, gid)
            os.fchmod(descriptor, mode)
        elif (found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)) != (uid, gid, mode):
            raise Refused("native_directory_conflict")
    finally:
        os.close(descriptor)


def private_read(path: Path) -> dict[str, Any]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise Refused("native_checkpoint_not_protected")
        raw = source.read(131073)
        if len(raw) > 131072:
            raise Refused("native_checkpoint_invalid")
        return cast(dict[str, Any], json.loads(raw))


def save(path: Path, value: dict[str, Any]) -> None:
    raw = canonical(value)
    pending = path.with_name(path.name + ".pending-" + uuid4().hex)
    descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as target:
            target.write(raw)
            target.flush()
            os.fsync(target.fileno())
        os.replace(pending, path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        if pending.exists():
            pending.unlink()


def account(name: str, home: Path, *, existing_allowed: bool) -> Any:
    import pwd

    try:
        entry = pwd.getpwnam(name)
    except KeyError:
        result = subprocess.run(
            [
                "/usr/sbin/useradd",
                "--system",
                "--user-group",
                "--no-create-home",
                "--home-dir",
                str(home),
                "--shell",
                "/usr/sbin/nologin",
                name,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        if result.returncode:
            raise Refused("native_account_creation_failed") from None
        entry = pwd.getpwnam(name)
    else:
        if not existing_allowed:
            raise Refused("native_account_conflict")
    if (
        entry.pw_uid == 0
        or entry.pw_dir != str(home)
        or entry.pw_shell not in {"/usr/sbin/nologin", "/sbin/nologin"}
    ):
        raise Refused("native_account_conflict")
    return entry


def run(argv: list[str]) -> None:
    # No package indexes, user pip configuration, source builds or inherited secrets.
    child = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": "/nonexistent",
            "LANG": "C.UTF-8",
            "PIP_CONFIG_FILE": "/dev/null",
        },
        start_new_session=True,
    )
    try:
        child.wait(timeout=180)
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=5)
    if child.returncode:
        raise Refused("offline_package_install_failed")


def tree_digest(path: Path) -> str:
    result = hashlib.sha256()
    total = 0
    count = 0
    for parent, directories, files in os.walk(path, followlinks=False):
        directories[:] = sorted(name for name in directories if name != "__pycache__")
        for name in list(directories):
            selected = Path(parent) / name
            if selected.is_symlink():
                result.update(
                    selected.relative_to(path).as_posix().encode()
                    + b"\0"
                    + os.readlink(selected).encode()
                )
                directories.remove(name)
        for name in sorted(files):
            selected = Path(parent) / name
            info = selected.lstat()
            relative = selected.relative_to(path).as_posix().encode()
            result.update(relative + b"\0")
            if stat.S_ISLNK(info.st_mode):
                result.update(os.readlink(selected).encode())
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
                count += 1
                if total > 512 * 1024 * 1024 or count > 30000:
                    raise Refused("native_installation_exceeds_bound")
                with selected.open("rb") as source:
                    while block := source.read(65536):
                        result.update(block)
            else:
                raise Refused("native_installation_changed")
    return result.hexdigest()


def result_receipt(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "potbot.native-prepare-receipt/1",
        "attemptId": state["attemptId"],
        "manifestSha256": state["manifestSha256"],
        "checkpointSha256": sha(state),
        "phase": state["phase"],
        "bootId": state["bootId"],
        "packages": state["packages"],
        "runtimeQualified": False,
        "capabilityReadiness": {"tools": False, "models": False, "gui": False},
        "servicesActivated": False,
    }


def verify_resources(state: dict[str, Any], root: Path, node: str, target: str) -> None:
    import pwd

    service = pwd.getpwnam("potbot-node")
    workspace = pwd.getpwnam("potbot-w-" + UUID(target).hex[:16])
    if state.get("accountUids") != {"service": service.pw_uid, "workspace": workspace.pw_uid}:
        raise Refused("native_account_changed")
    if (
        service.pw_dir != "/var/lib/potbot"
        or workspace.pw_dir != str(root)
        or any(
            entry.pw_uid == 0 or entry.pw_shell not in {"/usr/sbin/nologin", "/sbin/nologin"}
            for entry in (service, workspace)
        )
    ):
        raise Refused("native_account_changed")
    directory(root, 0o750, workspace.pw_uid, workspace.pw_gid, create=False)
    directory(
        Path("/var/lib/potbot/nodes") / node, 0o700, service.pw_uid, service.pw_gid, create=False
    )
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        models = os.open("models", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
        try:
            info = os.fstat(models)
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
                workspace.pw_uid,
                workspace.pw_gid,
                0o750,
            ):
                raise Refused("native_models_directory_changed")
        finally:
            os.close(models)
        ignored = os.open(".gitignore", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=descriptor)
        with os.fdopen(ignored, "rb") as source:
            if (
                not stat.S_ISREG(os.fstat(source.fileno()).st_mode)
                or b"models/" not in source.read(65537).splitlines()
            ):
                raise Refused("native_models_ignore_changed")
    finally:
        os.close(descriptor)


def main(value: dict[str, Any]) -> dict[str, Any]:
    import fcntl

    if os.geteuid() != 0 or sys.platform != "linux":
        raise Refused("native_installer_privilege_required")
    if (
        set(value)
        != {
            "schema",
            "nonce",
            "operation",
            "attemptId",
            "manifest",
            "manifestSha256",
            "expectedBootId",
            "projectPrefix",
            "checkpointSha256",
            "releases",
        }
        or value["schema"] != "potbot.native-prepare-command/1"
    ):
        raise Refused("invalid_native_prepare_input")
    digest(value["nonce"])
    attempt = uuid(value["attemptId"])
    manifest = value["manifest"]
    if (
        sha(manifest) != digest(value["manifestSha256"])
        or manifest["schema"] != "workspace.provisioning-manifest/1"
        or manifest["execution_mode"] != "base_os"
    ):
        raise Refused("native_manifest_changed")
    node = uuid(manifest["node"]["id"])
    target = uuid(manifest["target_workspace_id"])
    prefix = Path(value["projectPrefix"])
    root = Path(manifest["project_root"])
    if (
        not prefix.is_absolute()
        or not prefix.parts[1:]
        or prefix.parts[1] not in {"srv", "mnt"}
        or str(prefix.resolve()) != str(prefix)
        or ".." in prefix.parts
        or not root.is_relative_to(prefix)
        or root == prefix
        or str(root.resolve()) != str(root)
        or manifest["models_root"] != str(root / "models")
    ):
        raise Refused("native_project_path_not_authorized")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    uuid(boot)
    if boot != value["expectedBootId"]:
        raise Refused("native_host_boot_changed")
    path = JOURNAL / node / (attempt + ".json")
    if value["operation"] == "status" and not path.exists():
        return {
            "ok": True,
            "nonce": value["nonce"],
            "receipt": result_receipt(
                {
                    "attemptId": attempt,
                    "manifestSha256": value["manifestSha256"],
                    "phase": "not_started",
                    "bootId": boot,
                    "packages": [],
                }
            ),
        }
    if value["operation"] not in {"prepare", "status", "resume"}:
        raise Refused("invalid_native_prepare_input")
    directory(JOURNAL, 0o700)
    directory(JOURNAL / node, 0o700)
    lock = os.open(JOURNAL / "bootstrap.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("native_preparation_in_progress") from None
        existed = path.exists()
        state = (
            private_read(path)
            if existed
            else {
                "attemptId": attempt,
                "manifestSha256": value["manifestSha256"],
                "phase": "accepted",
                "bootId": boot,
                "packages": [],
            }
        )
        if (
            state["attemptId"] != attempt
            or state["manifestSha256"] != value["manifestSha256"]
            or state["bootId"] != boot
        ):
            raise Refused("native_checkpoint_binding_changed")
        installs = Path("/opt/potbot/nodes") / node / value["manifestSha256"]
        if state["phase"] == "prepared":
            verify_resources(state, root, node, target)
            for package in state["packages"]:
                if (
                    tree_digest(installs / package["component"] / "venv")
                    != package["installedTreeSha256"]
                ):
                    raise Refused("native_installation_changed")
            return {"ok": True, "nonce": value["nonce"], "receipt": result_receipt(state)}
        if value["operation"] == "status" or existed and value["operation"] == "prepare":
            return {"ok": True, "nonce": value["nonce"], "receipt": result_receipt(state)}
        if value["operation"] == "resume" and value["checkpointSha256"] != sha(state):
            raise Refused("native_checkpoint_changed")
        if not existed and root.exists():
            raise Refused("native_project_path_exists")
        import pwd

        workspace_account = "potbot-w-" + UUID(target).hex[:16]
        if not existed:
            try:
                pwd.getpwnam(workspace_account)
            except KeyError:
                pass
            else:
                raise Refused("native_account_conflict")
        if len(value["releases"]) != 2 or {
            row["pin"]["component"] for row in value["releases"]
        } != {"syn", "potbot-runner"}:
            raise Refused("native_release_selection_invalid")
        # Validate every transported file before the first account or workspace change.
        total = 0
        for package in value["releases"]:
            if package["pin"] not in manifest["releases"]:
                raise Refused("native_release_selection_invalid")
            if not 2 <= len(package["files"]) <= MAX_RELEASE_FILES:
                raise Refused("native_release_file_invalid")
            names = set()
            for item in package["files"]:
                name = item["name"]
                if (
                    name in names
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+\-]{0,180}", name)
                    or not (name.endswith(".whl") or name == "requirements.txt")
                ):
                    raise Refused("native_release_file_invalid")
                names.add(name)
                content = base64.b64decode(item["data"], validate=True)
                total += len(content)
                if (
                    total > MAX_RELEASE_BYTES
                    or len(content) != item["bytes"]
                    or hashlib.sha256(content).hexdigest() != digest(item["sha256"])
                ):
                    raise Refused("native_release_file_invalid")
            if "requirements.txt" not in names:
                raise Refused("native_release_file_invalid")
        if not existed:
            save(path, state)
        run(["/usr/bin/python3", "-I", "-B", "-c", "import ensurepip,venv"])
        service = account("potbot-node", Path("/var/lib/potbot"), existing_allowed=True)
        workspace = account(workspace_account, root, existing_allowed=True)
        state["phase"] = "accounts"
        state["accountUids"] = {"service": service.pw_uid, "workspace": workspace.pw_uid}
        save(path, state)
        directory(prefix)
        directory(root, 0o750, workspace.pw_uid, workspace.pw_gid)
        # The root's parent is protected; operate below the user-owned root via its descriptor.
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                os.mkdir("models", mode=0o750, dir_fd=root_fd)
                models_created = True
            except FileExistsError:
                models_created = False
            models_fd = os.open(
                "models", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd
            )
            try:
                if models_created:
                    os.fchown(models_fd, workspace.pw_uid, workspace.pw_gid)
                    os.fchmod(models_fd, 0o750)
                else:
                    info = os.fstat(models_fd)
                    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
                        workspace.pw_uid,
                        workspace.pw_gid,
                        0o750,
                    ):
                        raise Refused("native_models_directory_changed")
            finally:
                os.close(models_fd)
            try:
                ignored_fd = os.open(
                    ".gitignore",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=root_fd,
                )
            except FileExistsError:
                ignored_fd = os.open(".gitignore", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root_fd)
                with os.fdopen(ignored_fd, "rb") as ignored:
                    if b"models/" not in ignored.read(65537).splitlines():
                        raise Refused("native_models_ignore_changed") from None
            else:
                with os.fdopen(ignored_fd, "wb") as ignored:
                    ignored.write(b"models/\n")
                    ignored.flush()
                    os.fsync(ignored.fileno())
                    os.fchown(ignored.fileno(), workspace.pw_uid, workspace.pw_gid)
        finally:
            os.close(root_fd)
        directory(Path("/var/lib/potbot/nodes") / node, 0o700, service.pw_uid, service.pw_gid)
        directory(installs)
        state["phase"] = "directories"
        save(path, state)
        installed = []
        for package in value["releases"]:
            component = package["pin"]["component"]
            selected = installs / component
            directory(selected)
            cache = selected / "wheels"
            directory(cache)
            for item in package["files"]:
                destination = cache / item["name"]
                content = base64.b64decode(item["data"], validate=True)
                if destination.exists():
                    if destination.is_symlink() or destination.read_bytes() != content:
                        raise Refused("native_release_cache_changed")
                else:
                    descriptor = os.open(
                        destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644
                    )
                    with os.fdopen(descriptor, "wb") as stream:
                        stream.write(content)
            environment = selected / "venv"
            state["phase"] = "installing"
            save(path, state)
            if not environment.exists():
                run(["/usr/bin/python3", "-I", "-B", "-m", "venv", str(environment)])
            run(
                [
                    str(environment / "bin/python"),
                    "-I",
                    "-B",
                    "-m",
                    "pip",
                    "--isolated",
                    "--disable-pip-version-check",
                    "install",
                    "--force-reinstall",
                    "--no-input",
                    "--no-index",
                    "--no-compile",
                    "--only-binary=:all:",
                    "--require-hashes",
                    "--find-links",
                    str(cache),
                    "-r",
                    str(cache / "requirements.txt"),
                ]
            )
            run(
                [
                    str(environment / "bin/python"),
                    "-I",
                    "-B",
                    "-c",
                    "import importlib.metadata,sys;raise SystemExit(0 if importlib.metadata.version(sys.argv[1])==sys.argv[2] else 1)",
                    package["distribution"],
                    package["pin"]["version"],
                ]
            )
            installed.append({**package["pin"], "installedTreeSha256": tree_digest(environment)})
        state["packages"] = installed
        state["phase"] = "prepared"
        verify_resources(state, root, node, target)
        save(path, state)
        return {"ok": True, "nonce": value["nonce"], "receipt": result_receipt(state)}
    finally:
        os.close(lock)


if __name__ == "__main__":

    def interrupted(_signum: int, _frame: Any) -> None:
        raise Refused("native_preparation_interrupted")

    for signum in (signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):
        signal.signal(signum, interrupted)
    value = {}
    try:
        raw = sys.stdin.buffer.read(MAX_PACKET + 1)
        if len(raw) > MAX_PACKET:
            raise Refused("native_prepare_packet_too_large")
        value = json.loads(raw)
        response = main(value)
    except Refused as error:
        response = {"ok": False, "nonce": value.get("nonce"), "reason": str(error)}
    except Exception:
        response = {
            "ok": False,
            "nonce": value.get("nonce"),
            "reason": "native_preparation_unconfirmed",
        }
    print(json.dumps(response, sort_keys=True, allow_nan=False))
