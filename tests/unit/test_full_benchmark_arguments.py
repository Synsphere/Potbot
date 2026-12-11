from __future__ import annotations

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.research_replay import ResearchReplay
from potbot.evaluation.sandbox_llama_runtime import LlamaSandboxSettings


def test_cuda_graph_control_is_explicit_and_typed():
    assert LlamaSandboxSettings().cuda_graphs is True
    assert LlamaSandboxSettings(cuda_graphs=False).cuda_graphs is False
    with pytest.raises(InvalidInputError):
        LlamaSandboxSettings(cuda_graphs="false")


@pytest.mark.parametrize(
    "finding",
    [
        "not-an-object",
        {"subject": "candidate", "criterion": "fit", "value": "held", "citations": [{}]},
    ],
)
def test_malformed_nested_arguments_become_retained_errors(finding, tmp_path):
    row = {"case_id": "T01", "constraints": [], "research_checks": []}
    session = ResearchReplay(row, {"sources": []}, tmp_path / "case")
    response = session.call("reconcile_evidence", {"findings": [finding]})
    assert response["observation"]["status"] == "error"
    assert session.calls[-1].status == "error"
    assert session.saved_report is None
