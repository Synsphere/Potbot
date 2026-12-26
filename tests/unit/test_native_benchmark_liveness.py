import json

import pytest

from potbot.domain.serialization import content_hash
from potbot.evaluation.native_benchmark_liveness import (
    JournalAuditError,
    audit_native_journal,
)


def setup(tmp_path):
    m = {
        "model": "test-model",
        "artifact": "a" * 64,
        "system": "Test",
        "schema": {"type": "object"},
        "think": False,
        "options": {"num_gpu": 0},
        "cases": [
            {"id": "a", "split": "screen", "request": "one", "expected": "accept"},
            {
                "id": "b",
                "split": "qualification",
                "request": "two",
                "expected": "reject",
            },
        ],
    }
    (tmp_path / "manifest.json").write_text(json.dumps(m))

    def dispatch(i, t):
        q = m["cases"][i]
        req = {
            "model": m["model"],
            "messages": [
                {"role": "system", "content": m["system"]},
                {"role": "user", "content": q["request"]},
            ],
            "stream": False,
            "think": False,
            "keep_alive": "60s",
            "format": m["schema"],
            "options": m["options"],
        }
        return dict(
            phase="dispatch",
            case=q["id"],
            split=q["split"],
            utc=t,
            wire_sha256=content_hash(req),
        )

    def terminal(i, t, passed=True):
        q = m["cases"][i]
        return dict(
            phase="terminal",
            case=q["id"],
            split=q["split"],
            utc=t,
            passed=passed,
            expected=q["expected"],
            raw="private payload not returned in audit",
        )

    def journal(*rows):
        (tmp_path / "journal.jsonl").write_bytes(
            b"".join((json.dumps(x) + "\n").encode() for x in rows)
        )

    def report(complete, scored, passed):
        (tmp_path / "report.json").write_text(
            json.dumps(
                {
                    "complete": complete,
                    "results": [{"split": "screen", "scored": scored, "passed": passed}],
                }
            )
        )

    return dispatch, terminal, journal, report


def test_committed_scores_and_pending_case(tmp_path):
    dispatch, terminal, journal, report = setup(tmp_path)
    journal(dispatch(0, 10), terminal(0, 11), dispatch(1, 12))
    report(False, 1, 1)
    a = audit_native_journal(tmp_path, now=20, deadline_s=60, worker_active=True)
    assert a["phase"] == "inference_in_flight" and a["scored"] == 1 and a["passed"] == 1
    assert a["last_scored"] == {"case": "a", "utc": 11.0, "passed": True}
    assert a["unresolved"]["age_s"] == 8 and a["unresolved"]["case"] == "b"
    assert not a["retry_authorized"] and not a["qualification_verified"]
    assert "private payload" not in json.dumps(a)


def test_deadline_or_inactive_worker_never_permits_retry(tmp_path):
    d, t, j, _ = setup(tmp_path)
    j(d(0, 10))
    for now, active in ((100, True), (12, False)):
        a = audit_native_journal(tmp_path, now=now, deadline_s=60, worker_active=active)
        assert (
            a["phase"] == "requires_reconciliation"
            and a["scored"] == 0
            and not a["retry_authorized"]
        )


def test_report_can_lag_but_cannot_invent_receipts(tmp_path):
    d, t, j, r = setup(tmp_path)
    r(False, 0, 0)
    j(d(0, 10), t(0, 11))
    a = audit_native_journal(tmp_path, now=12, deadline_s=60, worker_active=True)
    assert a["report_lag"] and a["scored"] == 1 and a["phase"] == "waiting_between_cases"
    r(False, 2, 2)
    with pytest.raises(JournalAuditError, match="not backed"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)


def test_complete_report_with_unresolved_dispatch_is_invalid(tmp_path):
    d, t, j, r = setup(tmp_path)
    j(d(0, 10))
    r(True, 0, 0)
    with pytest.raises(JournalAuditError, match="complete report contradicts"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)


def test_partial_tail_is_not_scored(tmp_path):
    d, t, j, r = setup(tmp_path)
    j(d(0, 10), t(0, 11))
    with (tmp_path / "journal.jsonl").open("ab") as f:
        f.write(b'{"case":"b"')
    a = audit_native_journal(tmp_path, now=12, deadline_s=60)
    assert (
        a["phase"] == "journal_tail_incomplete" and a["scored"] == 1 and not a["retry_authorized"]
    )


def test_tampered_hash_or_unpaired_terminal_rejected(tmp_path):
    d, t, j, r = setup(tmp_path)
    bad = d(0, 10)
    bad["wire_sha256"] = "b" * 64
    j(bad)
    with pytest.raises(JournalAuditError, match="wire identity"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)
    j(t(0, 11))
    with pytest.raises(JournalAuditError, match="no unique pending"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)
    j(d(0, 10), d(1, 11))
    with pytest.raises(JournalAuditError, match="overlapping"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)


