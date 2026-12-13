"""No answers, protected questions or mismatched model history enter profiles."""

from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    observe_case,
    prompt_for_case,
)
from potbot.evaluation.selector_profiles import profile_packets
from potbot.evaluation.selector_trial import selector_packet


@pytest.fixture
def sample():
    models = [
        ModelTarget(
            name,
            name,
            "loopback_openai",
            ("coding",),
            "pin",
            base_url="http://127.0.0.1:11435/v1",
            tier=tier,
        )
        for name, tier in zip(("a", "b", "c"), ("micro", "small", "large"), strict=True)
    ]
    history = [
        RoleCase(str(i), "coding", f"private task {i}", "exact_text", "secret", "development")
        for i in range(2)
    ]
    question = replace(history[0], id="fresh", task="fresh question", expected="unseen")
    rows = [
        observe_case(
            model=m,
            case=c,
            variant="generic",
            trial=1,
            retain_response=True,
            generate=lambda t, p: Generation(
                "secret" if t.id == "c" else "wrong", 5, 10, 2, None, t.model
            ),
        )
        for m in models
        for c in history
    ]
    return question, models, history, rows


def test_profiles_only_add_regraded_aggregate_counts(sample):
    q, ms, h, rs = sample
    plain, profile = profile_packets(*sample)
    assert plain == selector_packet(q, [(m.id, m.model, m.tier) for m in ms])
    assert plain.split == profile.split == "development"
    assert profile.context == {
        **plain.context,
        "prior_results": {
            "difficulty": "standard",
            "questions_per_worker": 2,
            "correct_answers": {"a": 0, "b": 0, "c": 2},
        },
    }
    prompt = prompt_for_case("test", profile, "generic")
    assert all(s not in prompt.user for s in ("private task", "secret", "wrong", "unseen"))
    assert prompt.identity != prompt_for_case("test", plain, "generic").identity
    assert profile_packets(replace(q, expected="other"), ms, h, rs[::-1]) == (plain, profile)


@pytest.mark.parametrize(
    "issue",
    [
        "split",
        "protected",
        "difficulty",
        "overlap",
        "repeat",
        "missing",
        "duplicate",
        "revision",
        "role",
        "score",
        "response",
        "hash",
        "variant",
        "missing_model",
    ],
)
def test_reject_unpaired_or_leaked_history(sample, issue):
    q, ms, h, rs = sample
    if issue == "split":
        q = replace(q, split="holdout")
    elif issue == "protected":
        h[0] = replace(h[0], split="holdout")
    elif issue == "difficulty":
        q = replace(q, context={"difficulty": "simple"})
    elif issue == "overlap":
        q = replace(q, task=h[1].task + " ")
    elif issue == "repeat":
        h.append(h[0])
    elif issue == "missing":
        rs.pop()
    elif issue == "duplicate":
        rs.append(rs[0])
    elif issue == "revision":
        ms[0] = replace(ms[0], revision="new")
    elif issue == "role":
        ms[0] = replace(ms[0], roles=("triage",))
    elif issue == "score":
        rs[0] = replace(rs[0], score=1)
    elif issue == "response":
        rs[0] = replace(rs[0], response="other")
    elif issue == "hash":
        rs[0] = replace(rs[0], prompt_sha256="0" * 64)
    elif issue == "variant":
        rs[0] = replace(rs[0], variant="family")
    elif issue == "missing_model":
        ms.pop()
    with pytest.raises(InvalidInputError):
        profile_packets(q, ms, h, rs)
