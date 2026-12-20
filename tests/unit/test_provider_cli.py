"""Exercise Potbot's native operator path without a hosted account or real vault."""

from __future__ import annotations

import io
import json
import sys

import httpx
import pytest
from flowproviders import list_providers

from potbot.api.ui_api_setup import ApiSetupCredentials
from potbot.cli import main
from potbot.models import provider_cli
from potbot.service_credentials import ServiceCredentials


class Vault:
    profile = "fixture"

    def __init__(self):
        self.values = {}
        self.reads = []

    def get(self, key):
        self.reads.append(key)
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value


@pytest.fixture
def command(monkeypatch, capsys):
    store = Vault()
    credentials = ServiceCredentials(environment={}, store=store)
    monkeypatch.setattr(provider_cli, "ServiceCredentials", lambda: credentials)
    exchanges = []

    def send(client, request, **kwargs):
        assert exchanges, f"Unexpected HTTP request to {request.url.host}"
        callback = exchanges.pop(0)
        response = callback(request)
        response.request = request
        return response

    monkeypatch.setattr(httpx.Client, "send", send)

    def invoke(*args, body=None, approval=None, code=0):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
        options = ["--approve-disclosure-and-cost", approval] if approval else []
        status = main(["providers", *args, *options])
        out, err = capsys.readouterr()
        assert status == code, (out, err)
        assert "test-secret" not in out + err
        return json.loads(out or err)

    yield invoke, exchanges, store, ApiSetupCredentials(credentials)
    assert not exchanges


def test_full_catalog_and_selection_never_resolve_credentials(command):
    invoke, _, store, _ = command
    records = invoke("catalog")
    assert {r["id"]: tuple(r["operations"]) for r in records} == {
        s.id: s.operations for s in list_providers()
    }
    assert len({offer["id"] for r in records for offer in r["routes"]}) == 109
    assert all("model_3d" in r["operations"] for r in invoke("catalog", "--operation", "model_3d"))
    for record in records:
        plan = invoke("plan", record["id"])
        assert plan["provider"] == record["id"]
        if record["adapter"] in {"external", "retired"}:
            assert not plan["executable"]
    assert not any(k.startswith("providers.") for k in store.reads)


def test_disclosure_is_bound_to_prompt_model_file_profile_and_saved_destination(command):
    invoke, queue, store, setup = command
    endpoint = "http://127.0.0.1:11438"
    setup.configure("ollama-local", {"endpoint_url": endpoint}, confirm=True, replace=False)
    store.reads.clear()
    args = ["submit", "ollama-local"]
    body = {
        "operation": "chat",
        "model": "test",
        "inputs": {"prompt": "private test"},
        "files": {"image": {"filename": "img.png", "base64": "YWJj", "mime_type": "image/png"}},
    }
    preview = invoke(*args, body=body)
    assert not preview["dispatched"] and "private test" not in json.dumps(preview)
    for change in [{"model": "other"}, {"inputs": {"prompt": "different"}}, {"files": {}}]:
        assert (
            invoke(*args, body={**body, **change}, approval=preview["approval"], code=2)["error"]
            == "scope_denied"
        )
    store.profile = "another"
    invoke(*args, body=body, approval=preview["approval"], code=2)
    store.profile = "fixture"
    store.values["provider_options.ollama-local"] = json.dumps({"endpoint_url": endpoint + "1"})
    invoke(*args, body=body, approval=preview["approval"], code=2)
    assert "providers.ollama-local" not in store.reads
    store.values["provider_options.ollama-local"] = json.dumps({"endpoint_url": endpoint})

    def chat(req):
        assert str(req.url) == endpoint + "/api/chat"
        assert "authorization" not in req.headers
        assert json.loads(req.content)["messages"][-1]["images"] == ["YWJj"]
        return httpx.Response(200, json={"message": {"content": "passed"}, "done": True})

    queue.append(chat)
    result = invoke(*args, body=body, approval=preview["approval"])["result"]
    assert result["output"]["message"]["content"] == "passed"


def test_model_metadata_and_native_requests_use_existing_vault(command):
    invoke, queue, store, setup = command
    setup.put("groq", "test-secret", confirm=True, replace=False)

    def models(req):
        assert req.method == "GET" and req.url.path == "/openai/v1/models"
        assert req.headers["authorization"] == "Bearer test-secret"
        return httpx.Response(200, json={"data": [{"id": "sample"}]})

    queue.append(models)
    assert invoke("models", "groq")[0]["id"] == "sample"
    body = {
        "operation": "chat",
        "model": "sample",
        "inputs": {"prompt": "hello"},
        "parameters": {"max_tokens": 10},
    }
    args = ["submit", "groq"]
    approval = invoke(*args, body=body)["approval"]

    def chat(req):
        assert req.url.path == "/openai/v1/chat/completions"
        assert json.loads(req.content)["max_tokens"] == 10
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "hello"}}], "usage": {"total_tokens": 7}}
        )

    queue.append(chat)
    assert invoke(*args, body=body, approval=approval)["result"]["usage"]["total_tokens"] == 7
    queue.append(lambda req: httpx.Response(403, json={"message": "private test-secret"}))
    assert invoke(*args, body=body, approval=approval, code=2) == {"error": "model_unavailable"}