def test_terminal_early_stop_is_not_full_qualification(tmp_path):
    d, t, j, r = setup(tmp_path)
    j(d(0, 10), t(0, 11, False))
    r(True, 1, 0)
    a = audit_native_journal(tmp_path, now=12, deadline_s=60, worker_active=False)
    assert a["phase"] == "terminal" and a["complete"] and a["scored"] == 1
    assert a["planned"] == 2 and not a["qualification_verified"]


def test_absent_journal_waiting_admission(tmp_path):
    setup(tmp_path)
    a = audit_native_journal(tmp_path, now=12, deadline_s=60, worker_active=True)
    assert a["phase"] == "waiting_admission" and a["scored"] == 0


def test_malformed_case_id_and_invalid_report_counts(tmp_path):
    d, t, j, r = setup(tmp_path)
    bad = d(0, 10)
    bad["case"] = []
    j(bad)
    with pytest.raises(JournalAuditError, match="does not belong"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)
    j(d(0, 10), t(0, 11))
    r(False, 0, 1)
    with pytest.raises(JournalAuditError, match="passes exceed"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)


def test_simple_enum_score_regraded_and_tampering_rejected(tmp_path):
    d, t, j, r = setup(tmp_path)
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["schema"] = {
        "type": "object",
        "properties": {"decision": {"type": "string", "enum": ["accept", "reject"]}},
    }
    manifest_path.write_text(json.dumps(manifest))
    row = d(0, 10)
    request = {
        "model": manifest["model"],
        "messages": [
            {"role": "system", "content": manifest["system"]},
            {"role": "user", "content": "one"},
        ],
        "stream": False,
        "think": False,
        "keep_alive": "60s",
        "format": manifest["schema"],
        "options": manifest["options"],
    }
    row["wire_sha256"] = content_hash(request)
    term = dict(t(0, 11), raw='{"decision":"accept"}', actual="accept", finish="stop")
    j(row, term)
    result = audit_native_journal(tmp_path, now=12, deadline_s=60)
    assert result["simple_enum_scores_regraded"] == 1
    term["raw"] = '{"decision":"reject"}'
    term["actual"] = "reject"
    j(row, term)
    with pytest.raises(JournalAuditError, match="differs from recorded score"):
        audit_native_journal(tmp_path, now=12, deadline_s=60)


def test_native_tool_wire_liveness_and_no_qualification(tmp_path):
    _, terminal, journal, report = setup(tmp_path)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_bytes())
    del manifest["schema"]
    manifest["native_tools"] = [
        {
            "type": "function",
            "function": {"name": "abstain", "parameters": {"type": "object"}},
        }
    ]
    path.write_text(json.dumps(manifest))
    request = {
        "model": manifest["model"],
        "messages": [
            {"role": "system", "content": "Test"},
            {"role": "user", "content": "one"},
        ],
        "stream": False,
        "think": False,
        "keep_alive": "60s",
        "tools": manifest["native_tools"],
        "options": manifest["options"],
    }
    dispatch = dict(
        phase="dispatch",
        case="a",
        split="screen",
        utc=10,
        wire_sha256=content_hash(request),
    )
    journal(dispatch)
    a = audit_native_journal(tmp_path, now=12, deadline_s=60, worker_active=True)
    assert a["phase"] == "inference_in_flight" and a["unresolved"]["case"] == "a"
    assert not a["retry_authorized"] and not a["qualification_verified"]
    row = terminal(0, 13)
    row["raw"] = {
        "content": "",
        "tool_calls": [{"function": {"name": "abstain", "arguments": {}}}],
    }
    journal(dispatch, row)
    report(False, 1, 1)
    a = audit_native_journal(tmp_path, now=14, deadline_s=60, worker_active=True)
    assert a["scored"] == 1 and a["unresolved"] is None
    assert not a["qualification_verified"] and not a["retry_authorized"]
    assert "tool_calls" not in json.dumps(a)
    manifest["native_tools"][0]["function"]["name"] = "different"
    path.write_text(json.dumps(manifest))
    with pytest.raises(JournalAuditError, match="wire identity"):
        audit_native_journal(tmp_path, now=14, deadline_s=60)


@pytest.mark.parametrize("scenario", ["both", "empty", "duplicate", "malformed"])
def test_native_tool_contract_rejected_before_admission(tmp_path, scenario):
    setup(tmp_path)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_bytes())
    tool = {"type": "function", "function": {"name": "a", "parameters": {}}}
    manifest["native_tools"] = [tool]
    if scenario != "both":
        del manifest["schema"]
    if scenario == "empty":
        manifest["native_tools"] = []
    elif scenario == "duplicate":
        manifest["native_tools"] = [tool, tool]
    elif scenario == "malformed":
        manifest["native_tools"] = [{"type": "function", "function": {"name": "a"}}]
    path.write_text(json.dumps(manifest))
    with pytest.raises(JournalAuditError, match="native tool request contract"):
        audit_native_journal(tmp_path, now=5, deadline_s=60, worker_active=True)


