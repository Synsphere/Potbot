# Local model qualification results

Evidence snapshot: 21 December 2026, 13:14 UTC. **Development evidence only.**
The public workflow benchmark, its independent holdout, and the native
routing qualification use different task sets and answer different questions.
No specialist, provider, or route was promoted based on these results.

## Frozen public workflow benchmark

The frozen synthetic suite contains 157 cases, scored against task-specific
answer contracts. Tool selection means choosing the expected operation, not
running it. Research and coding-related cases are simulations, not live web
or repository execution. Deployment and generation limits vary; compare
measured configurations, not underlying model weights in isolation.

The primary table compares the exact same 156 case IDs for all three rows.
GPT-OSS returned no classifiable answer for one interrupted judging case;
it is excluded from every row here, not counted as wrong or replayed.

| Local deployment | Single-step /42 | Workflow /19 | Steering /48 | Research /16 | Tool selection /12 | Answer judgment /19 | Total /156 |
|---|---:|---:|---:|---:|---:|---:|---:|
| GPT-OSS 20B, one CUDA layer | 42 | 15 | 41 | 13 | 11 | 11 | 133 |
| Gemma 4 E4B, CPU | 33 | 13 | 33 | 12 | 12 | 14 | 117 |
| Qwen3.5 4B, CPU | 33 | 12 | 32 | 13 | 12 | 9 | 111 |

The three CPU receipts below completed all 157 cases and used the same
recorded generation options: native JSON, 2,048 context tokens, 256 output
tokens, two CPU threads, seed 839, temperature zero, no GPU layers and
thinking disabled. All responses were valid, with no truncation or leaked
thinking. The installed Gemma profile is labelled “text-offload”, but this
run explicitly requested CPU and every response reported zero VRAM.

| CPU deployment | Single-step /42 | Workflow /19 | Steering /48 | Research /16 | Tool selection /12 | Answer judgment /20 | Total /157 | Warm median (155 observations) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Gemma 4 E4B | 33 | 13 | 33 | 12 | 12 | 15 | 118 | 2.516 s |
| Qwen3.5 4B | 33 | 12 | 32 | 13 | 12 | 9 | 111 | 3.390 s |
| Qwen3.5 2B (run 28) | 17 | 8 | 33 | 12 | 12 | 8 | 90 | 2.281 s |

Against Qwen3.5 4B, E4B had 18 exclusive successes vs 11 for 4B;
Qwen3.5 2B had seven vs 28 for 4B. The 2B run matched the 4B's
12/12 tool-selection result at lower observed warm latency, but gave up
substantial single-step and workflow accuracy. That makes it a candidate
for another narrowly bounded tool-selection test, not a general replacement.
GPT-OSS used one CUDA layer, a 384-token output budget, and the same
recorded context length, seed, thread count and temperature. Its 133/156
result led on single-step, workflow and steering in the exact common set;
E4B led on answer judgment. Neither result is a difficulty-gate pass.

### Partial local and secondary remote results

| Partial deployment | Scored | Exact-ID comparisons on its scored subset | Limit |
|---|---:|---|---|
| Qwen3.5 35B-A3B, mixed CPU/GPU | 43/55 | GPT-OSS 47/55; E4B 44/55; Qwen3.5 4B 40/55 | Host-memory guard stopped the run; two interrupted cases were not replayed. |
| Gemma 4 26B-A4B IT QAT Q4_0, mixed CPU/GPU | 4/6 | Qwen3.5 4B 5/6; GPT-OSS and E4B 4/6 each | Runtime guard stopped the run; six CUDA layers and CPU experts were configured. |

Qwen 35B results by category: single-step 9/10, workflow 7/9, steering 7/9,
research 8/9, tool selection 9/9, judging 3/9. Gemma 26B returned one scored
case per category, succeeding at single-step, steering, tool selection and
judging. These are subset observations, not full-suite rankings. Neither
partial deployment had invalid or truncated answers among the scored rows.

Secondary AI Horde observations, on the 156 IDs shared with GPT-OSS:
Apertus 8B scored 101/156 and Llama 3.2 3B scored 84/156. Llama scored
12/19 in judging versus GPT-OSS's 11/19 and E4B's 14/19. Qwen3-Coder-Next
scored 6/8 among completed replies, with two transport failures excluded
from the scored denominator. Availability, runtime, and data-disclosure
rules differ from local deployments; these are not local routing candidates.

## Independent steering and answer-judgment holdout

This is a separate 16-case synthetic holdout (eight steering, eight
answer-judgment); it is not pooled with the frozen benchmark above.

