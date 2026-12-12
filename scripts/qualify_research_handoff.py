"""Compare a completed Home workbench capture to a fresh installed Qt inspection.

In the browser expand every model history and stage receipt, then read the final
result. Save the address on line one of a private UTF-8 file followed by the
visible Stage status section, including the original answer. Pass that file to
this script with the installed desktop Python. The address is never fetched.
This checks agreement with supplied observations, not browser provenance.
No plans, stage advances or model requests are submitted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from potbot.desktop_checked_research import (
    ASSESSMENTS,
    STAGE_LABELS,
    ResearchRun,
    create_checked_research_widget,
    load_local_research_client,
)
from potbot.desktop_settings_client import NativeSettingsError


class Mismatch(ValueError):
    """Only static field names may be printed on a mismatch."""


def require(ok: bool, field: str) -> None:
    if not ok:
        raise Mismatch(field)


def address(url: str) -> tuple[str, str]:
    parsed = urlsplit(url)
    require(
        parsed.scheme == "http"
        and parsed.netloc in {"localhost:3100", "127.0.0.1:3100"}
        and parsed.path == "/checked-reasoning"
        and not parsed.fragment,
        "Home address",
    )
    params = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
    require(set(params) == {"workspace", "run"}, "scope")
    workspace, run = params["workspace"][0], params["run"][0]
    for identity in (workspace, run):
        require(str(UUID(identity)) == identity and UUID(identity).int != 0, "identity")
    return workspace, run


def compare(web: str, run: ResearchRun) -> dict[str, Any]:
    url, _, body = web.partition("\n")
    require(address(url) == (run.workspace_id, run.run_id), "scope")
    require(
        run.state == "completed" and len(run.stages) == 3 and run.stage_index == 3, "completion"
    )
    if run.answer is None or run.assessment is None or run.assessment not in ASSESSMENTS:
        raise ValueError("final answer")
    head, separator, tail = body.partition("\nRead final result\n")
    require(bool(separator), "result control")
    assessment, _, answer = tail.lstrip("\n").partition("\n")
    require(assessment == ASSESSMENTS[run.assessment], "verification")
    require(answer.removeprefix("\n").removesuffix("\n") == run.answer, "original answer")
    lines = [line.strip() for line in head.splitlines() if line.strip()]
    require(lines[:2] == ["Stage status", "completed"], "status")
    pos = 2
    held = 0
    for label, stage in zip(STAGE_LABELS, run.stages, strict=True):
        require(
            lines[pos : pos + 2] == [label + " · Completed", "Model history · " + stage.model],
            label,
        )
        pos += 2
        end = lines.index("Stage receipt", pos)
        history = lines[pos:end]
        require(not any(line.startswith("Model history · ") for line in history), "extra history")
        selected = [m for m in stage.model_history if m.status == "selected"]
        require(len(selected) == 1 and selected[0].model == stage.model, "selected model")
        perf = selected[0].performance
        if perf is None:
            raise ValueError("missing history")
        expected = ["No comparable earlier stage attempts."]
        if perf.attempts:
            expected = [
                f"Earlier attempts · {perf.attempts} across {perf.tasks} {'task' if perf.tasks == 1 else 'tasks'}",
                f"Stage contract passed · {perf.adopted} of {perf.attempts}",
                f"Workflow completed · {perf.completed_workflows} of {perf.attempts}",
            ]
        require(history[: len(expected)] == expected, "history")
        if perf.attempts and label == STAGE_LABELS[-1]:
            require(
                f"Independent fact checks · {perf.fact_passes} passed, {perf.fact_failures} failed"
                in history,
                "fact checks",
            )
        if perf.reviewed_acceptable + perf.reviewed_regression + perf.reviewed_inconclusive:
            require(
                f"Independent outcome reviews · {perf.reviewed_acceptable} acceptable, {perf.reviewed_regression} regression, {perf.reviewed_inconclusive} inconclusive"
                in history,
                "outcome reviews",
            )
        choices = [
            tuple(line.split(" · ")[:2])
            for line in history
            if re.match(r"^[^ ]+ · (selected|held|available|canary only)( · |$)", line)
        ]
        if choices or stage.candidates:
            require(
                sorted(choices)
                == sorted(
                    [
                        (stage.model, "selected"),
                        *((m, s.replace("_", " ")) for m, s in stage.candidates),
                    ]
                ),
                "model choices",
            )
        held += sum(status == "held" for _, status in stage.candidates)
        if stage.receipt is None:
            raise ValueError("missing receipt")
        decision, digest = stage.receipt
        require(
            lines[end : end + 5]
            == ["Stage receipt", "Decision", decision, "Output SHA-256", digest],
            "receipt",
        )
        pos = end + 5
    require(pos == len(lines), "unexpected stage")
    return {
        "state": "completed",
        "matched_stages": 3,
        "held_alternatives": held,
        "assessment": run.assessment,
        "capture_sha256": hashlib.sha256(web.encode()).hexdigest(),
    }


def inspect_qt(web: str) -> dict[str, Any]:
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    workspace, identity = address(web.partition("\n")[0])
    client = load_local_research_client()
    require(workspace == client.connection.workspace_id, "workspace")
    existing = QApplication.instance()
    app = existing or QApplication([])
    widget = create_checked_research_widget(client_loader=lambda: client)
    try:
        widget.run_id.setText(identity)
        widget.inspect.click()
        deadline = time.monotonic() + 120
        while widget.timer.isActive() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        run = widget.run
        require(run is not None and not widget.timer.isActive(), "Qt inspection")
        require(run.principal_id == client.principal, "principal")
        report = compare(web, run)
        require(
            widget.answer.toPlainText() == run.answer
            and widget.answer_label.text() == ASSESSMENTS[run.assessment],
            "Qt answer",
        )
        require(widget.stages.topLevelItemCount() == 3, "Qt stage count")
        for i, stage in enumerate(run.stages):
            row = widget.stages.topLevelItem(i)
            require(
                [row.text(j) for j in range(3)] == [STAGE_LABELS[i], "Completed", stage.model],
                "Qt model",
            )
            fields = [row.child(j) for j in range(row.childCount())]
            histories = [x for x in fields if x.text(0) == "Model history at plan start"]
            require(len(histories) == 1, "Qt history")
            history = histories[0]
            models = [history.child(j) for j in range(history.childCount())]
            selected = [x for x in models if x.text(0) == "Model" and x.text(1) == "Selected"]
            require(
                len(selected) == 1 and selected[0].text(2) == stage.model, "Qt historical model"
            )
            model = selected[0]
            values = {
                model.child(j).text(0): model.child(j).text(2) for j in range(model.childCount())
            }
            perf = next(m.performance for m in stage.model_history if m.status == "selected")
            if perf.attempts:
                require(
                    values.get("Earlier attempts")
                    == f"{perf.attempts} across {perf.tasks} distinct tasks"
                    and values.get("Stage contract passed") == f"{perf.adopted} of {perf.attempts}"
                    and values.get("Workflow completed")
                    == f"{perf.completed_workflows} of {perf.attempts}",
                    "Qt history counts",
                )
            else:
                require(
                    values.get("Earlier attempts") == "No comparable earlier attempts",
                    "Qt missing history",
                )
            receipt = [
                (x.text(0), x.text(2))
                for x in fields
                if x.text(0) in ("Decision", "Output SHA-256")
            ]
            require(
                receipt == list(zip(("Decision", "Output SHA-256"), stage.receipt, strict=True)),
                "Qt receipt",
            )
            alternatives = [
                (x.text(2), x.text(1)) for x in fields if x.text(0) == "Alternative model"
            ]
            require(
                alternatives
                == [(m, s.replace("_", " ").capitalize()) for m, s in stage.candidates],
                "Qt alternatives",
            )
        return report
    finally:
        # The worker has handed its result to the GUI thread. Release the
        # widget tree before PySide and the Windows platform plugin unload.
        widget.close()
        widget.deleteLater()
        app.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
        if existing is None:
            app.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as source:
            raw = source.read(1048577)
        require(len(raw) <= 1048576, "oversized capture")
        report = inspect_qt(raw.decode("utf-8-sig").replace("\r\n", "\n"))
    except Mismatch as error:
        parser.exit(1, f"Handoff check failed for {error}.\n")
    except (OSError, ValueError, RuntimeError, ImportError, NativeSettingsError):
        parser.exit(
            1,
            "Cannot confirm the installed Qt and browser handoff. Check Home, the run and the expanded capture.\n",
        )
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
