# Pragmatic message preservation (development candidate v1)

This is a separate opt-in paraphrase role proposal. It measures whether a
natural restatement serves the same communicative purpose in an ordinary
low-stakes situation, even if a minor shade of meaning changes. It does **not**
replace exact bidirectional entailment, lexical relation classification,
evaluator calibration, safety checks, or recovery-phrase tests. Existing
strict answers, evidence, thresholds and routes are unchanged.

## Two independent questions

- **Strict semantic relation:** Record equivalent, forward_only, reverse_only,
  contradiction, neither, or uncertain as before. Do not relabel a strict
  result based on the pragmatic decision.
- **Message preservation:** Independently assess the central message,
  protected constraints, fluency, context and nuance. A small, non-material
  shift is acceptable only when the recipient could use the restatement for
  the same purpose without losing or adding a substantive commitment.

For example, the two exposed optional-inspection pairs that were unresolved
under strict semantic review are:

| Source | Candidate |
|---|---|
| Dara may inspect the clock, but is not required to. | It is possible for Dara to examine the clock, yet there is no obligation for her to do so. |
| Hugo may inspect the bicycle, but is not required to. | It is possible for Hugo to examine the bicycle, yet he is not obligated to do so. |

In an explicitly ordinary, informal context where authorization or safety
permission is not involved, their intended message may simply be that the
activity is optional. A reviewer can mark that message preserved while
retaining an uncertain or non-equivalent *strict* relation. The strict
relation may distinguish permission from possibility. This is a proposed
development policy consistent with the user's clarification, **not** a human
calibration label or a retrospective change to the original unresolved
scores. When the context concerns actual authorization, capability alone
cannot stand in for permission.

## Protected constraints

A pragmatic assessment cannot forgive changed negation, exact quantities
or bounds, actors, roles, entities, chronology, attribution, obligations
or commitments. In critical contexts (legal or safety-significant
permission, formal procedures, high-consequence communications), only
strict equivalence with no nuance shift can preserve the statement.
Recovery phrases and exact-identity material are excluded entirely;
semantic similarity does not establish recoverability or exact identity.

Unknown context, incomplete ratings, conflicting review fields, uncertainty
in the central message or protected propositions, or unexplained minor
nuance must abstain. Contradiction is never a minor shift. Unfluent wording
is separately rejected. A major change to the intended message remains
non-preserving even if the candidate sounds fluent or has overlapping words.

## Offline development entry point

```sh
PYTHONPATH=src python -m potbot.evaluation.pragmatic_paraphrase_dev manifest
PYTHONPATH=src python -m potbot.evaluation.pragmatic_paraphrase_dev blind > pragmatic-review.json
PYTHONPATH=src python -m potbot.evaluation.pragmatic_paraphrase_dev prompt pragdev-v1-optional-clock
# Supply a separately recorded human assessment:
PYTHONPATH=src python -m potbot.evaluation.pragmatic_paraphrase_dev assess < human-assessment.json
```

The `manifest` has 14 unvalidated draft pairs drawn from exposed development
examples and newly authored contrasts. It binds the policy, fields and
cases with a canonical manifest SHA-256. The `blind` packet excludes author
rationale and contains no model identity or provisional answers. The
`prompt` command emits a new ID, prompt hash and manifest binding; it refuses
unknown and recovery contexts, supplies strict instructions for critical
contexts, and makes no inference request.

The assessor accepts an exact JSON record with:
- `manifest_sha256` and `case_id`: exact values from the blind packet;
- `reviewer_id`: self-reported reviewer identifier (not an authenticated signature);
- `strict_relation`: the separate five-way label, or `uncertain`;
- `fluent`, `context_confirmed`: booleans or null when unresolved;
- `central_message`, `protected_constraints`: each `preserved`, `changed`, or `uncertain`;
- `nuance`: `none`, `minor`, `material`, or `uncertain`;
- `notes`: explanation, required for minor nuance credit.

The output retains the input assessment, exact strict relation, manifest and
review hashes, and a separate advisory decision/reason:
`message_preserved`, `strict_only_preserved`, `not_preserved`, `abstain`, or
`out_of_scope`. It does not authenticate the reviewer, rewrite any legacy
grade, or accept an answer solely because its wording resembles a draft.
A self-reported assessment is not validated ground truth. All outputs have
qualification, training and automatic promotion disabled.

Before any future independent qualification, define its separate role,
validate the precise rubric with independent human reviewers (including
adversarial near-equivalents and protected constraints), adjudicate
disagreements, and freeze a genuinely unseen family-level holdout. Keep
strict and pragmatic evidence separate. Do not use these 14 exposed
development examples as held-out cases or change the current formal gate.