| CPU deployment | Steering /8 | Judgment /8 | Total /16 |
|---|---:|---:|---:|
| Qwen3.5 4B | 6 | 5 | 11 |
| Granite4 Tiny-H | 4 | 2 | 6 |
| Granite4 Micro | 2 | 1 | 3 |

GPT-OSS, E4B and Qwen3.5 2B have no verified score in this holdout snapshot.
In particular, the E4B judgment result in the frozen suite is not an
independently replicated holdout win.

## Separate native difficulty gate

The native routing report uses exact task grading and a 95% Wilson
lower-bound gate, not the aggregate percentages above. Its fixed horizons
are 563 Simple, 110 Standard and 53 Complex cases **per branch**. The
narrow qualification task families (four recurring forms per branch) limit
what the statistics establish.

| Branch | Simple: 99% floor | Standard: 95% floor | Complex: 90% floor |
|---|---|---|---|
| Reasoning | Gemma 4 E4B offload: 563/563; lower bound 99.32%, offline pass | No offline pass recorded | No offline pass recorded |
| Coding | Gemma 4 E4B offload: 562/563; lower bound 99.00%, offline pass | No offline pass recorded | No offline pass recorded |

The native run was not complete. The provider policy was unchanged at
readback, and no results were imported into the live routing ledger. An
offline pass for Simple is not a promotion, permission grant, or Standard
or Complex fallback qualification.

## Completed specialist tests

Specialist receipts refreshed on 21 December 2026 at 14:40 UTC. These
results are offline development evidence; no route, capability grant, or
production ledger changed.

### Rubric judging with answer order reversed (run 31)

Twenty synthetic rubric cases were each presented twice, with the answer
order reversed the second time. Both deployments completed the same 40
requests, without truncation. They used two CPU threads, a 2,048-token
context and a 384-token output budget, with zero GPU layers. Gemma used
the installed local runner; Prometheus 2 7B Q4_K_M used native llama.cpp.
This is a new rubric workload, not the independent 16-case holdout above.

| CPU deployment | Order A/B /20 | Order B/A /20 | Correct /40 | Contract-valid /40 | Both orders correct /20 pairs |
|---|---:|---:|---:|---:|---:|
| Gemma 4 E4B | 20 | 20 | 40 | 40 | 20 |
| Prometheus 2 7B Q4_K_M | 11 | 14 | 25 | 25 | 9 |

All 25 accepted Prometheus verdicts were correct. The other 15 completed
responses did not produce an accepted verdict; they were not incorrect
accepted verdicts or transport failures. Seven source pairs passed in
only one ordering and four passed in neither. Gemma reached the ceiling,
so the next judging test needs harder independent cases with close
alternatives, stronger distractors, and reversed order. Report
contract acceptance, verdict correctness, and both-order success
separately so a strict parser failure is not mistaken for a judgment
error. This one protocol does not establish either model's general judging
ability.

### Published MIF adapter versus its unadapted control (run 32)

The same installed Qwen3.5 4B GGUF file was hash-verified for both arms.
The published MIF PEFT artifact was converted offline with pinned
llama.cpp build b12977 (commit `1579b0254`); conversion and native startup
both reported 256 adapter tensors. The adapted arm recorded the adapter
active at scale 1.0; the control recorded it inactive. Both arms used the
same Windows x86-64 runtime and CPU-only placement (0 of 33 layers
offloaded), with two CPU threads, a 2,048-token context, a 256-token output
budget, seed 839, temperature zero, and reasoning disabled. The publisher's
exact training-base revision was not established. This measures the
adapter on the tested GGUF base, not a recreation of the publisher's
training setup.

| Frozen category | Matched cases | Unadapted correct | MIF-adapted correct |
|---|---:|---:|---:|
| Single-step | 42 | 37 | 35 |
| Workflow | 19 | 12 | 12 |
| Steering | 48 | 32 | 33 |
| Research | 16 | 13 | 12 |
| Tool selection | 12 | 12 | 12 |
| Answer judgment | 20 | 9 | 8 |
| **Total** | **157** | **115** | **112** |

The native CPU arms returned 157 contract-valid replies each, with no
truncation or ambiguous dispatches. The unadapted control alone got
seven cases right; the adapted arm alone got four right. Steering gained
one net success, but single-step, research and judging regressed. This
test does not support replacing the unadapted control or importing
qualification evidence into live routing. Its native control is not the
different Qwen3.5 4B deployment in the earlier baseline table.

## Bolt E4B output protocol

