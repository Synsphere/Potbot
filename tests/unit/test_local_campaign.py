import json

import pytest

from potbot.domain.errors import StateMismatchError
from potbot.evaluation.benchmark_journal import save_json
from potbot.evaluation.local_campaign import commit_completion, retained_completion


def completed_model(root):
    model = dict(identity_sha256="pinned-weight-profile", legacy_component=True)
    row = dict(
        phase="completed",
        episodes=28,
        decisions=0,
        steering_decisions=192,
        judge_observations=70,
    )
    for number in range(28):
        save_json(root / str(number) / "result.json", {"number": number})
        save_json(root / str(number) / "cleanup.json", {"owned_fixture_closed": True})
    for track in ("steering", "judging"):
        for name in ("manifest.json", "summary.json", "journal.jsonl"):
            save_json(root / track / name, {"track": track})
    save_json(root / "runtime-profile.json", {"model": model})
    save_json(root / "runtime-shutdown.json", {"exit_verified": True})
    return model, row


def test_completed_marker_is_reusable_only_with_matching_evidence(tmp_path):
    model, row = completed_model(tmp_path)
    commit_completion(tmp_path, model, "plan", row)
    assert retained_completion(tmp_path, model, "plan") == row
    save_json(tmp_path / "0/result.json", {"number": "substituted"})
    with pytest.raises(StateMismatchError, match="evidence changed"):
        retained_completion(tmp_path, model, "plan")


@pytest.mark.parametrize("damage", ["live_runtime", "missing_episode", "wrong_count"])
def test_incomplete_evidence_cannot_be_marked_complete(tmp_path, damage):
    model, row = completed_model(tmp_path)
    if damage == "live_runtime":
        save_json(tmp_path / "runtime-shutdown.json", {"exit_verified": False})
    elif damage == "missing_episode":
        (tmp_path / "0/result.json").unlink()
    else:
        row["episodes"] = 27
    with pytest.raises(StateMismatchError):
        commit_completion(tmp_path, model, "plan", row)
    assert not (tmp_path / "complete.json").exists()


def test_changed_plan_cannot_reuse_a_completion_marker(tmp_path):
    model, row = completed_model(tmp_path)
    commit_completion(tmp_path, model, "plan", row)
    with pytest.raises(StateMismatchError, match="identity or counts"):
        retained_completion(tmp_path, model, "another-plan")
    assert json.loads((tmp_path / "complete.json").read_bytes())["plan_sha256"] == "plan"
