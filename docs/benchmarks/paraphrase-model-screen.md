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

## Contextual lexical relation screen (v1)

Run the advisory `potbot-contextual-lexical-v1` suite with the same transport:

```sh
uv run python -m potbot.evaluation.paraphrase_benchmark --target target.json \
  --suite potbot-contextual-lexical-v1 --tier standard --split screen \
  --output runs/lexical/candidate/standard --confirm-inference
```

There are 30 authored minimal-pair groups, 60 directed judgements overall:
10 per tier/split, two per semantic relation. Both directions are separately
queried and the order is deterministically shuffled. Cases include contextual
synonyms, specificity, direction-sensitive verbs, complements, quantifiers,
related but non-equivalent words and homophones. Interpret literal readings in
the same context, with the explicit nonempty-collection assumption. Some pairs
may have alternative readings; `uncertain` is an abstention, not a gold match.
No relation label measures actual human substitution probability. The test
measures contextual semantic judgement, not whether someone would make the
error or how readily it would be corrected. The category breakdown includes
unscored attempts; pair correctness and reversal consistency are separate.
A consistently incorrect model must not receive correctness credit. Existing
suite versions, manifests, routing permissions and live inference defaults are
unchanged. Use distinct output directories. No automatic promotion.

Next: independently review all authored pairs, add family-disjoint natural
language holdouts and actual grammar-constrained ByteFables alternatives;
qualify contextual generation and judgement separately. Study human confusion
probability only with approved observed recall data. Narrative reconstruction
and repeated stochastic sampling remain separate planned workloads.

## Consolidated benchmark matrix (v4)

This update includes the contextual lexical suite above; **do not apply the
separate v3 lexical patch as well**. The prior generation, entailment and
ByteFables diversity suite definitions remain frozen. Use `semantic_benchmark_matrix`
for a serial, resumable batch. With no `--confirm-inference` it prints the plan
and makes no model calls. Use the same exact ModelTarget JSON, output directory,
profile, and bank when resuming. Each workload retains its own journal. The
matrix stops on an incomplete run or unresolved dispatch; it does not retry a
possibly dispatched request. It does not start/download models, change routing
permissions, or authorize paid calls. Targets must already be available through
the normal Potbot transport. The existing free-hosted policy still applies.

```sh
uv run python -m potbot.evaluation.semantic_benchmark_matrix \
  --targets targets/model-a.json targets/model-b.json \
  --bank paraphrase-bank.json --output runs/semantic-v4
```

Inspect the plan, then add `--confirm-inference` to run it. Optional flags:
`--extended` runs both screen and extended suites; `--repeats` enables explicit
sampling for local OpenAI-compatible targets; `--max-new-cases-per-run N` caps
new dispatches before the matrix pauses. `--measure-process-memory` enables
existing native Ollama lifetime runner peak-RSS evidence, and
`--measure-device-vram` samples whole-device NVIDIA memory for local targets.
Memory instrumentation changes the run identity; use a fresh output root.

| Workload | Screen per target | Extended only | Scope |
|---|---:|---:|---|
| Original generation/recognition | 36 | 216 | Three tiers |
| Entailment | 45 | 45 | Three tiers |
| Contextual lexical relation | 30 | 30 | Three tiers; both directions |
| Evaluator calibration | 45 | 45 | New public authored families, three tiers |
| Narrative reconstruction | 9 | 9 | Three tiers, partial orders |
| ByteFables diversity | 96 | 288 | Both story and clause units, bank required |
| Repeated ByteFables sampling | 96 | 288 | Both units; optional loopback OpenAI only |
| **Total with bank and repeats** | **357** | **921** | 1,278 calls if both splits run |

The calibration suite (`potbot-evaluator-calibration-v1`) has 90 balanced
five-way semantic cases from 18 separately written premise groups, disjoint
from the original entailment premises and split by family. These are public
authored controls, not independently human-validated natural-language data.
The narrative suite (`potbot-narrative-order-v1`) has 18 authored ordering
cases; an answer is correct if it includes every event exactly once and
satisfies all explicitly stipulated precedence edges. Multiple valid linear
orders are accepted; the model need not guess a single canonical order.
Uncertainty is an abstention. These tasks measure explicit temporal reasoning,
not natural narrative recall or human lexical confusion probabilities.

