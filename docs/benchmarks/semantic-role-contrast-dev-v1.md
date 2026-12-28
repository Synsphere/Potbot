# Semantic role contrast development fixture v1

`potbot-semantic-role-contrast-dev-v1` is a separate, public-synthetic **development-only** fixture. It never redefines existing paraphrase, entailment, contextual lexical, evaluator calibration, or other benchmark truth. It is not an independently human-authenticated holdout, production qualification, training corpus, permission grant, or recovery-phrase evaluator. No model inference was performed in preparing v1.

## Why this contrast

The prior exact RoBERTa-base FP32 ONNX development screens found errors only on gold `neither`: incompatible predictions for independently compatible facts and false equivalence on a homophone pair. Its evaluator calibration was 12/15 (two abstentions, one false contradiction); contextual lexical was 8/10 (the same homophone pair falsely equivalent in both presentations). A higher confidence threshold, reverse consistency, or relabeling cannot establish meaning. Keep the earlier grades unchanged. This fixture instead uses newly authored separate scenarios and measures whether another candidate avoids these specific failures without losing direction or negation.

## Frozen v1 plan

The fixture at `benchmarks/fixtures/semantic-role-contrast-dev-v1/` has 18 distinct authored source families, three each of compatible independent facts, homophones, explicit contradictions, equivalent controls, directional specificity-forward, and directional specificity-reverse. Present each family in both directions: 36 rows, **18 family groups, not 36 independent cases**. These groups are authored and non-overlapping within this fixture; they are not evidence of independent natural-language causality or human gold quality. The tests reject normalized sentence overlap with existing public paraphrase/entailment/calibration/lexical/narrative controls. No real recovery phrase, credential, account data, or external tool is needed.

The public-to-model document is `inference.json` (opaque case IDs, A/B texts, generic closed relation prompt); `gold.json` is a separate offline reference with family/category/direction/expected relation. Never include the gold document or metadata in inference. A closed NLI transport may take only A/B inputs, with its exact model/runtime/label mapping and both actual orientations separately pinned. The fixture does not select or change a model-specific mapping or threshold. `manifest.json` binds the exact canonical JSON SHA-256 values (UTF-8, sorted keys, compact separators, non-ASCII preserved, no NaN):

- Inference: `1463790b0253bbd6954b53c1768709e5920e41f01e81c3df98028627e06c19c6`
- Gold: `74531e0ab01fcffd27c17b65666e6ff1ff084c0b723f3ef54522a4992bf45ca6`

Before any separately authorized inference, record these digests, actual prompt/packet hashes and exact runtime identity in the durable experiment manifest; keep an independent audit copy. Follow the existing intent/terminal journal/no-replay rules and resource admission. Do not use a model's generated answers to create the gold or retune a threshold on these results, and do not relabel an observed result as an independent holdout.

## Objective offline grading

```sh
# Export only; use an empty/new directory to avoid overwrites.
PYTHONPATH=src python -m potbot.evaluation.semantic_role_contrast_dev export /tmp/role-contrast-v1
# A JSON object mapping case_id to a raw JSON response string; no model launch.
PYTHONPATH=src python -m potbot.evaluation.semantic_role_contrast_dev grade replies.json
# Objective fixture and grade tests (stdlib; no model files or external services).
PYTHONPATH=src python -m unittest discover -s tests/unit -p test_semantic_role_contrast_dev.py -v
```

The grader reuses the strict existing `parse_answer` parser. An exact `{"relation":"..."}` is required; `uncertain` is an abstention, malformed/extra/duplicate JSON fields are invalid, absent IDs are unscored, and unknown IDs or duplicate top-level keys are rejected. It grades presentation outcomes and independent error counters (false equivalent on any non-equivalent row; false contradiction on a compatible `neither`), plus family groups both correct, both definite, and direction consistent. A consistently incorrect reverse pair is not scored as correct. Transport finish reason and runtime verification remain external constraints; a JSON answer alone is not a terminal receipt.

For candidate selection only, compare a predeclared exact configuration on this fresh development plan against a baseline. The measurable desired contrast is fewer false-equivalences and false-contradictions on the six compatible/homophone source groups, without lost explicit contradiction/equivalence/directional control accuracy or hiding errors through abstention. Require zero false-equivalent and zero false-contradiction on the neutral controls, with group-level counts and full error distribution reported; do not use a score here as a formal gate. A future genuinely human-authenticated natural holdout must be distinct and meet its own independently approved authority, gold, grouping, scoring, runtime, and release conditions.
