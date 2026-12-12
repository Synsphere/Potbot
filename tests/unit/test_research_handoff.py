"""Guard the rendered web-to-Qt comparison against partial and mixed runs."""

from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import pytest

from potbot.desktop_checked_research import (
    STAGE_LABELS,
    ResearchModelHistory,
    ResearchPerformance,
    ResearchRun,
    ResearchStage,
)
from scripts import qualify_research_handoff as handoff
from scripts.qualify_research_handoff import compare


@pytest.fixture
def observation():
    workspace, run, principal = (str(UUID(int=i)) for i in (1, 2, 3))
    web = [
        f"http://localhost:3100/checked-reasoning?workspace={workspace}&run={run}",
        "Stage status",
        "",
        "completed",
    ]
    stages = []
    for i, label in enumerate(STAGE_LABELS):
        model = f"demo:{i}"
        perf = ResearchPerformance(1, 1, 1, 1, 0, 0, 0, 0, 0)
        history = ResearchModelHistory(model, "selected", None, perf, None)
        receipt = (str(UUID(int=10 + i)), str(i) * 64)
        alternatives = (("other", "held"),) if i == 2 else ()
        stages.append(ResearchStage(model, "", alternatives, receipt, model_history=(history,)))
        web.extend(
            [
                label + " · Completed",
                "Model history · " + model,
                "Earlier attempts · 1 across 1 task",
                "Stage contract passed · 1 of 1",
                "Workflow completed · 1 of 1",
            ]
        )
        if alternatives:
            web.append("Independent fact checks · 0 passed, 0 failed")
            web.extend([model + " · selected · Prepared facts", "other · held · Prepared facts"])
        web.extend(["Stage receipt", "Decision", receipt[0], "Output SHA-256", receipt[1]])
    web.extend(["Read final result", "", "Verified against frozen records", "", "one", "two"])
    return "\n".join(web), ResearchRun(
        workspace,
        run,
        "completed",
        3,
        tuple(stages),
        None,
        None,
        "one\ntwo",
        "verified_against_frozen_records",
        principal,
    )


def test_result_is_bounded_and_contains_no_original_text(observation):
    web, run = observation
    report = compare(web, run)
    assert report["matched_stages"] == 3 and report["held_alternatives"] == 1
    assert set(report) == {
        "state",
        "assessment",
        "matched_stages",
        "held_alternatives",
        "capture_sha256",
    }
    assert run.run_id not in str(report) and "one" not in str(report)


@pytest.mark.parametrize(
    ("original", "changed"),
    [
        ("localhost", "example.org"),
        ("?workspace=", "?run=other&workspace="),
        (str(UUID(int=2)), str(UUID(int=21))),
        (str(UUID(int=1)), str(UUID(int=22))),
        ("Generate hypotheses", "Critique hypotheses"),
        ("demo:1", "demo:2"),
        ("1 across", "2 across"),
        ("1 of 1", "0 of 1"),
        ("other · held", "other · available"),
        ("0 passed, 0 failed", "1 passed, 0 failed"),
        ("Stage receipt", ""),
        ("0" * 64, "1" * 64),
        (str(UUID(int=11)), str(UUID(int=10))),
        ("Verified against frozen records", "Unverified"),
        ("one\ntwo", "two\none"),
    ],
)
def test_mismatch_is_not_qualified(observation, original, changed):
    web, run = observation
    assert original in web
    with pytest.raises(ValueError):
        compare(web.replace(original, changed, 1), run)


def test_stopped_handoff_requires_same_unstarted_run_and_disabled_controls(
    observation, monkeypatch
):
    web, done = observation
    run = replace(
        done,
        state="interrupted",
        stage_index=0,
        answer=None,
        assessment=None,
        stages=tuple(replace(s, receipt=None) for s in done.stages),
    )
    lines = [web.splitlines()[0], "Stage status", "interrupted"]
    for i, stage in enumerate(run.stages):
        lines.extend(
            [
                STAGE_LABELS[i] + " \u00b7 " + ("Pending" if i else "interrupted"),
                "Model history \u00b7 " + stage.model,
            ]
        )
    stopped = "\n".join(lines)
    active = stopped.replace("interrupted", "active") + "\nAdvance checked stage\nInterrupt run"
    check = handoff.compare_interruption
    assert check(stopped, run, active)["active_capture_sha256"]
    for bad in (
        active,
        stopped + "\nInterrupt run",
        stopped.replace("demo:0", "demo:2"),
        stopped.replace("Pending", "Completed"),
    ):
        with pytest.raises(handoff.Mismatch):
            check(bad, run)
    with pytest.raises(handoff.Mismatch):
        check(stopped, run, active.replace(run.run_id, str(UUID(int=99))))
    with pytest.raises(handoff.Mismatch):
        check(stopped, replace(run, job_id=str(UUID(int=9))))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets")
    client = SimpleNamespace(
        connection=SimpleNamespace(workspace_id=run.workspace_id),
        principal=run.principal_id,
        read=lambda identity: run,
    )
    monkeypatch.setattr(handoff, "load_local_research_client", lambda: client)
    assert handoff.inspect_qt(stopped, interrupted=True, before=active) == check(
        stopped, run, active
    )


def test_incomplete_native_run_is_rejected(observation):
    web, run = observation
    with pytest.raises(ValueError):
        compare(web, replace(run, state="active", stage_index=2))


def test_qt_inspection_only_reads_one_owned_run(observation, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets")
    web, run = observation
    reads = []

    def read(identity):
        reads.append(identity)
        return run

    client = SimpleNamespace(
        connection=SimpleNamespace(workspace_id=run.workspace_id),
        principal=run.principal_id,
        read=read,
    )
    monkeypatch.setattr(handoff, "load_local_research_client", lambda: client)
    assert handoff.inspect_qt(web) == compare(web, run)
    with pytest.raises(handoff.Mismatch, match="workspace"):
        handoff.inspect_qt(web.replace(run.workspace_id, str(UUID(int=42))))
    assert reads == [run.run_id]
    client.principal = str(UUID(int=45))
    with pytest.raises(handoff.Mismatch, match="principal"):
        handoff.inspect_qt(web)


def test_cli_reports_the_mismatched_field_without_the_answer(
    observation, monkeypatch, tmp_path, capsys
):
    web, run = observation
    path = tmp_path / "visible.txt"
    path.write_text(web.replace("one", "confidential"), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["qualify", str(path)])
    monkeypatch.setattr(handoff, "inspect_qt", lambda text: compare(text, run))
    with pytest.raises(SystemExit) as exit_info:
        handoff.main()
    assert exit_info.value.code == 1
    message = capsys.readouterr().err
    assert "original answer" in message and "confidential" not in message
