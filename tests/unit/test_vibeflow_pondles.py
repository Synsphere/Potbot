"""Model-free tests of the host adapter, without touching an actual user tray."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot import vibeflow
from potbot.tools.secrets import CaptureRedactor


@pytest.fixture
def publisher(monkeypatch):
    monkeypatch.delenv("POTBOT_VIBEFLOW", raising=False)
    monkeypatch.delenv("POTBOT_PONDLE_TEXT", raising=False)
    monkeypatch.delenv("VIBEFLOW_MOVES", raising=False)
    monkeypatch.delenv("VIBEFLOW_PONDLES", raising=False)
    events = []
    monkeypatch.setattr(
        vibeflow,
        "import_module",
        lambda _: SimpleNamespace(publish_pondle=lambda **fields: events.append(fields) or True),
    )
    return events


def result(**overrides):
    return (
        dict(
            result_id=uuid4(),
            provider="fixture",
            model="reasoner",
            role="reasoning",
            source="hosted",
            finish_reason="stop",
            text="Answer",
            completed_ns=123,
            usage={"input_tokens": 3, "output_tokens": 4},
        )
        | overrides
    )


def test_publish_normal_result(publisher):
    fields = result()
    assert vibeflow.publish_result(**fields)
    assert publisher == [
        {
            "result_id": fields["result_id"].hex,
            "model": "reasoner",
            "provider": "fixture",
            "role": "reasoning",
            "source": "hosted",
            "completed_ns": 123,
            "text": "Answer",
            "truncated": False,
            "usage": {"input_tokens": 3, "output_tokens": 4},
        }
    ]


@pytest.mark.parametrize("finish", ["length", "cancelled", "failed", "unknown"])
def test_no_nonterminal_pondle(publisher, finish):
    assert not vibeflow.publish_result(**result(finish_reason=finish))
    assert not publisher


def test_redact_bound_and_metadata_only(publisher, monkeypatch):
    secret = "sample-test-secret"
    assert vibeflow.publish_result(
        **result(text=secret + " 🐸" * 20000, redactor=CaptureRedactor((secret,)))
    )
    event = publisher[0]
    assert secret not in event["text"] and event["text"].startswith("[REDACTED]")
    assert event["truncated"] and len(event["text"].encode()) <= 32768
    monkeypatch.setenv("POTBOT_PONDLE_TEXT", "0")
    assert vibeflow.publish_result(**result(usage=None))
    assert publisher[-1]["text"] is None and publisher[-1]["usage"] is None
    assert not publisher[-1]["truncated"]


def test_redacted_capture_bounds(publisher):
    capture = vibeflow.PondleCapture(True)
    capture.append("a" * 32767)
    capture.append("🐸")
    capture.append("ignored")
    assert capture.result() == ("a" * 32767, True)
    ignored = vibeflow.PondleCapture(False)
    ignored.append("anything")
    assert ignored.result() == (None, False)


def test_disabled_and_missing_package(publisher, monkeypatch):
    monkeypatch.setenv("POTBOT_VIBEFLOW", "0")
    assert not vibeflow.publish_result(**result())
    assert not publisher
    monkeypatch.delenv("POTBOT_VIBEFLOW")

    def unavailable(_):
        raise ImportError("must not leak raw exception content")

    monkeypatch.setattr(vibeflow, "import_module", unavailable)
    assert not vibeflow.publish_result(**result())


def test_start_named_producer(publisher, monkeypatch):
    calls = []
    monkeypatch.setattr(
        vibeflow,
        "import_module",
        lambda _: SimpleNamespace(ensure_service=lambda **kwargs: calls.append(kwargs)),
    )

    class ImmediateThread:
        def __init__(self, *, target, **_):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(vibeflow.threading, "Thread", ImmediateThread)
    vibeflow.start_vibeflow()
    assert calls == [{"producer": "Potbot"}]
    monkeypatch.setenv("POTBOT_VIBEFLOW", "0")
    monkeypatch.setenv("VIBEFLOW_MOVES", "0")
    vibeflow.start_vibeflow()
    assert calls == [{"producer": "Potbot"}, {"producer": "Potbot"}]
    assert not vibeflow.publish_result(**result())
    monkeypatch.delenv("POTBOT_VIBEFLOW")
    monkeypatch.setattr(
        vibeflow,
        "import_module",
        lambda _: SimpleNamespace(
            publish_pondle=lambda **kwargs: True,
        ),
    )
    assert vibeflow.publish_result(**result())


def test_reasoning_role_and_original_completion_time(publisher):
    assert not vibeflow.publish_result(**result(role="coding"))
    assert vibeflow.publish_result(
        **result(
            completed_ns=None,
            completed_at=datetime(2026, 1, 1, tzinfo=UTC),
            role="synthesizer",
            source="native_checked",
        )
    )
    assert publisher[0]["completed_ns"] == 1767225600000000000