def test_job_resume_cancel_and_download_use_distinct_permissions(command, tmp_path):
    invoke, queue, store, _ = command
    store.set("providers.replicate", "test-secret")
    item = {"operation": "image_generation", "model": "owner/model", "inputs": {"prompt": "tree"}}

    def execute(action, body, response):
        approval = invoke(action, "replicate", body=body)["approval"]
        queue.append(response)
        return invoke(action, "replicate", body=body, approval=approval)

    def submit(req):
        assert req.method == "POST" and req.url.path == "/v1/models/owner/model/predictions"
        return httpx.Response(201, json={"id": "job-1", "status": "starting"})

    pending = execute("submit", item, submit)
    assert pending["result"]["job_id"] == "job-1"
    invoke("poll", "fal", body=pending, code=2)
    approval = invoke("poll", "replicate", body=pending)["approval"]
    invoke("cancel", "replicate", body=pending, approval=approval, code=2)

    def cancel(req):
        assert req.url.path == "/v1/predictions/job-1/cancel"
        return httpx.Response(200, json={})

    assert execute("cancel", pending, cancel)["result"]["metadata"]["cancellation_requested"]

    def poll(req):
        assert req.method == "GET" and req.url.path == "/v1/predictions/job-1"
        return httpx.Response(
            200,
            json={
                "id": "job-1",
                "status": "succeeded",
                "output": ["https://cdn.example.org/out.png"],
            },
        )

    done = execute("poll", pending, poll)
    assert done["result"]["status"] == "succeeded"
    args = ["download", "replicate", "0", str(tmp_path / "result.png")]
    invoke(*args, body=done, code=2)

    def download(req):
        assert req.url.host == "cdn.example.org" and "authorization" not in req.headers
        return httpx.Response(200, content=b"test bytes")

    queue.append(download)
    invoke(*args, "--allow-host", "cdn.example.org", body=done)
    assert (tmp_path / "result.png").read_bytes() == b"test bytes"


@pytest.mark.parametrize("provider", [s.id for s in list_providers() if s.adapter == "mcp"])
def test_mcp_inventory_and_explicit_call(command, provider):
    invoke, queue, store, _ = command
    store.set("providers." + provider, "test-secret")
    methods = []

    def respond(req):
        assert req.headers["authorization"] == "Bearer test-secret"
        msg = json.loads(req.content)
        method = msg["method"]
        methods.append(method)
        if method == "notifications/initialized":
            return httpx.Response(202)
        result = {
            "initialize": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test", "version": "1"},
            },
            "tools/list": {"tools": [{"name": "test", "inputSchema": {"type": "object"}}]},
            "tools/call": {"content": [{"type": "text", "text": "ok"}]},
        }[method]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})

    queue.extend([respond] * 6)
    assert invoke("tools", provider)[0]["name"] == "test"
    body = {"operation": "tool_call", "inputs": {"name": "test", "arguments": {}}}
    approval = invoke("submit", provider, body=body)["approval"]
    assert (
        invoke("submit", provider, body=body, approval=approval)["result"]["status"] == "succeeded"
    )
    assert methods == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "initialize",
        "notifications/initialized",
        "tools/call",
    ]


@pytest.mark.parametrize(
    "body",
    [
        b'{"operation":"chat","operation":"embeddings"}',
        {"operation": "chat", "timeout_seconds": 301},
        {"operation": "chat", "api_key": "hidden"},
        {"operation": "chat", "files": {"x": {"path": "/etc/passwd"}}},
        {"operation": "image_generation"},
        {"operation": "chat", "inputs": {"x": float("nan")}},
    ],
)
def test_invalid_requests_never_touch_transport_or_key(command, body):
    invoke, _, store, _ = command
    invoke("submit", "groq", body=body, code=2)
    assert store.reads == []


def test_media_endpoint_is_approved_separately_from_the_native_payload(command):
    invoke, queue, store, setup = command
    setup.configure(
        "firefly", {"api_key": "test-secret", "client_id": "client"}, confirm=True, replace=False
    )
    args = ["submit", "firefly"]
    body = {
        "operation": "image_edit",
        "endpoint": "/v3/images/fill-async",
        "inputs": {"prompt": "tree"},
    }
    preview = invoke(*args, body=body)
    assert preview["endpoint"] == body["endpoint"]
    invoke(
        *args,
        body={**body, "endpoint": "/v3/images/expand-async"},
        approval=preview["approval"],
        code=2,
    )
    invoke(*args, body={**body, "endpoint": "https://elsewhere.example"}, code=2)
    invalid = {**body, "endpoint": "/unregistered"}
    signature = invoke(*args, body=invalid)["approval"]
    store.reads.clear()
    invoke(*args, body=invalid, approval=signature, code=2)
    assert "providers.firefly" not in store.reads

    def respond(req):
        assert req.url.path == body["endpoint"] and req.headers["x-api-key"] == "client"
        assert json.loads(req.content) == body["inputs"]
        return httpx.Response(429, json={})

    queue.append(respond)
    invoke(*args, body=body, approval=preview["approval"], code=2)
