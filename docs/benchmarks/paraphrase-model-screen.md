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

## Additional advisory workloads (versioned)

Use new output directories. Existing v1 manifests, fixture lists and journal
identities are unchanged. The new suites retain the existing transport, explicit
inference authorization and free hosted policy. They do not grant routing roles.

**Entailment** — `--suite potbot-entailment-v1`. Across the three tiers and two
splits there are 90 authored pairs, 15 per tier/split, balanced among equivalent,
forward-only, reverse-only, contradiction and compatible-but-neither. `uncertain`
is accepted as an abstention, not a correct gold response. Report the full
confusion matrix and missing cases. Three source groups per tier/split are too
few for a production qualification. The public fixtures use stipulated readings
of ordinary statements; human review of ambiguity and independently authored
holdout pairs are required. The transport currently uses the existing synthesis
capability, not a new evaluator routing permission.

**ByteFables diversity** — obtain the verified public artifact from ByteFables
PR #101 (run 52210374377, artifact 18016805077, ZIP SHA-256
`5e280f1fe0a271462b9b3789faa5e261cca8f268fd4b8b8aea5418bbc4c870b3`). Extract
`paraphrase-bank.json`. Use `--suite potbot-bytefables-diversity-v1 --bank
paraphrase-bank.json --tier standard --unit clause` (or `--unit story`).
The tier is a fixed compatibility label here, not an empirically calibrated
challenge level. Three prompt strategies per source (natural wording, lexical
variation and syntactic variation); 48 screen or 144 extended calls per unit.
These are different prompts, not independent stochastic draws. The two units
have separate runs, and paired codec groups stay in the same split. The loader
checks structure and claimed frozen identifiers; it does not authenticate an
arbitrary external bank. Only use verified public fixture artifacts. Novel
outputs have no semantic gold label and require independent review.

```sh
uv run python -m potbot.evaluation.paraphrase_benchmark --target target.json \
  --suite potbot-entailment-v1 --tier standard --split screen \
  --output runs/nli/candidate/standard --confirm-inference
uv run python -m potbot.evaluation.paraphrase_benchmark --target target.json \
  --suite potbot-bytefables-diversity-v1 --bank paraphrase-bank.json \
  --tier standard --unit clause --split screen \
  --output runs/diversity/candidate/clause --confirm-inference
```

## Blinded review of existing and new generation runs

No inference required. Compare matched source definitions, tier and split, with
separate identity per model/adapter. All non-copy valid generations are sent
for review, not just the unknown reference matches. Identical source/candidate
pairs are reviewed once, and the per-attempt denominator is retained. The
review packet contains only public text pairs and opaque IDs; store the private
index separately and never share it with reviewers. Public authored controls
are interleaved without labels; a reviewer with prior exposure could recognize
them, so these controls alone are not sufficient independent calibration.

```sh
uv run python -m potbot.evaluation.paraphrase_review prepare \
  --runs runs/model-a runs/model-b --packet blind.json --private-index private.json
```

Each independent reviewer returns a JSON object of the following shape,
with the packet hash from the private coordinator and the five relation labels
or `uncertain`. Fluency is judged independently; neither reviewer sees model
identity or the other reviewer's answers.

```json
{"reviewer_id":"reviewer-a","packet_sha256":"<packet hash>","ratings":[{"review_id":"<item id>","relation":"equivalent","fluent":true}]}
```

```sh
uv run python -m potbot.evaluation.paraphrase_review score \
  --packet blind.json --private-index private.json \
  --reviews review-a.json review-b.json --output reviewed-results.json
```

Unanimous equivalent/fluent judgements count as accepted; disagreement,
uncertainty and missing reviews remain unresolved. Report reviewer control
accuracy by class, accepted-fraction bounds over all assigned generation
attempts, mean distinct accepted wordings per source, and latency/token/billing
summaries with explicit known counts. Bounds are not confidence intervals.
The tool never ranks models or promotes them automatically. Reviewer identities
are declared, not independently authenticated; coordinator must enforce genuine
independent review. Input reports are trusted local journal-derived evidence,
not arbitrary claims received from third parties.

## Later development plan and promotion gates

1. Expand independently authored and licensed natural-language holdouts, with
   family-level splits and two independent label reviewers. Audit ambiguous
   controls before freezing gold; include minimal pairs and direction reversal.
2. Qualify semantic evaluators on separately held-out evidence (calibrated
   uncertainty, class-specific accuracy, disagreement and coverage); prevent
   evaluator self-scoring, shared-model bias and leakage. No numerical routing
   cutoff is chosen by this advisory work.
3. Add a dedicated lexical-confusion suite distinguishing exact synonymy,
   directional entailment, plausible but wrong substitutions, homophones and
   contextual sense changes. Plausibility predictions are not human error rates.
4. Add narrative reconstruction (ordering with ties and multiple valid orders,
   temporal and causal constraints). Do not force a unique order where the
   source does not imply one.
5. Add independent repeated sampling with recorded generation parameters,
   lexical/syntactic diversity beyond normalized uniqueness, group-level
   uncertainty intervals and held-out model comparison. Validate transport
   adapters and runtime pins across providers.
6. Integrate the advisory suites into the resource-aware qualification scheduler
   after real end-to-end runs. Measure peak RAM/VRAM, residency/loading cost and
   throughput, not just latency and tokens; preserve model identity and budgets.
   Keep these new specialist qualifications separate from broad synthesis.
7. Feed qualified paraphrase/evaluator results into ByteFables' offline fitness
   research with held-out fixture groups, separate coherence and capacity goals,
   and human validation. Never send genuine mnemonic secrets to inference.

This patch adds offline controls and analysis tooling, not measured model
rankings. Full Potbot integration CI and actual model inference remain necessary.
