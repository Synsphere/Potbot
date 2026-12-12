"""Launch real stdio fixtures inside Bubblewrap. Simulations never spawn children."""

import os
from pathlib import Path

from potbot.tools.isolation import BubblewrapBackend, IsolationLaunch
from potbot.tools.sandbox_environment import guest_defaults

# Sentinel names and synthetic values only. Assertions must never print the
# real parent environment, even when run on a developer's workstation.
HOST_ONLY = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AZURE_CLIENT_SECRET",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "HF_TOKEN",
    "POTBOT_DSN",
    "POTBOT_ADMIN_DSN",
    "POTBOT_API_TOKEN",
    "DATABASE_URL",
    "PGPASSWORD",
    "PGPASSFILE",
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "GIT_ASKPASS",
    "GIT_CONFIG_GLOBAL",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "VIRTUAL_ENV",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "BASH_ENV",
    "ENV",
    "NODE_OPTIONS",
    "NPM_TOKEN",
    "PIP_INDEX_URL",
    "RUBYOPT",
    "PERL5OPT",
    "JAVA_TOOL_OPTIONS",
    "DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "USERPROFILE",
    "APPDATA",
    "WSLENV",
    "WSL_INTEROP",
    "UNRECOGNIZED_HOST_VARIABLE",
)
SENTINEL = "potbot-host-only-51c764"


def poison_host(monkeypatch):
    for name in (
        *HOST_ONLY,
        "HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
        "PATH",
        "PWD",
        "LANG",
        "USER",
        "LOGNAME",
    ):
        monkeypatch.setenv(name, SENTINEL)
    monkeypatch.setenv("WSLENV", "OPENAI_API_KEY:GITHUB_TOKEN:POTBOT_DSN")


class FixtureSandbox(BubblewrapBackend):
    def prepare(self, **kwargs):
        kwargs["read_only_roots"] = (Path(__file__).resolve().parent,)
        return super().prepare(**kwargs)


def simulated_launch(argv, status_fd, *, shared=True):
    """For tests with a recording Popen substitute. Never executable as a real sandbox."""
    fd = os.dup(status_fd)
    return IsolationLaunch(
        (
            "/usr/bin/prlimit",
            "--as=1",
            "--cpu=1",
            "--fsize=1",
            "--nofile=1",
            "--",
            "/usr/bin/bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            *(("--clearenv", "--setenv", "PATH", "/usr/bin:/bin") if shared else guest_defaults()),
            "--chdir",
            "/fixture",
            "--seccomp",
            str(fd),
            "--json-status-fd",
            str(status_fd),
            "--",
            *argv,
        ),
        (fd, status_fd),
        "b" * 64,
    )
