"""Isolated user-owned scratch paths for every pytest file and directory."""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

import pytest

from potbot.tools.temporary import TemporaryDirectory, create_directory

_FACTORY = pytest.StashKey["WorkspaceTempFactory"]()


class WorkspaceTempFactory:
    """The public getbasetemp/mktemp fixture contract without mkdir(0700) on Windows."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def getbasetemp(self) -> Path:
        return self.root

    def mktemp(self, basename: str, numbered: bool = True) -> Path:
        if (
            not isinstance(basename, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", basename)
            or basename in {".", ".."}
        ):
            raise ValueError("Temporary basename must be a bounded relative path component")
        if numbered:
            return Path(TemporaryDirectory(prefix=basename + "-", dir=self.root).name)
        path = self.root / basename
        path.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        return path


def _shutdown_test_application() -> None:
    qt = sys.modules.get("PySide6.QtCore")
    if qt is None:
        return
    app = qt.QCoreApplication.instance()
    if app is None:
        return
    assert qt.QThread.currentThread() == app.thread()
    assert qt.QThreadPool.globalInstance().waitForDone(6000), "Qt test workers still running"
    qt.QCoreApplication.sendPostedEvents(None, qt.QEvent.Type.DeferredDelete)
    app.shutdown()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    # Tests never start a real account-wide tray or archive private outputs.
    # Suppressing publication alone still allows entrypoints to elect a tray.
    previous = {name: os.environ.get(name) for name in ("POTBOT_VIBEFLOW", "VIBEFLOW_MOVES")}
    for name in previous:
        os.environ[name] = "0"

    def restore_vibeflow() -> None:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    config.add_cleanup(restore_vibeflow)
    supplied = config.option.basetemp
    configured = os.environ.get("POTBOT_TEMP_ROOT")
    checkout = Path(__file__).parent.resolve()
    checkout_key = hashlib.sha256(str(checkout).casefold().encode("utf-8")).hexdigest()[:12]
    # Linux AF_UNIX paths are capped at 108 bytes. GitHub's long checkout path
    # plus two private fixture generations can exceed that bound. On CI only,
    # place the still-unique, mode-0700 scratch tree directly under /tmp.
    # Explicit --basetemp and POTBOT_TEMP_ROOT always take precedence.
    parent = (
        Path(supplied).absolute()
        if supplied
        else Path(configured).absolute()
        if configured
        else Path("/tmp")
        if os.name == "posix" and os.environ.get("GITHUB_ACTIONS") == "true"
        else Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        / "potbot"
        / "pytest-tmp"
        if os.name == "nt"
        else checkout / ".potbot" / "temporary"
    )
    parent = create_directory(parent)
    # Windows needs the checkout identity because all worktrees share the
    # project LocalAppData parent. Linux CI already uses /tmp and AF_UNIX has a
    # 108-byte path ceiling, so keep that unique prefix deliberately short.
    owner_prefix = f"potbot-pytest-{checkout_key}-" if os.name == "nt" else "potbot-pytest-"
    owner = TemporaryDirectory(prefix=owner_prefix, dir=parent)
    base = create_directory(Path(owner.name) / "run")
    config.option.basetemp = str(Path(supplied).absolute() if supplied else base)
    config.stash[_FACTORY] = WorkspaceTempFactory(base)
    # Cache writes must inherit the same tested parent ACL, including v/cache.
    cache = create_directory(Path(owner.name) / "cache" / "v" / "cache").parents[1]
    config._inicache["cache_dir"] = str(cache)
    config.add_cleanup(owner.cleanup)
    # Qt tests share a process-wide application. Drain pending widget deletions
    # on its owner thread before Python starts unloading native extensions.
    # Embedded pytest runs can borrow an application's event loop.
    qt = sys.modules.get("PySide6.QtCore")
    if qt is None or qt.QCoreApplication.instance() is None:
        config.add_cleanup(_shutdown_test_application)


@pytest.fixture(scope="session")
def tmp_path_factory(request: pytest.FixtureRequest) -> WorkspaceTempFactory:
    return request.config.stash[_FACTORY]


@pytest.fixture
def tmp_path(tmp_path_factory: WorkspaceTempFactory, request: pytest.FixtureRequest) -> Path:
    name = re.sub(r"[^A-Za-z0-9._-]", "_", request.node.name)[:12] or "test"
    return tmp_path_factory.mktemp(name)
