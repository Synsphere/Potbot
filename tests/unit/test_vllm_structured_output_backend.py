"""Check launch configuration without starting vLLM or pretending inference."""

import pytest

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.evaluation.sandbox_vllm_runtime import SandboxVllmServer


def server(tmp_path, backend):
    runtime = tmp_path / "runtime"
    (runtime / "vllm").mkdir(parents=True)
    checkpoint = tmp_path / "checkpoint"
    checkpoint.mkdir()
    (checkpoint / "config.json").write_text("{}")
    return SandboxVllmServer(
        runtime=runtime,
        bulk_packages=tmp_path / "bulk",
        checkpoint=checkpoint,
        ipc=tmp_path / "ipc",
        cache=tmp_path / "cache",
        log=tmp_path / "server.log",
        alias="authored-control",
        structured_output_backend=backend,
    )


@pytest.mark.parametrize("backend", [None, "auto", "guidance", "xgrammar"])
def test_backend_choice_is_explicit_and_default_arguments_are_preserved(
    tmp_path, monkeypatch, backend
):
    service = server(tmp_path, backend)
    captured = []

    def capture(command):
        captured.extend(command)
        raise CapabilityUnavailableError("Authored launch interception; no model process started")

    monkeypatch.setattr(service, "_launch", capture)
    with pytest.raises(CapabilityUnavailableError):
        service.start()
    flag = "--structured-outputs-config.backend"
    if backend is None:
        assert flag not in captured
    else:
        assert captured[captured.index(flag) + 1] == backend
    assert service.process is None and not service.log.exists()


def test_unknown_formatter_is_rejected_before_creating_runtime_state(tmp_path):
    with pytest.raises(InvalidInputError, match="structured-output backend"):
        server(tmp_path, "unreviewed-backend")
    assert not (tmp_path / "ipc").exists() and not (tmp_path / "cache").exists()
