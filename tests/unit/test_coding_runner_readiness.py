"""Coding runner admission diagnostics don't grant or imply runtime qualification."""

import subprocess
import sys

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.coding_sandbox import (
    _BOOT,
    _MOUNT_UNAVAILABLE,
    CodingRunnerUnavailableError,
    coding_runner_assignment,
    coding_transport_failure,
)


@pytest.mark.parametrize(
    ("platform", "assignment", "state", "blocked"),
    [
        ("win32", None, "runner_assignment_missing", True),
        ("win32", "bad /path", "runner_assignment_invalid", True),
        ("win32", "Dedicated-Linux", "explicit_assignment_unverified", False),
        ("linux", None, "native_linux_unverified", False),
        ("darwin", None, "runner_platform_unsupported", True),
    ],
)
def test_assignment_is_not_qualification(platform, assignment, state, blocked):
    assert coding_runner_assignment(platform, assignment) == {
        "state": state,
        "blocked": blocked,
        "preflight_required": True,
    }


def test_missing_boot_artifact_returns_fixed_sanitized_reason(tmp_path):
    result = subprocess.run(
        [sys.executable, "-IB", "-c", _BOOT, "tmp/absent/worker.pyz", "0" * 64],
        cwd=tmp_path,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 3
    assert result.stderr.strip() == _MOUNT_UNAVAILABLE
    assert not result.stdout
    with pytest.raises(CodingRunnerUnavailableError) as error:
        coding_transport_failure(result.returncode, result.stderr)
    assert error.value.reason_code == "runner_workspace_mount_unavailable"


def test_untrusted_or_unrecognized_error_never_forwarded():
    for output in (b"private path", _MOUNT_UNAVAILABLE + b" private path"):
        with pytest.raises(CapabilityUnavailableError) as error:
            coding_transport_failure(3, output)
        assert not isinstance(error.value, CodingRunnerUnavailableError)
        assert "private path" not in str(error.value)
    coding_transport_failure(0, b"")


def test_authenticated_coding_preflight_returns_safe_reason():
    from types import SimpleNamespace
    from uuid import uuid4

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from potbot.api.ui_coding import BASE, register_coding_routes
    from potbot.domain.auth import WorkspaceContext

    context = WorkspaceContext(uuid4(), uuid4())
    origin = "http://127.0.0.1:3100"

    def blocked(*args):
        raise CodingRunnerUnavailableError("runner_workspace_mount_unavailable")

    app = FastAPI()
    register_coding_routes(
        app, SimpleNamespace(preflight=blocked), lambda _: context, (origin,), context.workspace_id
    )
    with TestClient(app) as client:
        response = client.post(
            BASE + "/preflight",
            headers={
                "Authorization": "Bearer synthetic",
                "Origin": origin,
                "X-Potbot-Workspace": str(context.workspace_id),
                "X-Potbot-Expected-Principal": str(context.principal_id),
            },
            json={"confirm": True, "repository": str(uuid4()), "tracked": False},
        )
    assert response.status_code == 503
    assert response.json()["error"] == {
        "code": "capability_unavailable",
        "message": "The required capability is unavailable.",
        "retryable": False,
        "reason_code": "runner_workspace_mount_unavailable",
    }
