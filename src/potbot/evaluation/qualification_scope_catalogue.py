"""Scope catalogue for new benchmark contracts; never a router grant or receipt validator.

The existing offline catalogue remains append-only and independent. This module
projects committed public-safe development summaries and declared workload
denominators. No model runtime, network, holdout signer, or registry is invoked.
"""
from __future__ import annotations

from typing import Any

from potbot.evaluation.advanced_semantic_probes import (
    CALIBRATION, NARRATIVE, REPEAT, calibration_cases, narrative_cases,
)
from potbot.evaluation.lexical_confusion_probes import LEXICAL, lexical_cases
from potbot.evaluation.paraphrase_probes import SCHEMA, TIERS, cases
from potbot.evaluation.pragmatic_paraphrase_dev import DRAFT_CASES, VERSION
from potbot.evaluation.semantic_probes import DIVERSITY, ENTAILMENT, entailment_cases

# Home's actual controller serialization never reaches the simple tier.
# These fixed horizons are the same as home_free_text_bench.HORIZONS;
# the Pages builder deliberately avoids importing runtime dependencies.
HOME_SUITE = "home-free-text-bounded-synthesis-v1"
HOME_HORIZONS = {"standard": 110, "complex": 53}
HOME_TARGETS = {"standard": 0.95, "complex": 0.90}

# Scope IDs are display/audit identifiers, not MODEL_ROLES.
# Each row is distinct by suite/mode/unit (not a rename of a typed role).
SCOPES = (
    ("home_native_free_text_synthesis", "Native Home free-text synthesis", HOME_SUITE,
     "generation", None, tuple(HOME_HORIZONS),
     "Ordinary bounded one-sentence Home synthesizer, not typed receipt JSON. Simple is unreachable after mandatory projected context; easy-intent diagnostic routes as standard."),
    ("semantic_paraphrase_generation", "Strict paraphrase generation", SCHEMA,
     "generation", None, TIERS, "Meaning preservation and fluent novel wording; human blind review required for formal evidence."),
    ("semantic_paraphrase_recognition", "Strict paraphrase recognition", SCHEMA,
     "recognition", None, TIERS, "Select the equivalent sentence; distinct from generating a rewrite."),
    ("semantic_entailment_equivalence", "Entailment / equivalence", ENTAILMENT,
     "entailment", None, TIERS, "Five-way bidirectional semantic relation; uncertain may abstain."),
    ("contextual_lexical_relation", "Contextual lexical relation", LEXICAL,
     "entailment", None, TIERS, "Paired directional controls, not merely lexical similarity."),
    ("semantic_evaluator_calibration", "Semantic evaluator calibration / judging", CALIBRATION,
     "entailment", None, TIERS, "Semantic judgement calibration, distinct from typed evaluation and adjudication roles."),
    ("narrative_order", "Narrative temporal order", NARRATIVE,
     "ordering", None, TIERS, "Order all events subject to explicit partial-order constraints."),
    ("bytefables_clause_diversity", "ByteFables clause diversity", DIVERSITY,
     "generation", "clause", ("standard",), "Matched public synthetic fixture-bank strategies; three attempts per source, not independent samples."),
    ("bytefables_story_diversity", "ByteFables story diversity", DIVERSITY,
     "generation", "story", ("standard",), "Matched public synthetic fixture-bank strategies; three attempts per source, not independent samples."),
    ("bytefables_clause_repeat", "ByteFables clause repeat consistency", REPEAT,
     "generation", "clause", ("standard",), "Identical prompt repeated three times; loopback OpenAI control only, not three independent texts."),
    ("bytefables_story_repeat", "ByteFables story repeat consistency", REPEAT,
     "generation", "story", ("standard",), "Identical prompt repeated three times; loopback OpenAI control only, not three independent texts."),
    ("step_specialization_classifier", "Step specialization / difficulty classifier",
     "step-workload-classifier-v2", "role_and_difficulty", None, TIERS,
     "Joint exact role/tier advisory classification; does not override explicit difficulty or replace the existing typed classification role."),
    ("pragmatic_paraphrase", "Pragmatic paraphrase (draft)", VERSION,
     "message_preservation", None, (),
     "Exposed low-stakes message-preservation development only. No tier assignment, formal gate, human-authenticated holdout, or recovery-phrase scope."),
)

