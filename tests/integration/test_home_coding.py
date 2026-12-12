"""Exercise both normal Home adapters against the actual job ledger and sandbox."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from potbot.domain.errors import ScopeDeniedError


@pytest.mark.skipif(
    os.getenv("POTBOT_CODING_QUALIFY") != "1",
    reason="requires a workspace Linux runner and the installed pinned coding deployment",
)
def test_local_home_repair(app_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from potbot.api.ui_coding import BASE, register_coding_routes
    from potbot.controller.home_coding import HomeCoding
    from potbot.controller.job_runner import HostedJobRunner
    from potbot.models.hosted_policy import HostedPolicy
    from potbot.persistence.database import RepositoryStore
    from potbot.workspace_sandbox import load_workspace_sandbox

    scope = app_env.context
    sandbox = load_workspace_sandbox(app_env.db, scope)
    d = sandbox.path("repository") / "demo"
    d.mkdir()

    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Home",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "core.hooksPath=" + os.devnull,
                "-c",
                "core.autocrlf=false",
                *args,
            ],
            cwd=d,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (d / "calc.py").write_bytes(b"def add(a,b):\n    return a - b\n")
    (d / "test_calc.py").write_bytes(
        b"import unittest,calc\nclass TestCalc(unittest.TestCase):\n    def test_add(self): self.assertEqual(calc.add(2,3),5)\n    def test_negative(self): self.assertEqual(calc.add(-2,-1),-3)\n"
    )
    (d / "notes.txt").write_bytes(b"initial\n")
    git("add", ".")
    git("commit", "-qm", "Broken calculator")
    (d / "notes.txt").write_bytes(b"keep my edits\n")
    (d / "private.py").write_bytes(b"never include me\n")
    original = {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}
    repo = RepositoryStore(app_env.db).create(
        scope, name="Calculator", source_uri="workspace://repository/demo"
    )
    config = json.loads(Path(".potbot/service/providers.json").read_bytes())
    config["rules"] = [
        {**x, "roles": ["coding"]}
        for x in config["rules"]
        if x["model"] == "qwen2.5-coder:1.5b" and x["provider"] == "ollama"
    ]
    policy = HostedPolicy.from_dict(config)
    service = HomeCoding(app_env.db, policy)
    origin = "http://127.0.0.1:3100"
    app = FastAPI()

    def authenticate(value):
        assert value == "Bearer " + "test" * 9
        return scope

    register_coding_routes(app, service, authenticate, (origin,), scope.workspace_id)
    headers = {
        "Authorization": "Bearer " + "test" * 9,
        "X-Potbot-Workspace": str(scope.workspace_id),
        "Origin": origin,
        "X-Potbot-Expected-Principal": str(scope.principal_id),
    }
    with TestClient(app, headers=headers) as client:

        def post(action, **kwargs):
            response = client.post(BASE + "/" + action, json={"confirm": True, **kwargs})
            assert response.status_code == 200, response.text[:100]
            return response.json()

        assert client.get(BASE).json()["repositories"] == [
            {"id": str(repo["id"]), "name": "Calculator"}
        ]
        with pytest.raises(ScopeDeniedError):
            client.get(
                BASE, headers={"X-Potbot-Workspace": str(app_env.other_context.workspace_id)}
            )
        pre = post("preflight", repository=str(repo["id"]), tracked=False)
        assert pre["dirty"] and pre["editable"] == ["calc.py"]
        tracked = post("preflight", repository=str(repo["id"]), tracked=True)
        assert tracked["digest"] != pre["digest"] and tracked["editable"] == pre["editable"]
        request = {k: pre[k] for k in ("revision", "digest", "tracked", "repository")}
        request.update(
            run=str(uuid4()),
            goal="Repair add() so it adds two numbers.",
            acceptance="Positive and negative integer tests pass.",
            checks=["unittest"],
            model="auto",
        )
        result = post("start", **request)
        assert result["job"] == post("start", **request)["job"]
        runner = HostedJobRunner(
            service.jobs, None, coding=service, job_types=("coding.run",), lease_seconds=150
        )
        pause = post("pause", run=request["run"], job=result["job"])
        assert pause["pauseRequested"]
        stopped = runner.run_once(scope, "home-coding-test")
        assert stopped["state"] == "succeeded", (
            stopped["state"],
            stopped["error_code"],
            service.inspect(scope, UUID(request["run"]))["events"],
        )
        assert stopped["result"]["finish_reason"] == "paused"
        assert not client.get(BASE + "/runs/" + request["run"]).json()["result"]["usage"]
        resume = post("resume", run=request["run"], job=result["job"])
        assert resume["job"] != result["job"]
        runner = HostedJobRunner(
            service.jobs,
            None,
            coding=HomeCoding(app_env.db, policy),
            job_types=("coding.run",),
            lease_seconds=150,
        )
        job = runner.run_once(scope, "home-coding-test")
        data = client.get(BASE + "/runs/" + request["run"]).json()
        print(
            "Home result",
            job["state"],
            job["error_code"],
            data["stage"],
            data["result"].get("usage"),
            data["result"].get("diff"),
        )
        assert job["state"] == "succeeded" and data["stage"] == "review"
        proof = data["result"]
        assert not proof["baseline"][0]["passed"] and proof["reports"][0]["passed"]
        assert "calc.py" in proof["diff"] and "test_calc.py" not in proof["diff"]
        assert original == {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}
        assert runner.run_once(scope, "home-coding-test") is None
        assert client.get(BASE + "/runs/" + request["run"] + "/events?after=1").json()["events"]
        reopened = HomeCoding(app_env.db, policy)
        assert reopened.inspect(scope, UUID(request["run"]))["result"] == proof
        assert len([x for x in data["events"] if x["stage"] == "baseline"]) == 1
        from potbot.desktop_coding import request_coding, review_text
        from potbot.desktop_settings_client import NativeConnection, NativeSettingsClient

        def transport(method, url, headers, body):
            res = client.request(method, url, headers=headers, content=body)
            return res.status_code, res.content

        owner = (str(scope.workspace_id), str(scope.principal_id))
        native = NativeSettingsClient(
            NativeConnection(
                owner[0], "Home", "http://127.0.0.1:3400", "test" * 9, origin, owner[1]
            ),
            transport,
        )
        readback = request_coding("inspect", {"run": request["run"]}, owner, client=native)
        assert readback == data and proof["diff"] in review_text(readback)
        if os.getenv("POTBOT_CODING_DEMO_OUTPUT"):
            destination = sandbox.confine(sandbox.path("receipts") / "home.json", area="receipts")
            destination.write_text(json.dumps(data), encoding="utf-8")
