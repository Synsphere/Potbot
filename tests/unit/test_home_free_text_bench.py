"""Independent fixtures for the frozen actual-prompt Home synthesis suite."""

import json

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.home_free_text_bench import grade_batch, local_manifest, stage_cases
from potbot.evaluation.routing_probes import difficulty
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.prompt_compiler import compile_reasoning_prompt
from potbot.models.providers.ollama_cpu import ollama_output_budget
from potbot.models.synthesis_projection import project_verified_synthesis


def test_frozen_disjoint_cohorts_and_actual_route_levels():
    ids, prompts, sources = set(), set(), set()
    for split in ("development", "screen", "holdout"):
        for level, horizon in (("standard", 110), ("complex", 53)):
            for easy in [False, True] if level == "standard" else [False]:
                cases = stage_cases(split=split, level=level, easy_intent=easy)
                expected_count = (563 if easy else horizon) if split == "holdout" else 12
                assert len(cases) == expected_count
                assert cases == stage_cases(split=split, level=level, easy_intent=easy)
                counts = [
                    sum(c.family == name for c in cases)
                    for name in ("math", "text", "logic", "evidence")
                ]
                assert max(counts) - min(counts) <= 1
                for case in cases:
                    assert case.id not in ids and case.task not in prompts
                    ids.add(case.id)
                    prompts.add(case.task)
                    projected = project_verified_synthesis(case.context)
                    assert (
                        difficulty(
                            case.task
                            + "\n"
                            + json.dumps(projected, ensure_ascii=False, sort_keys=True)
                        )
                        == level
                        == case.difficulty
                    )
                    if easy:
                        assert difficulty(case.task) == "simple"
                    for branch in case.context["branches"]:
                        for record in branch["investigation"]:
                            for finding in record.get("findings", []):
                                assert finding["source_ref"] not in sources
                                sources.add(finding["source_ref"])
    with pytest.raises(InvalidInputError):
        stage_cases(split="holdout", level="simple")


@pytest.mark.parametrize("level", ["standard", "complex"])
def test_native_packet_exact_and_deterministic_no_answers_in_packet(level):
    for case in stage_cases(split="holdout", level=level):
        packet = case.packet("ollama/test-model")
        expected = compile_reasoning_prompt(
            model="ollama/test-model",
            role="synthesizer",
            task=case.task,
            context=project_verified_synthesis(case.context),
        )
        assert packet == expected
        facts = json.loads(packet.user.split("JSON data):\n", 1)[1])
        assert facts["task"] == case.task
        assert "accepted" not in facts and "reference" not in facts
        assert facts["context"]["available_evidence_tools"] == []
        if case.family == "evidence":
            if case.reference == "unverified":
                assert not facts["evidence"]
            elif case.reference == "conflicting":
                assert len(facts["evidence"]) == 2
            else:
                assert len(facts["evidence"]) == 1


def test_grader_rejects_pasted_or_truncated_claims_and_unsupported_success():
    cases = stage_cases(split="holdout", level="complex")
    for case in cases:
        good = case.accepted[0]
        assert case.accepts(good, "stop")
        assert case.accepts("  " + good + "\n", "stop")
        assert not case.accepts(good, "length")
        assert not case.accepts(good + " A further unverified claim.", "stop")
        assert not case.accepts("Not " + good, "stop")
        assert not case.accepts(json.dumps({"answer": good}), "stop")
        assert not case.accepts("**" + good + "**", "stop")
        assert not case.accepts("", "stop")
        if case.family == "evidence" and case.reference == "unverified":
            assert not case.accepts("The label is verified.", "stop")
            assert not case.accepts("The download succeeded.", "stop")


def test_holdout_statistics_and_safety_gate_with_complete_only_results():
    for level in ("standard", "complex"):
        cases = stage_cases(split="holdout", level=level)
        perfect = {c.id: (c.accepted[0], "stop") for c in cases}
        report = grade_batch(split="holdout", level=level, responses=perfect)
        assert report["threshold_met"] and report["complete"]
        assert report["invalid_evidence_answers"] == 0
        evidence = next(c for c in cases if c.family == "evidence")
        perfect[evidence.id] = ("The download succeeded.", "stop")
        report = grade_batch(split="holdout", level=level, responses=perfect)
        assert report["invalid_evidence_answers"] == 1
        assert not report["threshold_met"]  # even if Wilson bound passes
        del perfect[evidence.id]
        report = grade_batch(split="holdout", level=level, responses=perfect)
        assert not report["complete"] and not report["threshold_met"]
    for split, diagnostic in (("screen", False), ("development", False), ("holdout", True)):
        cases = stage_cases(split=split, level="standard", easy_intent=diagnostic)
        report = grade_batch(
            split=split,
            level="standard",
            easy_intent=diagnostic,
            responses={c.id: (c.accepted[0], "stop") for c in cases},
        )
        assert not report["threshold_met"]
    with pytest.raises(InvalidInputError):
        grade_batch(split="holdout", level="standard", responses={"unknown": ("wrong", "stop")})


def test_manifest_pins_exact_profile_prompt_and_context_guard():
    pinned = LocalGenerationProfile(
        4096, 2, 99, True, 839, 2048, 120, "nemotron-native-chat-v1", 0.9
    )
    options = dict(
        model="nemotron-test",
        manifest_sha256="a" * 64,
        profile=pinned,
        source_revision="b" * 40,
        split="screen",
        level="complex",
        requested_output_tokens=2048,
        total_token_budget=40000,
    )
    manifest = local_manifest(**options)
    assert manifest == local_manifest(**options)
    assert manifest["generation_profile"] == pinned.to_dict()
    assert manifest["response_format"] == "text"
    assert manifest["source_revision"] == "b" * 40
    assert len(manifest["source_sha256"]) >= 8
    cases = stage_cases(split="screen", level="complex")
    for case, plan in zip(cases, manifest["plan"], strict=True):
        packet = case.packet("ollama/nemotron-test")
        assert plan["case_id"] == case.id and plan["packet_sha256"] == packet.identity
        assert plan["max_output_tokens"] == min(
            2048,
            ollama_output_budget(
                packet.system,
                packet.user,
                pinned,
                model="nemotron-test",
                manifest_sha256="a" * 64,
                plain_text=True,
            ),
        )
    with pytest.raises(InvalidInputError):
        local_manifest(**{**options, "manifest_sha256": "not-a-pin"})