def test_family_coverage_uses_planned_denominator(tmp_path):
    d, t, j, _ = setup(tmp_path)
    manifest_path = tmp_path / "manifest.json"
    m = json.loads(manifest_path.read_text())
    m["cases"][0]["family"] = "audio-tempo"
    m["cases"][1]["family"] = "audio-tempo"
    m["cases"].append(dict(id="c", split="qualification", family="audio-receipt", request="three"))
    manifest_path.write_text(json.dumps(m))
    j(d(0, 10), t(0, 12), d(1, 13))
    a = audit_native_journal(tmp_path, now=20, deadline_s=60, worker_active=True)
    by_family = {(r["split"], r["family"]): r for r in a["coverage_by_family"]}
    assert by_family["screen", "audio-tempo"]["receipt_duration_median_s"] == 2
    assert by_family["qualification", "audio-tempo"]["in_flight"] == 1
    assert by_family["qualification", "audio-receipt"]["never_dispatched"] == 1
    assert a["never_dispatched"] == 1 and not a["retry_authorized"]
    assert sum(r["planned"] for r in by_family.values()) == a["planned"]
    assert sum(r["scored"] for r in by_family.values()) == a["scored"]
    bad = t(0, 12)
    bad["family"] = "different"
    j(d(0, 10), bad)
    with pytest.raises(JournalAuditError, match="family differs"):
        audit_native_journal(tmp_path, now=20, deadline_s=60)


def test_fixed_horizon_feasibility_never_counts_unresolved_dispatch():
    from potbot.evaluation.native_benchmark_liveness import _fixed_horizon_feasibility

    manifest = {"policy": {"screen": 12, "holdout": 563, "minimum": 562}}
    planned = {f"s{i}": {"split": "screen"} for i in range(12)}
    planned.update({f"q{i}": {"split": "qualification"} for i in range(563)})
    terminal = {f"s{i}": {"passed": True} for i in range(12)}
    terminal.update({f"q{i}": {"passed": True} for i in range(548)})
    dispatched = dict(terminal)
    a = _fixed_horizon_feasibility(manifest, planned, dispatched, terminal, incomplete_tail=False)
    assert a["minimum_passes"] == 562 and a["passes_needed_without_held"] == 14
    assert a["never_dispatched"] == 15 and a["additional_misses_allowed_without_held"] == 1
    assert a["screen_all_passed"] and a["diagnostic_only"]
    dispatched["q548"] = {}
    a = _fixed_horizon_feasibility(manifest, planned, dispatched, terminal, incomplete_tail=False)
    assert a["held_unresolved"] == 1 and a["never_dispatched"] == 14
    assert a["mathematically_reachable_without_held"] and a["evidence_ambiguous"]
    dispatched["q549"] = {}
    a = _fixed_horizon_feasibility(manifest, planned, dispatched, terminal, incomplete_tail=True)
    assert not a["mathematically_reachable_without_held"]
    assert a["evidence_ambiguous"] and a["diagnostic_only"]
    assert (
        _fixed_horizon_feasibility(
            {"policy": {"screen": 12, "holdout": 563, "minimum": 561}},
            planned,
            dispatched,
            terminal,
            incomplete_tail=False,
        )
        is None
    )


def test_manifest_pin_verified_or_rejected(tmp_path):
    import hashlib

    setup(tmp_path)
    manifest = tmp_path / "manifest.json"
    pin = tmp_path / "manifest.sha256"
    pin.write_text(hashlib.sha256(manifest.read_bytes()).hexdigest())
    assert audit_native_journal(tmp_path, now=20, deadline_s=60)["manifest_pin_verified"]
    pin.write_text("b" * 64)
    with pytest.raises(JournalAuditError, match="manifest pin differs"):
        audit_native_journal(tmp_path, now=20, deadline_s=60)


def test_unpinned_legacy_manifest_is_labeled(tmp_path):
    setup(tmp_path)
    assert not audit_native_journal(tmp_path, now=20, deadline_s=60)["manifest_pin_verified"]


def test_stale_report_must_match_actual_prefix(tmp_path):
    d, t, j, r = setup(tmp_path)
    # Two rows within one split, first a miss followed by a pass.
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["cases"][1]["split"] = "screen"
    manifest_path.write_text(json.dumps(manifest))
    j(
        d(0, 10),
        t(0, 11, False),
        {**d(1, 12), "split": "screen"},
        {**t(1, 13), "split": "screen"},
    )
    r(False, 1, 1)
    with pytest.raises(JournalAuditError, match="committed prefix"):
        audit_native_journal(tmp_path, now=20, deadline_s=60)
    r(False, 1, 0)
    assert audit_native_journal(tmp_path, now=20, deadline_s=60)["report_lag"]


def test_report_horizon_must_match_declared_split(tmp_path):
    d, t, j, _ = setup(tmp_path)
    j(d(0, 10), t(0, 11))
    path = tmp_path / "report.json"
    path.write_text(
        json.dumps(
            {
                "complete": False,
                "results": [{"split": "screen", "scored": 1, "passed": 1, "horizon": 2}],
            }
        )
    )
    with pytest.raises(JournalAuditError, match="horizon differs"):
        audit_native_journal(tmp_path, now=20, deadline_s=60)
