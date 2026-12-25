"""Separate the trusted launcher environment from settings inside the guest."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError


def launcher_environment() -> dict[str, str]:
    """Fresh values for prlimit, Bubblewrap and monitor helpers on every dispatch."""
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def windows_launcher_environment() -> dict[str, str]:
    """Ask Windows for its directory. WSLENV and the caller's PATH must not cross."""
    if sys.platform != "win32":
        raise CapabilityUnavailableError("A Windows system directory requires Windows")
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer, len(buffer))
    if not 0 < length < len(buffer) or not Path(buffer.value).is_absolute():
        raise CapabilityUnavailableError("Cannot establish the Windows system directory")
    root = buffer.value
    return {"SystemRoot": root, "WINDIR": root, "PATH": str(Path(root) / "System32")}


def guest_defaults() -> tuple[str, ...]:
    """Bubblewrap clears the environment before installing its own guest defaults."""
    values = {
        **launcher_environment(),
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "TMP": "/tmp",
        "TEMP": "/tmp",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    return (
        "--clearenv",
        *(arg for key, value in values.items() for arg in ("--setenv", key, value)),
    )


def valid_environment_options(
    options: tuple[str, ...], *, shared: bool, private_browser: bool = False
) -> bool:
    """The backend cannot smuggle additional settings through an options file."""
    if options.count("--clearenv") != 1 or "--args" in options or "--unsetenv" in options:
        return False
    start = options.index("--clearenv")
    if "--setenv" in options[:start]:
        return False
    if not shared:
        return options[start:] == guest_defaults()
    # Shared images build their own paths and per-agent display bindings.
    from potbot.tools.model_cache_routes import MODEL_ENV

    allowed = MODEL_ENV.keys() | {
        "HOME",
        "PATH",
        "TMPDIR",
        "LANG",
        "TERM",
        "SHELL",
        "POTBOT_AI_CONFIG",
        "POTBOT_AI_HISTORY",
        "POTBOT_AGENT_LOG_DIR",
        "POTBOT_SHARED_TOOLS",
        "POTBOT_TOOL_CHECKOUT",
        "POTBOT_TOOL_ENVIRONMENT",
        "VIRTUAL_ENV",
        "XDG_CACHE_HOME",
        "PYTHONDONTWRITEBYTECODE",
        "PIP_CACHE_DIR",
        "UV_CACHE_DIR",
        "npm_config_cache",
        "CARGO_HOME",
        "POTBOT_BROWSER_CONNECT_SOCKET",
        "POTBOT_BROWSER_CONNECT_TOKEN_FILE",
        "DISPLAY",
        "XAUTHORITY",
    }
    if private_browser:
        # Only the final exact-recipe/private-mount verifier sets this flag.
        allowed = allowed | {"XDG_CONFIG_HOME"}
    entries = options[start + 1 :]
    return (
        bool(entries)
        and len(entries) % 3 == 0
        and all(
            entries[i] == "--setenv"
            and entries[i + 1] in allowed
            and (
                entries[i + 1] != "XDG_CONFIG_HOME"
                or (private_browser and entries[i + 2] == "/home/.tmp/.potbot-browser-home/config")
            )
            for i in range(0, len(entries), 3)
        )
    )


_PATHS = frozenset(
    {
        "HOME",
        "TMPDIR",
        "TMP",
        "TEMP",
        "XDG_CACHE_HOME",
        "HF_HOME",
        "HUGGINGFACE_HUB_CACHE",
        "TRANSFORMERS_CACHE",
        "TORCH_HOME",
        "UV_CACHE_DIR",
        "PIP_CACHE_DIR",
        "CARGO_HOME",
        "npm_config_cache",
        "POTBOT_WORKSPACE_SANDBOX",
    }
)
_SETTINGS = frozenset(
    {
        "LANG",
        "LC_ALL",
        "TZ",
        "PYTHONUNBUFFERED",
        "NO_COLOR",
        "HF_HUB_OFFLINE",
        "TRANSFORMERS_OFFLINE",
        "TOKENIZERS_PARALLELISM",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
    }
)


def checked_settings(
    values: Mapping[str, str], root: Path, *, credential: bool = False
) -> dict[str, str]:
    """Copy first so later mutation cannot change the admitted values."""
    if not isinstance(values, Mapping) or len(values) > 128:
        raise InvalidInputError("Invalid sandbox environment")
    result = dict(values)
    for key, value in result.items():
        if (
            type(key) is not str
            or type(value) is not str
            or "\0" in value
            or len(value.encode("utf-8")) > 65536
        ):
            raise InvalidInputError("Invalid sandbox environment entry")
        if credential:
            # Only controller-resolved references enter this channel. Never
            # let a credential redefine startup, search paths or worker controls.
            if (
                not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", key)
                or not value
                or key in _PATHS | _SETTINGS | frozenset(guest_defaults()[2::3])
                or key.startswith(
                    ("LD_", "DYLD_", "PYTHON", "BASH_", "GIT_", "POTBOT_", "WSL", "XDG_")
                )
                or key
                in {
                    "ENV",
                    "SHELLOPTS",
                    "BASHOPTS",
                    "SHELL",
                    "NODE_OPTIONS",
                    "PERL5OPT",
                    "RUBYOPT",
                    "JAVA_TOOL_OPTIONS",
                    "JDK_JAVA_OPTIONS",
                    "_JAVA_OPTIONS",
                    "GCONV_PATH",
                    "LOCPATH",
                    "HTTP_PROXY",
                    "HTTPS_PROXY",
                    "ALL_PROXY",
                    "NO_PROXY",
                    "SSH_AUTH_SOCK",
                    "DISPLAY",
                    "XAUTHORITY",
                }
            ):
                raise InvalidInputError("Invalid sandbox credential binding")
        elif key in _PATHS:
            path = Path(value)
            if (
                not path.is_absolute()
                or not path.is_relative_to(root)
                or path.resolve() != path
                or (key == "POTBOT_WORKSPACE_SANDBOX" and path != root)
            ):
                raise InvalidInputError("Sandbox environment path outside the active workspace")
        elif key not in _SETTINGS or not re.fullmatch(r"[a-zA-Z0-9_./+@:-]{0,128}", value):
            raise InvalidInputError("Unapproved sandbox environment setting")
    return result


def environment_fd(settings: Mapping[str, str]) -> int:
    """Give Bubblewrap sealed, NUL-delimited --setenv options without logging values."""
    if not hasattr(os, "memfd_create") or not hasattr(os, "MFD_ALLOW_SEALING"):
        raise CapabilityUnavailableError("Private sandbox environment transport unavailable")
    import fcntl

    raw = b"".join(
        b"--setenv\0" + key.encode("ascii") + b"\0" + value.encode("utf-8") + b"\0"
        for key, value in settings.items()
    )
    fd = os.memfd_create("potbot-environment", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        if os.write(fd, raw) != len(raw):
            raise CapabilityUnavailableError("Incomplete sandbox environment")
        os.lseek(fd, 0, os.SEEK_SET)
        fcntl.fcntl(
            fd,
            fcntl.F_ADD_SEALS,
            fcntl.F_SEAL_SEAL | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE,
        )
        return fd
    except BaseException:
        os.close(fd)
        raise
