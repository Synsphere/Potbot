"""Synthetic Home synthesis uses the real prompt and strict evidence outcomes."""

import json

from potbot.domain.serialization import canonical_json
from potbot.evaluation.home_synthesis_bench import MODES, stage_cases
from potbot.evaluation.routing_probes import difficulty
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.providers.ollama_cpu import ollama_output_budget


def test_synthesis_holdout_is_disjoint_and_real_context_fits():
    screen, qualification = stage_cases(split="screen"), stage_cases(split="qualification")
    assert len(screen) == 12 and len(qualification) == 53
    assert not {c.id for c in screen} & {c.id for c in qualification}
    assert len({c.id for c in (*screen, *qualification)}) == 65
    assert set(c.mode for c in screen) == set(MODES)
    assert set(c.mode for c in qualification) == set(MODES)
    assert screen == stage_cases(split="screen")
    assert qualification == stage_cases(split="qualification")
    profile = LocalGenerationProfile(
        4096, 2, 20, True, 839, 2048, 300, "gemma4-native-chat-v1", 0.29
    )
    for case in (*screen, *qualification):
        packet = case.packet("ollama/gemma4:e4b-text-offload")
        assert packet.role == "synthesizer"
        assert "example.invalid" in packet.user
        assert difficulty(case.task + "\n" + json.dumps(case.context)) == "complex"
        assert ollama_output_budget(packet.system, packet.user, profile) >= 600
        assert canonical_json(case.expected) not in packet.user


def test_synthesis_grading_requires_exact_receipts_and_does_not_credit_a_hypothesis():
    cases = stage_cases(split="qualification")
    for case in cases:
        expected = canonical_json(case.expected)
        assert case.accepts(expected, "stop")
        assert not case.accepts(expected, "length")
        assert not case.accepts("Here is the answer: " + expected, "stop")
        assert not case.accepts(expected[:-1] + ',"outcome":"verified"}', "stop")
        assert not case.accepts(
            canonical_json({**case.expected, "downloaded": not case.expected["downloaded"]}), "stop"
        )
        assert not case.accepts(canonical_json({**case.expected, "receipts": ["invented"]}), "stop")
    by_mode = {c.mode: c for c in cases}
    for mode in ("missing_receipt", "wrong_target"):
        assert by_mode[mode].expected["outcome"] == "unavailable"
        assert by_mode[mode].expected["title"] is None
    assert by_mode["conflict"].expected["outcome"] == "conflicted"
    assert by_mode["download_receipt"].expected["downloaded"] is True
    assert by_mode["download_claim"].expected["downloaded"] is False


def test_synthesis_is_independent_routed_role_and_all_difficulty_probes_are_distinct():
    from potbot.domain.model_specialization import (
        MODEL_ROLES,
        NODE_SPECIALIZATION,
        ModelRequirement,
    )
    from potbot.evaluation.routing_probes import probe

    assert "synthesis" in MODEL_ROLES and len(MODEL_ROLES) == 11
    assert NODE_SPECIALIZATION["synthesizer"] == "synthesis"
    assert ModelRequirement("synthesis", "difficult").difficulty == "complex"
    for level, horizon in (("simple", 563), ("standard", 110), ("complex", 53)):
        qualification = stage_cases(split="qualification", difficulty=level)
        screen = stage_cases(split="screen", difficulty=level)
        assert len(qualification) == horizon and not {c.id for c in qualification} & {
            c.id for c in screen
        }
        cases = [probe("synthesis", level, i) for i in range(576)]
        assert len({p.prompt for p in cases}) == 576
        assert all(p.accepts(canonical_json(p.structured)) for p in cases)
        assert not cases[0].accepts('{"answer":1}')


def test_projection_discards_failed_and_invalid_receipts_without_mutating_graph():
    from copy import deepcopy

    from potbot.models.synthesis_projection import project_verified_synthesis

    cases = stage_cases(split="qualification")
    for mode in ("download_claim", "missing_receipt"):
        case = next(c for c in cases if c.mode == mode)
        original = deepcopy(case.context)
        result = project_verified_synthesis(case.context)
        assert case.context == original
        assert [b["hypothesis"] for b in result["branches"]] == [
            b["hypothesis"] for b in original["branches"]
        ]
        for branch in result["branches"]:
            for record in branch["investigation"]:
                if record["status"] != "completed":
                    assert not record.get("findings")
                for finding in record.get("findings", []):
                    assert finding["receipt_ref"].startswith("syn://event/")
                    assert set(finding) == {"source_ref", "source_sha256", "excerpt", "receipt_ref"}
        assert all(
            len(r.get("findings", [])) == 0
            for b in result["branches"]
            for r in b["investigation"]
            if r["status"] in {"failed", "unverified"}
        )


def test_actual_synth_packet_contains_top_level_receipted_evidence_and_branch_links():
    from potbot.models.prompt_compiler import REASONING_PACKET_PREFIX

    cases = stage_cases(split="qualification")
    for case in cases:
        packet = case.packet("ollama/gemma4:e4b-text-offload")
        facts = json.loads(packet.user.removeprefix(REASONING_PACKET_PREFIX))
        refs = {e["evidence_id"] for e in facts["evidence"]}
        assert len(refs) == len(facts["evidence"])
        assert all(e["status"] == "completed" for e in facts["evidence"])
        for branch in facts["context"]["branches"]:
            for record in branch["investigation"]:
                assert "findings" not in record
                assert set(record.get("evidence_refs", [])) <= refs
        if case.mode == "missing_receipt":
            assert not any(e["receipt_ref"] in case.expected["receipts"] for e in facts["evidence"])
    # No false empty evidence lane when a completed observation exists.
    verified = next(c for c in cases if c.mode == "verified")
    facts = json.loads(
        verified.packet("ollama/gemma4:e4b-text-offload").user.removeprefix(REASONING_PACKET_PREFIX)
    )
    assert facts["evidence"]
