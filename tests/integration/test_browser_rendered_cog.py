"""Real PostgreSQL Cog receipts connected to actual rendered Chromium commands.

Only the Xpra transport/launch boundary is replaced by a test-owned headless
browser. No native sandbox, operator lease, Xpra or live account is qualified.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from uuid import UUID

import pytest

from potbot.cogs.browser import ACT, CAPTURE, OBSERVE
from potbot.domain.errors import ScopeDeniedError
from tests.integration.test_browser_controller_provenance import configured, events, invoke
from tests.unit.test_browser_cogs_s37 import SESSION, Apps, request

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        os.environ.get("POTBOT_RUN_RENDERED_COG") != "1",
        reason="explicit rendered Cog integration was not requested",
    ),
]

URL = "https://potbot.invalid/cog-fixture"
WORKER = Path(__file__).resolve().parents[1] / "browser/rendered_cog_fixture_worker.py"


class RenderedApps(Apps):
    """Test-only bounded stdio transport into a separate rendered worker."""

    def __init__(self, actor):
        super().__init__(actor)
        python = os.environ.get("POTBOT_RENDERED_COG_PYTHON", sys.executable)
        self.proc = subprocess.Popen(
            [python, "-u", str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=WORKER.parents[2],
        )
        self.responses = queue.Queue()
        self.sequence = 0
        self.reader = threading.Thread(target=self._reader, daemon=True)
        self.reader.start()
        try:
            response = self.responses.get(timeout=30)
            assert response["ready"] is True and response["browser"]
        except BaseException:
            self.close()
            raise

    def _reader(self):
        assert self.proc.stdout is not None
        while line := self.proc.stdout.readline(1_500_001):
            if len(line) > 1_500_000:
                self.responses.put({"error": "oversize fixture reply"})
                return
            self.responses.put(json.loads(line))

    def call(self, **body):
        self.sequence += 1
        assert self.proc.stdin is not None
        data = (json.dumps({"id": self.sequence, **body}) + "\n").encode()
        assert len(data) <= 4096
        self.proc.stdin.write(data)
        self.proc.stdin.flush()
        reply = self.responses.get(timeout=20)
        assert reply["id"] == self.sequence
        return reply["result"]

    def browser_command(self, session, command):
        assert session == SESSION
        self.commands.append((session, command))
        if self.fenced:
            raise RuntimeError("test worker is fenced")
        return self.call(command=command)

    def verify(self):
        return self.call(verify_fixture=True)

    def close(self):
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        try:
            assert self.proc.wait(timeout=20) == 0
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            raise
        finally:
            self.reader.join(5)
            if self.proc.stdout is not None:
                self.proc.stdout.close()


def synthetic_repository_setup(app_env, _tmp_path):
    """Publish only known synthetic bytes; no unrelated coding sandbox claim."""
    from potbot.persistence.artifacts import ArtifactStore, LocalArtifactBackend
    from potbot.tools.repository import RepositoryStateStore
    from potbot.tools.repository_snapshot import SnapshotProfile, _entry, _snapshot
    from tests.integration.test_repository_states import environment

    artifacts = ArtifactStore(app_env.db, LocalArtifactBackend(app_env.artifact_root))
    snapshot = _snapshot(
        [_entry("fixture.txt", 0o644, b"synthetic browser fixture", "file")],
        "1" * 40,
        "2" * 40,
        "committed",
        SnapshotProfile(),
        {},
    )
    env = environment(app_env)
    states = RepositoryStateStore(app_env.db, artifacts)
    with app_env.db.transaction(app_env.context) as connection:
        state = states.publish_in_transaction(
            connection, app_env.context, app_env.repository_id, env, snapshot
        )
    return None, artifacts, states, env, state, None


def verify_receipt(fixture, run, outcome):
    receipt = outcome.value.value
    history = events(fixture, run)
    assert history[0]["stage"] == "started" and history[-1]["stage"] == "completed"
    assert sum(row["stage"] == "completed" for row in history) == 1
    for previous, current in zip(history[:-1], history[1:], strict=True):
        assert current["parent_event_id"] == previous["id"]
    for prefix in ("observation", "manifest"):
        raw = fixture.artifacts.read(fixture.app.context, UUID(receipt[prefix + "_artifact_id"]))
        assert hashlib.sha256(raw).hexdigest() == receipt[prefix + "_sha256"]
    manifest = json.loads(
        fixture.artifacts.read(fixture.app.context, UUID(receipt["manifest_artifact_id"]))
    )
    assert manifest["invocation_id"] == str(run.invocation_id)
    assert manifest["workspace_id"] == str(fixture.app.context.workspace_id)
    assert manifest["session_id"] == SESSION
    assert receipt["preview"] is None and "base64" not in json.dumps(receipt)
    terminal = history[-1]
    output = fixture.artifacts.read(
        fixture.app.context, UUID(terminal["output_artifact_ref"].removeprefix("artifact:"))
    )
    assert hashlib.sha256(output).hexdigest() == terminal["output_sha256"]
    assert json.loads(output)["cog_receipt"] == outcome.receipt.to_dict()
    return receipt


def test_actual_rendered_action_through_sealed_browser_cogs(app_env, tmp_path):
    apps = RenderedApps(app_env.context)
    try:
        fixture = configured(
            app_env, tmp_path, apps_factory=lambda _: apps, setup_factory=synthetic_repository_setup
        )
        commands = [
            (ACT, {"op": "navigate", "url": URL}),
            (OBSERVE, {"op": "accessibility"}),
            (CAPTURE, {"op": "sample", "image": True}),
            (
                ACT,
                {
                    "op": "role.fill",
                    "role": "textbox",
                    "name": "Report title",
                    "text": "SYNTHETIC REPORT",
                },
            ),
            (ACT, {"op": "role.click", "role": "button", "name": "Apply"}),
            (OBSERVE, {"op": "accessibility"}),
            (CAPTURE, {"op": "sample", "image": True}),
        ]
        captures, observations = [], []
        for signature, cmd in commands:
            run, outcome = invoke(fixture, signature, cmd)
            receipt = verify_receipt(fixture, run, outcome)
            raw = fixture.artifacts.read(app_env.context, UUID(receipt["observation_artifact_id"]))
            if signature == OBSERVE:
                observations.append(json.loads(raw))
            if signature == CAPTURE:
                jpeg = fixture.artifacts.read(app_env.context, UUID(receipt["image_artifact_id"]))
                assert jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")
                assert len(jpeg) > 1000
                assert hashlib.sha256(jpeg).hexdigest() == receipt["image_sha256"]
                captures.append(receipt["image_sha256"])
        assert captures[0] != captures[1]
        assert "WAITING" in json.dumps(observations[0])
        assert "APPLIED SYNTHETIC REPORT" in json.dumps(observations[1])
        assert apps.verify()["receipts"] == [{"trusted": True, "value": "SYNTHETIC REPORT"}]
        before = len(apps.commands)
        with pytest.raises(ScopeDeniedError):
            invoke(fixture, signature, cmd, run=run)
        with pytest.raises(ScopeDeniedError):
            fixture.service.dispatch(
                "observe", request({"op": "state"}, "b" * 32), run.invocation_id, app_env.context
            )
        assert len(apps.commands) == before == len(commands)
        assert apps.verify()["receipts"] == [{"trusted": True, "value": "SYNTHETIC REPORT"}]
        assert URL in apps.verify()["requests"]
        assert not apps.fenced
    finally:
        apps.close()
