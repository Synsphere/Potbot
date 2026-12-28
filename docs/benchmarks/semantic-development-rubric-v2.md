# Semantic benchmark development rubric v2 (draft, opt-in)

This is a **development audit**, not a new production qualification or gold
dataset. All proposed labels, rewrites and variants are pending human
adjudication. These cases are derived from exposed v1 development families
and therefore supply **zero** new independent holdout units. Do not train on
them, import them into a formal holdout, or use them to promote a route.

## Why this exists

The v1 generation grader intentionally accepts a small positive reference
list, rejects known negative and copied answers, and sends novel wording to
`needs_review`. The latter is not a demonstrated semantic error. It is a
reference-coverage limit and a review obligation. A closed-label mismatch is
also not proof of model failure when the authored reference itself admits
multiple ordinary readings.

For example, the published advisory
[cloud reconciliation](../../benchmarks/evidence/2026-12-28-cloud-qwen25-15b-json-object-negative/index.json)
contains 36 paraphrase cases with 21 initially reference-correct, 4
known meaning changes, and 11 unreviewed novel outputs. Two independent
assistant reviews retained the original grades and resolved the novel
outputs as 3 accepted, 3 non-equivalent, 5 unresolved: 24/36 definite
accepted, 7 known wrong, and 5 unresolved. These are advisory reviews, not
human gold, and do not change the underlying immutable evidence. The same
run has one invalid-format narrative answer, one meaning-changed answer
and one correct answer. JSON-object decoding alone did not remove the
format failure.

| Legacy IDs | Distinct issue | Proposed handling |
|---|---|---|
| `simple-01-gen`, `simple-04-gen`, `simple-10-gen` | Reference coverage: passive recipient preserves lender, item and loan; receipt alone loses loan | Exact proposed variants pending review; no automatic semantic acceptance |
| `simple-02-gen`, `simple-05-gen` | Pragmatic search presupposition: did not find vs failed to locate; assistant equivalence/direction disagreement | Retain unresolved result; draft explicit deliberate-search context |
| `standard-00-gen`, `standard-03-gen` | Digits vs spelled-out number at same bound | Proposed exact text variants; no general numeric normalization |
| `standard-01-gen`, `standard-04-gen` | Fronted before-clause preserves chronology | Proposed exact variants, not an unrestricted reordering rule |
| `standard-02-gen`, `standard-05-gen` | may vs can/might can shift permission to ability or possibility; inspect vs look can broaden | Human adjudication, new explicitly separate permission/capability contexts |
| `complex-00-gen`, `complex-03-gen` | Necessary condition preserved by “must return … for … to open”; “solely when” can add timing | Proposed exact necessary-condition variants only; separate time/sufficiency distinctions |
| `complex-01-gen`, `complex-04-gen` | Misplaced narrows lost; independent reported/actual conjunction adds commitment | Preserve genuine non-equivalence and unresolved attribution variants |
| `complex-02-gen`, `complex-05-gen` | Missing exact crate count is a meaning change; same count in active voice or commas is different | Proposed exact count-preserving variants; do not auto-accept count omission |
| `lex-standard-1-0`, `lex-standard-1-1` | Surgical amputation vs removal of damaged leg: potential v1 gold ambiguity | Keep old F/R gold and score; draft literal attached biological limb context and a distinct unambiguous subtype contrast |
| `nli-complex-5-equivalent` | “Not locked” vs “unlocked” assumes lock state is binary; v1 calibration, but not main NLI prompt, stipulates binary state | Keep old gold; draft explicit working locks and mutually exclusive states |

In the published
[bidirectional lexical archive](../../benchmarks/evidence/2026-12-28-dragon-deberta-small-bidirectional-semantic-advisory/index.json),
`lex-standard-1-0` is present. Its surgical phrasing is a candidate for
independent adjudication; do not relabel a historical score based on this
observation. The revised case families are explicitly not replacements for
those old case IDs.

## Offline opt-in entry point

From a checkout (or installed package without setting PYTHONPATH):

```sh
# The unlabelled human packet includes draft cases and exact variant proposals.
PYTHONPATH=src python -m potbot.evaluation.semantic_dev_rubric blind > draft-blind.json
PYTHONPATH=src python -m potbot.evaluation.semantic_dev_rubric manifest > draft-author-register.json

# A new development prompt revision with a new ID and context, no inference.
PYTHONPATH=src python -m potbot.evaluation.semantic_dev_rubric prompt standard-02-gen

# Audit a retained raw response (do NOT post-process the response).
printf '%s' '{"paraphrase":"Basil requires at least six batteries."}' |
    PYTHONPATH=src python -m potbot.evaluation.semantic_dev_rubric audit standard-00-gen

# Draft relation match is explicitly unvalidated, not a qualification pass.
printf '%s' '{"relation":"equivalent"}' |
    PYTHONPATH=src python -m potbot.evaluation.semantic_dev_rubric audit semdev-v2-permission-01
```

The manifest binds the draft cases, exact candidate proposals, prompt
templates, and pending human-adjudication register to a canonical SHA-256.
The audit emits a digest of the exact input string (canonical JSON string
encoding), the manifest hash and unchanged legacy outcome when applicable.
The separate prompt revision binds the precise prompt to its own hash and
distinct draft ID. It is not the legacy prompt; do not run it under an old
effective configuration or compare it as the same experiment.

Legacy format, copied, known-reference-correct and known-reference-wrong
outcomes remain separate. If a known closed-label mismatch has a flagged
potential gold issue, the audit flags it without changing the legacy grade.
Exact proposed variants are merely
`draft_variant_match_needs_human_review`. Novel answers (including synonyms
that merely sound plausible) receive `novel_needs_human_review`. There is no
heuristic that broadly substitutes synonyms, numbers, role order or modals.
A generation answer that reverses a relation or discards a fact may still
be novel before adjudication, not automatically accepted.

The strict JSON parser remains the v1 parser: wrong key, duplicate field,
extra content/field, wrong types and invalid JSON are format failures rather
than semantic successes. Transport errors, truncation, output formatting
and valid-but-wrong answers should be reported separately. Any schema
constraint, token/adapter change or prompt revision is a distinct effective
configuration; do not give post-hoc output repair credit.

## Human adjudication and versioning

1. Keep the original case ID, raw response, original score, old suite
   digest, effective configuration, and review receipts. Do not replace
   previous benchmark artifacts.
2. Two independent humans review the answer-free packet using strict
   bidirectionality, exact quantities and independently assessed fluency.
   Ask for a confidence/ambiguity rationale and whether wording needs
   revision. Hide provisional labels until ratings are recorded. The
   author manifest contains lineage, proposed directions, and rationales and
   is **not** a blind packet.
3. Adjudicate disagreement or ambiguous reference cases explicitly. For
   wording changes create another versioned *development* case, retain
   both IDs and source family lineage. Do not silently normalize a
   broader/narrower verb or reinterpret a deontic modal.
4. In a future, separately approved benchmark revision freeze a signed
   manifest of human-validated labels. Build genuinely independent
   unseen families for formal holdouts, with the existing formal gate
   and exclusion rules. A new model-generated wording, reverse
   presentation, or template instantiation is not an independent
   family. Never use the above exposed pilot to expand a formal holdout.
5. Report original and new revision results separately, including
   unresolved count and format/transport breakdown. No promotion until
   the independently reviewed formal gate is satisfied.

This module is intentionally not wired into the legacy runner, semantic
comparison/promotion matrix, or formal qualification entry point.