Neither standalone CPU screen produced a usable model comparison. The first
profile returned two valid final answers from twelve prompts. A distinct
profile explicitly disabled template thinking and tried eight previously
untouched prompts; only two produced valid final answers and six returned
thinking output under the no-thinking contract. No request was replayed.
These are protocol findings, not accuracy estimates or production gates.
The corrected profile stopped at its screen. Do not pool the two profiles
with one another or with a capability leaderboard.

## Refreshing after a specialist run

Keep each base/adapter pair and execution profile separate. Record the
checkpoint/adapter identities, runtime and generation options, transport
failures, ambiguous attempts, and whether the run finished. Compare against
the same base deployment on shared case IDs, then use an independent holdout
for any behavioral claim. Native promotion still needs its own branch
evidence and review.

From the repository root, export the frozen fixture with
`python scripts/benchmark_agentic_models.py prepare-public-workflow-suite --output PATH`.
Use `--corpus steering-judging-heldout-v1` to export the independent holdout.
The frozen source digest is
`1a9b20e523ff34e3bf97225294dde597ddb0ab6046e6968f04c6501eb0bdfec4`.

For compatible frozen-suite receipts, run the read-only exact-ID comparator
(no inference or network calls):

```sh
python scripts/benchmark_agentic_models.py compare-public-workflow-runs \
  --schema samba-ollama-v1 \
  --left-run LEFT_DIR --left-model LEFT_MODEL \
  --right-run RIGHT_DIR --right-model RIGHT_MODEL
```

For mixed/legacy receipt formats, verify the recorded frozen plan's digest
and join completed responses on exact case IDs before comparing. Never
manufacture scores for missing or ambiguous attempts or alter receipts to
fit an input schema. Keep private receipts and raw payloads outside the
repository.

## Repository benchmark evidence snapshot, 25 December 2026

The [snapshot metadata](../../benchmarks/evidence/2026-12-25/snapshot.json),
[run index](../../benchmarks/evidence/2026-12-25/run-index.csv) and
[compressed results](../../benchmarks/evidence/2026-12-25/results.jsonl.gz)
preserve the available Dragon qualification workspace evidence as of
2026-12-25T06:38:24.1452500Z. This includes 327 run directories,
3,874 source files and 45,174 source records
with 0 unparsed records, including nested qualification
queues, earlier development results, aborted and partial runs, screening,
model/revision identities, generation settings, timing and recorded grades.
The counts are source records, **not unique model answers**: retries,
combined summaries and duplicated evidence can coexist.

Each JSONL line records a relative source identifier, original SHA-256,
source byte count, record count, and projected records in source order.
Raw prompt, response, private configuration and other free-text strings
are not published: their hashes establish provenance against private
receipts. Numeric/Boolean results and safe identifiers are retained.
The archive reflects available local receipts, including an in-progress
run; it is not a complete claim about inaccessible remote logs. It does
not grant a route or requalify any model. The separate
[offline qualification catalogue](offline-model-qualifications.md) is
authoritative about scoped model evidence.

The snapshot is immutable; create a new dated directory for subsequent
runs. From the repository root, verify the retained snapshot or create
a new one from an explicitly authorized benchmark evidence directory:

```sh
python scripts/archive_benchmark_evidence.py --verify --destination benchmarks/evidence/2026-12-25
python scripts/archive_benchmark_evidence.py --source PATH --destination benchmarks/evidence/NEW-DATE
```

## Supplemental cloud benchmark and training evidence, 25 December 2026

The [cloud snapshot](../../benchmarks/evidence/2026-12-25-cloud/snapshot.json),
[run index](../../benchmarks/evidence/2026-12-25-cloud/run-index.csv) and
[compressed results](../../benchmarks/evidence/2026-12-25-cloud/results.jsonl.gz)
preserve 50 structured source files and 3,376 source records from 17
cloud benchmark or training groups. These include the prior NLI
experiments, four zero-shot encoder comparisons, GLiClass and the
supervised role-specialist training and independent evaluations.

The medium role classifier progressed from 122 to 222, 282, 461 and 639
synthetic training examples. Separate 65-case development results were
62, 62, 64, 65 and 65 correct; these were not qualification evidence.
On three newly authored 110-case medium qualification sets, the
respective augmented checkpoints scored 105, 108 and 109. Only v5
met the fixed-horizon confidence-bound threshold; the complete
screening and exact checkpoint are in the scoped catalogue.
Raw model outputs remain private; synthetic authored role-classifier
training and validation data are included with the numeric checkpoint
for reproducibility. Future qualification must use untouched cases.