The repeat suite (`potbot-bytefables-repeat-v1`) uses the same natural-wording
prompt three times per source, with distinct trial IDs and requested temperature
0.7, seeds 4200, 4201, 4202. Settings are journalled with each request. Only the
ordinary local OpenAI-compatible transport supports explicit repeat sampling in
this release; backend compliance is not independently verified, and repeated
samples are not independent source texts. Hosted/native Ollama sampling and
cross-provider reproducibility still require adapter validation. Existing
non-repeat requests are untouched. Use the blind-review tooling to assess the
outputs; finite reference matches are not true paraphrase accuracy.

### Blinded model-assisted review and evaluator screening

Use the existing `paraphrase_review prepare` command to produce `blind.json` and
`private.json`. After testing a candidate on separate calibration controls, it
can produce an advisory rating file using the same durable model runner:

```sh
uv run python -m potbot.evaluation.paraphrase_benchmark \
  --target evaluator.json --suite potbot-blind-evaluator-v1 --tier standard \
  --split screen --bank blind.json --review-index private.json \
  --output runs/reviewer --confirm-inference
```

Only public source and candidate text is sent to the model; the private index
is used locally for packet binding and explicit model/revision self-review
checks. `model-ratings.json` is compatible with `paraphrase_review score`.
Use independent reviewers (human and/or separately validated model judges).
Exact matching declared IDs, model aliases or revisions are blocked; distinct
declared identities do not establish independence or eliminate shared-model
bias. The coordinator must ensure independence and human-audit the controls.
No review outcome is labelled correct merely because it parses. Missing,
malformed and uncertain judgements remain unresolved. Reviewed results now
include pairwise agreement, source-to-accepted and between-accepted normalized
token edit distances, as surface diversity metrics separate from semantic
acceptance. No claim of syntactic tree diversity or human recall accuracy.

### Matched comparisons and evaluator shortlist

```sh
uv run python -m potbot.evaluation.semantic_comparison \
  --runs runs/model-a-calibration runs/model-b-calibration \
  --output comparison.json
```

Compare one identical suite/tier/split/fixture and output budget at a time.
Reports validate the retained manifest and case identities, preserve
all-assigned correctness bounds, latency/token/cost coverage, and use complete
matched fixture groups for descriptive group-bootstrap differences on closed
judgements. Unknown generation outputs must be independently reviewed; a
reference-match bound is not an estimated semantic accuracy. The bootstrap
summarizes sensitivity over the finite authored groups, not population-level
confidence or evidence of real-world generalization.

For a calibration-only shortlist, add both `--minimum-class-accuracy` and
`--minimum-groups` with operator-selected thresholds. Use extended calibration
runs only. Incomplete evidence cannot pass; the worst class controls the gate.
The report is per tier and revision and **never grants a production role**.
Human review, a sufficiently large independent external holdout, model
identity/pinning checks, repeated measurements, and an explicit routing-policy
review are still required before deployment.

### Resource evidence and remaining live validation

Native Ollama deployment measurements are no longer discarded during journal
regrading. Reports include observed loaded VRAM/model size, load time and
existing OS-specific runner peak RSS when supported. These are resident-model
and lifetime process observations, not exact per-request memory increments.
Optional NVIDIA polling records before/during/after whole-device usage and
maximum observed bytes; it includes other processes, is not model-attributed,
and may miss shorter peaks. Unsupported telemetry stays unreported. No GPU
performance is inferred from synthetic tests. The matrix is serial and uses
existing RAM admission checks; it is not yet wired into the automatic live
qualification queue, model residency manager, or specialist router. For this
last stage, run the real integration tests, verify backend settings and
receipts, independently review held-out labels and evaluator outputs, and
approve per-speciality routing thresholds. No automatic promotion, private
mnemonic ingestion, or change to the ByteFables human-study protocol follows.
