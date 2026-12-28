# Paraphrase model screening (v1)

A research screen for selecting models to investigate ByteFables recall confusions.
Uses existing Potbot model transport and resumable journal, but is advisory only:
no router role/grant, automatic qualification, or deployment changes. All input
is synthetic public text; never supply genuine recovery phrases or secrets.

## Workloads

- Generation: one meaning-preserving rewording, exact JSON field `paraphrase`.
  Finite authored alternatives give conservative known-correct reference matches.
  Copies, known meaning changes and malformed answers are distinct. Novel text
  is `needs_review`, not automatically a semantic failure.
- Recognition: choose the only meaning-preserving sentence from four options;
  report separately from generation. Each pair uses separate stateless calls.
- Easy (`simple`): lexical, role direction, negation. Medium (`standard`):
  quantities, chronology, modality. Difficult (`complex`): necessary conditions,
  attribution/uncertainty, exceptions. Screen = 12 cases per tier; extended = 72
  per tier, disjoint source strings. Template families recur, so this is not
  independent natural-language qualification evidence.

## Running

Use a JSON document containing one actual installed `ModelTarget` (same shape as
an entry in the existing agentic benchmark roster). It needs the `synthesis`
role and the exact declared revision, endpoint and output bound. Run:

```sh
uv run python -m potbot.evaluation.paraphrase_benchmark --target target.json \
  --tier simple --split screen --profile raw-v1 --output runs/paraphrase/candidate/simple \
  --confirm-inference
```

Use the existing authorized free hosted provider policy if needed. The runner
requires explicit inference permission and does not download models or schedule
jobs. Local resource admission uses existing spare-RAM checks. Compare matched
case lists and output budgets on Dragon CPU/GPU and authorized hosted runtimes.
Use a separate output directory per model/profile/tier/split. `--max-new-cases`
limits new attempts; existing manifest/journal records are reused and regraded.

`report.json` separates both workloads, reference matches, copies, known wrong
answers, malformed results and review-needed results, with latency and retained
per-case token/billing receipts (unknown stays null). Held or remaining cases
are explicit. `review.json` exports novel generated text with source and opaque
review IDs, without model name. Combine across models, shuffle and blind before
independent review of bidirectional entailment, grammar and lexical/syntactic
diversity. Reference matches can be used as conservative screening signals, but
unknowns must not be silently counted as semantic errors. Recognition alone is
not paraphrase generation ability. This prototype does not adjudicate novel
outputs or estimate distribution-wide accuracy. Before deployment, expand to
independently authored natural-language holdouts, multiple samples per prompt,
calibrated reviewers and uncertainty estimates. No model results are claimed by
unit tests.
