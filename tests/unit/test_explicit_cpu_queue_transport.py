import json
from dataclasses import replace

import httpx
import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import ModelTarget
from potbot.evaluation.agentic_ollama_transport import generate_ollama, transport_profile
from potbot.evaluation.fork_benchmark import _packet
from potbot.evaluation.qualification_queue import Trial

D = "a" * 64


def target():
    return ModelTarget(
        "qwen",
        "qwen3.5:0.8b",
        "loopback_ollama_v1",
        ("synthesis",),
        "sha256:" + D,
        base_url="http://127.0.0.1:11451/api",
    )


def call(before, after):
    calls = []
    seen = 0

    def handler(req):
        nonlocal seen
        path = req.url.path
        calls.append((path, json.loads(req.content) if req.content else None))
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": target().model, "digest": D}]})
        if path == "/api/ps":
            seen += 1
            return httpx.Response(200, json={"models": before if seen == 1 else after})
        return httpx.Response(
            200,
            json={
                "model": target().model,
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "1"},
                "prompt_eval_count": 10,
                "eval_count": 1,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        result = generate_ollama(
            target(), _packet(target(), "Synthetic task", "System"), c, cpu_only=True
        )
    return result, calls


def resident(vram):
    return {"name": target().model, "digest": D, "size_vram": vram}


def test_cpu_explicit_controls_and_versioned_receipt():
    result, calls = call([], [resident(0)])
    assert [p for p, _ in calls] == ["/api/tags", "/api/ps", "/api/chat", "/api/ps"]
    opts = calls[2][1]["options"]
    assert opts["num_gpu"] == 0 and opts["num_thread"] == 2
    assert result.origin == "ollama-native-cpu-v2-stop"
    assert transport_profile(cpu_only=True)["schema"] != transport_profile()["schema"]
    assert "num_gpu" not in transport_profile()


@pytest.mark.parametrize(
    "before,after",
    [
        ([resident(32)], [resident(0)]),
        ([], [resident(32)]),
        ([], [resident(True)]),
        ([], [resident(0), {"name": "other", "digest": D, "size_vram": 0}]),
        ([{"name": "other", "digest": D, "size_vram": 0}], [resident(0)]),
    ],
)
def test_cpu_rejects_foreign_or_gpu_residency(before, after):
    with pytest.raises(InvalidInputError):
        call(before, after)


def test_cpu_queue_identity_separate_and_roster_parse():
    a = Trial(target(), "extraction", "simple")
    b = replace(a, device="cpu")
    assert a.identity != b.identity and a.configuration_id != b.configuration_id
    assert (
        Trial.from_dict(
            {
                "target": {
                    "id": "qwen",
                    "model": target().model,
                    "backend": target().backend,
                    "roles": ["synthesis"],
                    "revision": target().revision,
                    "base_url": target().base_url,
                },
                "role": "extraction",
                "difficulty": "simple",
                "device": "cpu",
            }
        ).device
        == "cpu"
    )
    with pytest.raises(InvalidInputError):
        Trial(
            replace(target(), backend="loopback_openai", base_url="http://127.0.0.1:11451/v1"),
            "extraction",
            "simple",
            device="cpu",
        )
