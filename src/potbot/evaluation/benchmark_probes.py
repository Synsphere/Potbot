"""Bounded native Python probes in the maintained Bubblewrap/seccomp boundary."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.tools.isolation import _seccomp_fd
from potbot.tools.sandbox_environment import launcher_environment


def native_probe_interpreter() -> str:
    """Select the system CPython visible through the existing /usr mount."""
    for candidate in (Path("/usr/local/bin/python3.12"), Path("/usr/bin/python3.12")):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            executable = candidate.resolve(strict=True)
            if executable.is_relative_to("/usr"):
                return str(executable)
    raise CapabilityUnavailableError("Native benchmark probes need system Python 3.12")


def python_probe(
    source: str, *, directory: Path, mounts: dict[str, Path] | None = None, timeout: float = 15
) -> dict[str, Any]:
    """Source and mount choices come from the trusted controller, never model text.

    Candidate modules may be untrusted. Mount them read-only and retain bounded
    stdout/stderr outside the guest; a timeout kills only this owned process group.
    """
    if os.name != "posix" or not Path("/usr/bin/bwrap").exists():
        raise CapabilityUnavailableError("Native Python probes require Linux and Bubblewrap")
    if not isinstance(source, str) or len(source.encode()) > 32768 or not 1 <= timeout <= 30:
        raise InvalidInputError("Probe source or timeout exceeds its bound")
    interpreter = native_probe_interpreter()
    directory.mkdir(parents=True, exist_ok=True)
    identity = uuid4().hex
    stdout_path, stderr_path = (
        directory / (identity + ".stdout"),
        directory / (identity + ".stderr"),
    )
    descriptor = _seccomp_fd(private_syn_unix=True)
    args = [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--clearenv",
        "--setenv",
        "LC_ALL",
        "C.UTF-8",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--chdir",
        "/tmp",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "PATH",
        "/usr/local/bin:/usr/bin:/bin",
        "--seccomp",
        str(descriptor),
    ]
    for name, path in (mounts or {}).items():
        if (
            not name.isidentifier()
            or not path.is_absolute()
            or path.is_symlink()
            or path.resolve() != path
        ):
            os.close(descriptor)
            raise InvalidInputError("Probe mounts need explicit canonical paths")
        args.extend(("--ro-bind", str(path), "/" + name))
    guard = "import resource\nresource.setrlimit(resource.RLIMIT_CPU,(10,10))\nresource.setrlimit(resource.RLIMIT_AS,(268435456,268435456))\nresource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576))\n"
    args.extend(("--", interpreter, "-I", "-B", "-c", guard + source))
    started = time.monotonic()
    timed_out = False
    with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
        try:
            process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                pass_fds=(descriptor,),
                start_new_session=True,
                env=launcher_environment(),
            )
        finally:
            os.close(descriptor)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
    return {
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "exit_verified": process.poll() is not None,
        "elapsed_ms": round(1000 * (time.monotonic() - started)),
        "stdout": stdout_path.read_bytes()[:65536].decode(errors="replace"),
        "stderr": stderr_path.read_bytes()[:65536].decode(errors="replace"),
        "output_truncated": stdout_path.stat().st_size > 65536
        or stderr_path.stat().st_size > 65536,
        "stdout_file": stdout_path.name,
        "stderr_file": stderr_path.name,
        "native_sandbox": True,
        "candidate_read_only": True,
    }