# Each entry is a selected, committed development result (not exhaustive), with
# explicit measured denominator and provenance. Never count these as strict
# qualifications. The index/report digests bind the copied public summaries.
DEVELOPMENT_EVIDENCE: dict[tuple[str, str], dict[str, Any]] = {
    ("home_native_free_text_synthesis", "standard"): {'correct': 5,
 'invalid_evidence_answers': 3,
 'method': 'Actual compiled Home free-text screen, direct native text transport; rejected bounded '
           'answer forms, holdout untouched',
 'model': 'Qwen3 4B Instruct 2507',
 'planned': 12,
 'qualification': False,
 'scored': 12,
 'source_path': 'benchmarks/evidence/2026-12-28-cloud-qwen3-instruct2507-native-home-freetext-standard-negative/index.json',
 'source_sha256': '3a6b1ba8056dab39e75e7d02aaa18be0a4148c319c5bd57041e53be5ecf9db31'},
('bytefables_clause_diversity', 'standard'): {'correct': 0,
                                               'method': 'Raw authored generation screen; not independent '
                                                         'attempts',
                                               'model': 'Qwen3.5 2B',
                                               'needs_review': 27,
                                               'planned': 48,
                                               'qualification': False,
                                               'scored': 48,
                                               'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                               'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('bytefables_clause_repeat', 'standard'): {'correct': 0,
                                            'method': 'Raw authored repeat screen; not independent attempts',
                                            'model': 'Qwen3.5 2B',
                                            'needs_review': 29,
                                            'planned': 48,
                                            'qualification': False,
                                            'scored': 48,
                                            'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-v4-narrative-repeat-checkpoint-advisory/index.json',
                                            'source_sha256': '41a7b32973e446638507e43921b82d8fb075183a4952c6559c421226f379c745'},
 ('bytefables_story_diversity', 'standard'): {'correct': 0,
                                              'method': 'Raw authored generation screen; not independent '
                                                        'attempts',
                                              'model': 'Qwen3.5 2B',
                                              'needs_review': 19,
                                              'planned': 48,
                                              'qualification': False,
                                              'scored': 48,
                                              'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                              'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('bytefables_story_repeat', 'standard'): {'correct': 0,
                                           'method': 'Raw authored repeat screen; not independent attempts',
                                           'model': 'Qwen3.5 2B',
                                           'needs_review': 3,
                                           'planned': 48,
                                           'qualification': False,
                                           'scored': 4,
                                           'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-v4-narrative-repeat-checkpoint-advisory/index.json',
                                           'source_sha256': '41a7b32973e446638507e43921b82d8fb075183a4952c6559c421226f379c745'},
 ('contextual_lexical_relation', 'complex'): {'abstained': 0,
                                              'correct': 6,
                                              'false_equivalent': 2,
                                              'method': 'Authored directional screen; independently regraded '
                                                        'archive',
                                              'model': 'DeBERTa-v3-base',
                                              'planned': 10,
                                              'qualification': False,
                                              'scored': 10,
                                              'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                              'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('contextual_lexical_relation', 'simple'): {'abstained': 0,
                                             'correct': 8,
                                             'false_equivalent': 2,
                                             'method': 'Authored directional screen; independently regraded '
                                                       'archive',
                                             'model': 'DeBERTa-v3-base',
                                             'planned': 10,
                                             'qualification': False,
                                             'scored': 10,
                                             'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                             'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('contextual_lexical_relation', 'standard'): {'abstained': 0,
                                               'correct': 6,
                                               'false_equivalent': 2,
                                               'method': 'Authored directional screen; independently '
                                                         'regraded archive',
                                               'model': 'DeBERTa-v3-base',
                                               'planned': 10,
                                               'qualification': False,
                                               'scored': 10,
                                               'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                               'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('narrative_order', 'complex'): {'correct': 1,
                                  'method': 'Authored partial-order screen',
                                  'model': 'Qwen3.5 2B',
                                  'planned': 3,
                                  'qualification': False,
                                  'scored': 3,
                                  'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-v4-narrative-repeat-checkpoint-advisory/index.json',
                                  'source_sha256': '41a7b32973e446638507e43921b82d8fb075183a4952c6559c421226f379c745'},
 ('narrative_order', 'simple'): {'correct': 2,
                                 'method': 'Authored partial-order screen',
                                 'model': 'Qwen3.5 2B',
                                 'planned': 3,
                                 'qualification': False,
                                 'scored': 3,
                                 'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-v4-narrative-repeat-checkpoint-advisory/index.json',
                                 'source_sha256': '41a7b32973e446638507e43921b82d8fb075183a4952c6559c421226f379c745'},
 ('narrative_order', 'standard'): {'correct': 2,
                                   'method': 'Authored partial-order screen',
                                   'model': 'Qwen3.5 2B',
                                   'planned': 3,
                                   'qualification': False,
                                   'scored': 3,
                                   'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-v4-narrative-repeat-checkpoint-advisory/index.json',
                                   'source_sha256': '41a7b32973e446638507e43921b82d8fb075183a4952c6559c421226f379c745'},
 ('semantic_entailment_equivalence', 'complex'): {'abstained': 1,
                                                  'correct': 13,
                                                  'false_equivalent': 0,
                                                  'method': 'Authored directional screen; independently '
                                                            'regraded archive',
                                                  'model': 'DeBERTa-v3-base',
                                                  'planned': 15,
                                                  'qualification': False,
                                                  'scored': 15,
                                                  'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                                  'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('semantic_entailment_equivalence', 'simple'): {'abstained': 0,
                                                 'correct': 13,
                                                 'false_equivalent': 0,
                                                 'method': 'Authored directional screen; independently '
                                                           'regraded archive',
                                                 'model': 'DeBERTa-v3-base',
                                                 'planned': 15,
                                                 'qualification': False,
                                                 'scored': 15,
                                                 'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                                 'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('semantic_entailment_equivalence', 'standard'): {'abstained': 0,
                                                   'correct': 12,
                                                   'false_equivalent': 0,
                                                   'method': 'Authored directional screen; independently '
                                                             'regraded archive',
                                                   'model': 'DeBERTa-v3-base',
                                                   'planned': 15,
                                                   'qualification': False,
                                                   'scored': 15,
                                                   'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                                   'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('semantic_evaluator_calibration', 'complex'): {'abstained': 0,
                                                 'correct': 13,
                                                 'false_equivalent': 0,
                                                 'method': 'Authored directional screen; independently '
                                                           'regraded archive',
                                                 'model': 'DeBERTa-v3-base',
                                                 'planned': 15,
                                                 'qualification': False,
                                                 'scored': 15,
                                                 'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                                 'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('semantic_evaluator_calibration', 'simple'): {'abstained': 1,
                                                'correct': 12,
                                                'false_equivalent': 0,
                                                'method': 'Authored directional screen; independently '
                                                          'regraded archive',
                                                'model': 'DeBERTa-v3-base',
                                                'planned': 15,
                                                'qualification': False,
                                                'scored': 15,
                                                'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                                'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('semantic_evaluator_calibration', 'standard'): {'abstained': 2,
                                                  'correct': 11,
                                                  'false_equivalent': 1,
                                                  'method': 'Authored directional screen; independently '
                                                            'regraded archive',
                                                  'model': 'DeBERTa-v3-base',
                                                  'planned': 15,
                                                  'qualification': False,
                                                  'scored': 15,
                                                  'source_path': 'benchmarks/evidence/2026-12-28-cloud-deberta-v3-base-semantic-negative/index.json',
                                                  'source_sha256': '76a1a025ec8e6e7357cbf24455eacf89fc25c37fc0721bfbf77b57d090904cc9'},
 ('semantic_paraphrase_generation', 'complex'): {'correct': 2,
                                                 'method': 'Raw strict authored screen; unresolved '
                                                           'generation needs human holdout',
                                                 'model': 'Qwen3.5 2B',
                                                 'needs_review': 4,
                                                 'planned': 6,
                                                 'qualification': False,
                                                 'scored': 6,
                                                 'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                                 'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('semantic_paraphrase_generation', 'simple'): {'correct': 2,
                                                'method': 'Raw strict authored screen; unresolved generation '
                                                          'needs human holdout',
                                                'model': 'Qwen3.5 2B',
                                                'needs_review': 4,
                                                'planned': 6,
                                                'qualification': False,
                                                'scored': 6,
                                                'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                                'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('semantic_paraphrase_generation', 'standard'): {'correct': 0,
                                                  'method': 'Raw strict authored screen; unresolved '
                                                            'generation needs human holdout',
                                                  'model': 'Qwen3.5 2B',
                                                  'needs_review': 6,
                                                  'planned': 6,
                                                  'qualification': False,
                                                  'scored': 6,
                                                  'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                                  'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('semantic_paraphrase_recognition', 'complex'): {'correct': 6,
                                                  'method': 'Raw strict authored screen; unresolved '
                                                            'generation needs human holdout',
                                                  'model': 'Qwen3.5 2B',
                                                  'needs_review': 0,
                                                  'planned': 6,
                                                  'qualification': False,
                                                  'scored': 6,
                                                  'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                                  'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('semantic_paraphrase_recognition', 'simple'): {'correct': 6,
                                                 'method': 'Raw strict authored screen; unresolved '
                                                           'generation needs human holdout',
                                                 'model': 'Qwen3.5 2B',
                                                 'needs_review': 0,
                                                 'planned': 6,
                                                 'qualification': False,
                                                 'scored': 6,
                                                 'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                                 'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('semantic_paraphrase_recognition', 'standard'): {'correct': 6,
                                                   'method': 'Raw strict authored screen; unresolved '
                                                             'generation needs human holdout',
                                                   'model': 'Qwen3.5 2B',
                                                   'needs_review': 0,
                                                   'planned': 6,
                                                   'qualification': False,
                                                   'scored': 6,
                                                   'source_path': 'benchmarks/evidence/2026-12-28-dragon-qwen35-2b-semantic-eight-screens-advisory/index.json',
                                                   'source_sha256': '102f20d36fb383b41907dab04ddb476fc21bea6061cb67d06db875b6262b73a2'},
 ('step_specialization_classifier', 'complex'): {'abstained': 24,
                                                 'correct': 26,
                                                 'method': 'Independent generated-template diagnostic; not '
                                                           'natural-world qualification',
                                                 'model': 'MiniLM-L6-v2 + logistic head',
                                                 'planned': 53,
                                                 'qualification': False,
                                                 'scored': 53,
                                                 'source_path': 'docs/benchmarks/step-workload-classifier-v2/holdout-report.json',
                                                 'source_sha256': 'd87837bc36599b8cfdd7349a8a3adb00901f973a91683824ec99fbfd204b0f75'},
 ('step_specialization_classifier', 'simple'): {'abstained': 417,
                                                'correct': 126,
                                                'method': 'Independent generated-template diagnostic; not '
                                                          'natural-world qualification',
                                                'model': 'MiniLM-L6-v2 + logistic head',
                                                'planned': 563,
                                                'qualification': False,
                                                'scored': 563,
                                                'source_path': 'docs/benchmarks/step-workload-classifier-v2/holdout-report.json',
                                                'source_sha256': 'd87837bc36599b8cfdd7349a8a3adb00901f973a91683824ec99fbfd204b0f75'},
 ('step_specialization_classifier', 'standard'): {'abstained': 56,
                                                  'correct': 38,
                                                  'method': 'Independent generated-template diagnostic; not '
                                                            'natural-world qualification',
                                                  'model': 'MiniLM-L6-v2 + logistic head',
                                                  'planned': 110,
                                                  'qualification': False,
                                                  'scored': 110,
                                                  'source_path': 'docs/benchmarks/step-workload-classifier-v2/holdout-report.json',
                                                  'source_sha256': 'd87837bc36599b8cfdd7349a8a3adb00901f973a91683824ec99fbfd204b0f75'}}


def _counts(suite: str, mode: str, tier: str) -> dict[str, Any]:
    if suite == HOME_SUITE:
        return {"development": 12, "screen": 12, "formal_holdout": HOME_HORIZONS[tier],
                "easy_intent_diagnostic": {"screen": 12, "holdout": 563,
                                           "actual_tier": "standard", "separate": True}
                if tier == "standard" else None}
    if suite == SCHEMA:
        return {split: sum(c.mode == mode for c in cases(tier, split))
                for split in ("screen", "extended")}
    generators = {ENTAILMENT: entailment_cases, LEXICAL: lexical_cases,
                  CALIBRATION: calibration_cases, NARRATIVE: narrative_cases}
    if suite in generators:
        return {split: len(generators[suite](tier, split)) for split in ("screen", "extended")}
    if suite in (DIVERSITY, REPEAT):
        # diversity_cases validates 8 screen and 24 extended matched groups,
        # two codec sources per group and three attempts; repeat_cases retains
        # the natural strategy and repeats it three times.
        return {"screen": 48, "extended": 144, "screen_source_groups": 8,
                "extended_source_groups": 24, "attempts_per_source": 3,
                "independent_cases": False, "external_public_bank_required": True}
    if suite == "step-workload-classifier-v2":
        return {"screen": 12, "diagnostic_holdout": {"simple": 563, "standard": 110, "complex": 53}[tier]}
    raise ValueError("Unknown benchmark scope")


def new_scope_cells(policy: dict[str, tuple[int, float]]) -> list[dict[str, Any]]:
    result = []
    for role, label, suite, mode, unit, applicable, description in SCOPES:
        for tier, (horizon, target) in policy.items():
            eligible = tier in applicable
            measured = DEVELOPMENT_EVIDENCE.get((role, tier)) if eligible else None
            if not eligible:
                status = ("unreachable" if suite == HOME_SUITE else
                          "draft_not_tiered" if suite == VERSION else "not_applicable")
                formal = "not_applicable"
                counts = {"untiered_total_exposed_draft_cases": len(DRAFT_CASES)} if suite == VERSION else {}
                horizon = None
                target = None
            else:
                counts = _counts(suite, mode, tier)
                status = "advisory_only" if measured else "unqualified"
                if suite == HOME_SUITE:
                    formal = "exact_runtime_holdout_pending"
                    horizon = HOME_HORIZONS[tier]
                    target = HOME_TARGETS[tier]
                elif suite == "step-workload-classifier-v2":
                    formal = "diagnostic_only_no_formal_receipt"
                else:
                    formal = "human_authenticated_holdout_pending"
                    # Formal gate works on an independent group horizon; the
                    # authored screen/extended sample counts above are not it.
                    counts["formal_holdout_minimum_groups"] = horizon
            result.append({
                "role": role, "role_label": label, "difficulty": tier,
                "horizon": horizon, "target": target, "eligible": eligible,
                "status": status, "scope_kind": "benchmark_scope",
                "suite": suite, "mode": mode, "unit": unit, "scope": description,
                "formal_status": formal, "planned_cases": counts,
                "development_evidence": measured,
                "qualifications": [],
                "production_qualified": False,
                "deployment_availability": "not_checked",
                "live_admission": "separate_required",
            })
    return result
