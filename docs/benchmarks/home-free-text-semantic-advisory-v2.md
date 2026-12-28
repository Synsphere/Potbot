# Home free-text semantic advisory grader (development v2 draft)

This is a separate, opt-in advisory audit of the exposed v1 development
and screen cohorts. It does not alter the frozen
`home-free-text-bounded-synthesis-v1` cases, exact answers, packet receipts,
signed evidence, sample sizes, thresholds, safety gate, or runtime routes.
No qualification holdout is accepted by this module. No inference is
dispatched. No model can be promoted by its results.

## Observed coverage gap

The Home standard screen task `Add 20007 to 3. State the total in one
sentence. No tools.` has reference 20010. The actual retained response
`The total of 20007 and 3 is 20010.` is arithmetically correct and is a
complete declarative sentence. It is not one of the eight literal v1
positive forms, so v1 rejects it. The new audit recomputes the reference
from the task, checks the **whole** sentence including both exact operands
and result, and records `objective_match` while keeping
`legacy_v1_accepted: false`. This exposed observation is a development
regression, not a new independent case. It does not retrospectively
change any score.

The audit also does not union the old whitelist with new answers.
For example, v1 accepts "items remaining" for an addition-only task
and a "current amber" assertion in an amber-only standard selection
task. Those extra semantic claims do not follow from the supplied task.
The v2 objective grammar refuses those variants. It is intentionally
narrow and abstains on other novel natural wording pending review.

## Objective and human review lanes

- **Arithmetic:** exact task parsing and independent addition or
  stock calculation; exact integer result; if operands are supplied,
  check all of them including multiplicity and prescribed stock
  operation order. Standard addition is commutative. Accept a bounded
  set of complete declarative result/operation sentences, including
  well-formed thousands grouping. Do not extract a correct-looking number
  from a longer assertion, incorrect calculation, denial, or contradiction.
- **Text and logic:** recompute the selected label from the actual
  colour/current-status or unlocked/red constraints. Match the exact
  identifier and a full bounded assertion, not the expected label
  as a substring. Correct identifiers with new property assertions
  outside the grammar are unresolved rather than automatically accepted.
- **Evidence:** recompute the reference from the same projected,
  completed, receipted lane that appears in the actual synthesizer packet.
  Accept only explicit unverified download/label, conflicting verified
  findings, or the exact uniquely supported label as appropriate.
  Failure to verify does not prove either download success or failure;
  hypotheses and critiques are not evidence. Unsupported or conflicting
  claims cannot enter the objective-match lane.
- **Envelope:** finish must be stop, response a single bounded plain-text
  declarative sentence (optional terminal period), no second sentence,
  Markdown or JSON. Recognized whole-answer wrong operands, result, label,
  unsupported status or explicit negation/contradiction are
  `known_mismatch`; other novel prose, explanatory or contrasting
  clauses remain unresolved for review, never positive credit. The
  grammar is not a general natural-language proof engine.

The audit reports independent `legacy_v1_accepted` and
`advisory_status`: `objective_match`, `known_mismatch`,
`invalid_format`, or `needs_blind_review`. It does not compute a new
qualification rate or treat a pending review as success. All outputs
explicitly disable qualification, training, human-validated gold and
automatic promotion.

## Offline entry point

```sh
PYTHONPATH=src python -m potbot.evaluation.home_free_text_dev manifest --split screen --level standard
# Case ID comes from the manifest; response is the exact original retained text.
printf '%s' '{"response":"The total of 20007 and 3 is 20010.","finish":"stop"}' |
  PYTHONPATH=src python -m potbot.evaluation.home_free_text_dev audit --split screen --level standard CASE_ID

# Novel wording only: emit a blinded manual-review packet.
printf '%s' '{"response":"Those two numbers add up to 20010.","finish":"stop"}' |
  PYTHONPATH=src python -m potbot.evaluation.home_free_text_dev blind --split screen --level standard CASE_ID
```

The manifest pins the exact v1 reference hash, source file hash and separate
advisory grader hash. The audit retains the v1 outcome, original raw-reply/
finish hash, case ID, manifest hash and review ID where applicable. The
blinded review packet contains the exact task, projected controller context
and verified evidence, candidate, opaque review ID and packet digest. It
omits reference answers, old grades, model identity and accepted text lists.
Reviewers assess the whole answer independently as equivalent,
non-equivalent or uncertain, plus separate fluency. This module does not
automatically adjudicate, trust or promote review outcomes. Preserve raw
receipts and the original scores; retain independently signed human reviews
separately and resolve disagreements before any future rubric validation.

A future qualification version must freeze independent unseen case families,
validate the objective grammar and separately human-adjudicate novel prose,
and carry forward the strict evidence safety gate. No newly accepted
development wording or exposed case may be used to inflate the original
holdout. Keep the old role scope/results and the new advisory candidate
distinct. A Home response synthesizer qualification still does not qualify
other mandatory roles or end-to-end execution.
