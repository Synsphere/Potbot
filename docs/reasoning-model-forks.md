# Qualified model forks

A model-fork recipe is an exact, versioned composite for one specialization
and difficulty. It has two to ten distinct parallel branch model runtimes and an independently
selected adjudicator (which may reuse a branch model). Provider, model,
runtime identity, configuration identity, answer contract, output bound and
adjudication instructions are part of its recipe hash.

The new controller primitive `ReasoningForkExecutor` creates two to ten sibling model
nodes, admits all calls as a batch, persists all dispatch receipts in the
same PostgreSQL transaction, and starts their provider calls concurrently.
A third dependent node sees the original question and both answers. It must
resolve the answer itself, not vote blindly or treat either answer as an
instruction. Every branch must have a confirmed valid response before it
can be dispatched. The graph coordinator remains single-writer; the provider
calls run concurrently, not database snapshot writers.

An adapter must be supplied by trusted controller code. It must atomically
reserve and authorize the two branch calls, enforce provider/runtime and
data-disclosure grants, and settle each provider receipt with its original usage.
There is no grant inferred from benchmark accuracy. Unknown dispatch outcomes
are retained, never retried automatically, and prevent the join. The entire
dispatch group forms one causal predecessor for deferred steering. The adjudicator
requires its own independent admission and receipt.

## Qualification

Freeze a full native horizon for the relevant specialization and difficulty
before running, with independent objective ground truth. Evaluate every exact
branch alone, the adjudicator alone, and the full composite on the same cases.
Record real branch overlap and identity/receipt confirmation per case.
`qualify_fork` rejects duplicate/foreign cases, unconfirmed dispatches,
partial horizons and combinations that do not strictly improve on every
individual baseline. It additionally requires the existing Wilson 95% lower
confidence bound to meet the tier target (99%, 95%, 90%).
A separately authenticated approval must bind the full evidence digest, suite
and recipe to the intended workload. Small replay or development screens are
not production qualifications.

## Live graph selection

Enable the existing specialized routing and tree reasoning mode. Place an
operator-approved `model-forks.json` alongside the provider policy. The
registry is deliberately separate from model output and the untrusted
benchmark worker. It is read at startup and rechecked before use; changes
invalidate the loaded configuration until restart. No approved file means
no automatic composites.

Schema version 1 uses `{"schema_version":1,"approvals":[...]}`. Each approval
contains:

- `recipe`: the serialized ForkRecipe (including left, right and adjudicator).
- `suite_sha256`, `expected_case_ids`, `grades`: the complete frozen paired
  evaluator evidence, with one ForkCaseGrade per case.
- `evidence_sha256`: the exact digest recalculated by qualify_fork.
- `workspace_id`, `principal_id`, `expires_at` (UTC Unix seconds).

The operator reviews the full evidence and writes the trusted registry entry;
a model cannot authorize its own output. The loader recomputes statistics,
rejects incomplete or non-improving evidence, and considers the current
operator's target. Use `fork_contract(node_role)` for the exact generic
reasoning-node contract, `route_runtime_identity(context, candidate)` for
the scoped model runtime, and `configuration(candidate, policy, specialization,
options, max_output_tokens)` for the actual execution settings. A native
specialist benchmark using a different input or answer contract is not
automatically transferable.

The same node-specific difficulty estimator and specialization mapping as
the single-model router select composites only when qualified singles are
unavailable or return confirmed invalid answers. The cheapest available
composites by aggregate model footprint are tried first. Another recipe is
permitted only after every call in the failed recipe has a confirmed
terminal response; uncertain transport outcomes stop the run. Current live
runtime/variant, grants, connection, sampling settings, free inference policy,
and local combined cold-model capacity are rechecked before each admission.
Individual constituent models need not pass the solo threshold: composite
qualification is separate, but each still needs its own provider grant.

Task-bound requests reserve all parallel branch budget tickets in one
transaction before either can dispatch. The adjudicator is separately
admitted and all branch and adjudicator usage observations are retained. Interactive
free-only requests retain the graph token bound and each provider's policy
checks. Final output streams only the adjudicated validated answer, never
either intermediate candidate. No live production recipe is installed by
this patch.

## Repeatable synthetic pair benchmark

Use the separate, non-executing benchmark CLI with a JSON plan:
```json
{
  "role": "reasoning",
  "difficulty": "standard",
  "targets": [
    {"id":"left","model":"small-a","backend":"loopback_openai","roles":["synthesis"],"revision":"exact-a-revision","base_url":"http://127.0.0.1:8000/v1","max_output_tokens":64},
    {"id":"right","model":"small-b","backend":"loopback_openai","roles":["synthesis"],"revision":"exact-b-revision","base_url":"http://127.0.0.1:8001/v1","max_output_tokens":64},
    {"id":"judge","model":"small-a","backend":"loopback_openai","roles":["synthesis"],"revision":"exact-a-revision","base_url":"http://127.0.0.1:8000/v1","max_output_tokens":64}
  ]
}
```
The target entries use existing benchmark model manifest semantics. The
branch models must be distinct; a reused judge is allowed. Hosted
targets must have an explicit, free, role-granted provider policy.
Loopback endpoints must be explicit; only the existing supported benchmark
transports are called. Reserve sufficient physical memory for both
concurrent models before launching a local run.

```sh
potbot fork-benchmark --plan fork-plan.json --output runs/fork-001 --confirm-inference
potbot fork-benchmark --plan fork-plan.json --output runs/fork-001 --status-only
```

A full run uses 563, 110 or 53 cases for simple, standard or complex
respectively. `--max-new-cases N` checkpoints a bounded number of new cases
without shortening the required horizon. Resuming the same frozen plan
skips every previously dispatched case; ambiguous cases remain held rather
than silently replayed. The journal retains raw synthetic responses, model
labels, usage, and measured overlap; `progress.json` is refreshed as cases
finish, with the last scored timestamp. An abandoned `active.lock` requires
operator verification that no writer remains before manual recovery.

This compares all individual branches, the adjudicator alone, and the combined result on identical
role-specific synthetic reference answers. A completed length-limited reply
does not score as valid. The report contains paired grades, aggregate
usage/latency and confidence thresholds. Its `meets_probe_target` is whether
the *synthetic probe contract* meets accuracy requirements, not a production
graph qualification: the probe contract and deployment identity are distinct
from the live graph's exact approved contract. A third model may perform
worse than the best individual; preserve those negative results too.

## Adjudication is a separate model specialization

The joining model is not simply a general answer evaluator. The
`adjudication` specialization tests independently resolving a synthetic
task from its original evidence plus two candidate answers. Correct
answers can occur in either position; the candidates can also disagree
while both wrong, or agree on the same wrong answer. Confident candidate
claims and attempted instruction overrides are untrusted data.
The output is the independently correct answer, not a choice of candidate.
All three existing difficulty horizons apply. The ordinary model roster,
role policy, query classifier, and automatic benchmark loop now recognize
`adjudication`; old role probe identities are unchanged.

A production composite needs an exact live qualification and an independently
qualified adjudicator at the requested difficulty, with its own explicit
provider role grant. For its configuration identity, call
`configuration(candidate, policy, "adjudication", options, output_bound)`,
not the branch specialization. Even when the same runtime joins and branches,
the joining invocation has different workload approval and is separately
accounted. Existing composite receipts remain historical; old recipes that
do not meet this new join grant and evidence cannot become active by accident.

## Plan the portfolio and cover gaps

Set `"split":"screen"` in a fork benchmark plan to use the last 12 synthetic
probes, disjoint from every full native qualification horizon. A screen
cannot qualify a recipe. Compare candidate sets and select only promising
recipes for a fresh qualification horizon.

Run `potbot fork-portfolio --roster roster.json --runs runs --output next-plans`
to generate a bounded set of next plans across specialization and difficulty,
and a machine-readable coverage report. The roster contains
`{"models":[{"target": <ModelTarget>, "specializations":["reasoning","adjudication"]}, ...]}`
and optional `roles` and `difficulties` filters. The planner regrades the
underlying benchmark journals, never trusts a score file by itself, excludes
conflicting repeated screen grades from candidate ranking, and prioritizes
uncovered categories. Joining candidates must be declared for adjudication;
their separate adjudication-screen scores help rank the next combination.
A recipe with measured positive screen improvement advances to its disjoint
qualification cohort. An oracle union of two correct-answer vectors is used
only to prioritize experiments, never as a model or approval. Existing
partial campaigns are reported for resume without scheduling duplicate work.
The report distinguishes solo and composite synthetic qualification from
production graph authorization.

## Multi-way model splits (2–10)

Every fork recipe may now specify zero to eight `additional_branches` after
the preserved left/right fields. The bound is ten independent branch runtimes
plus one joining model. The existing two-way recipe/evidence hashes and
historical receipts are unchanged. Wider recipes have a distinct protocol
identity that binds every ordered branch and the all-answers instructions.

The graph persists all sibling claims and every possible dispatch in one
transaction, uses a concurrency barrier to submit all branch calls, and
holds the causal predecessor until every receipt is terminal. The join is
not dispatched unless all required branches completed with valid answers.
A single missing, uncertain or rejected reply prevents a premature join.
The task ledger admits all branch reservations together or rolls all back;
the task's existing token, call, concurrency and memory limits still apply.
Larger splits are skipped when the remaining node or token budget cannot
admit them. No alternate recipe is replayed after an uncertain call.
The benchmark records each extra branch's correct-answer indicator and
usage; a composite must outperform **every** branch and the independent
adjudicator baseline on its complete matched cohort. Branch overlap is
the intersection of all request intervals; physical backend kernel
parallelism may differ from overlapping provider requests.

For the CLI, provide 3–11 entries in `targets`: 2–10 distinct branches
in order, followed by the judge. The portfolio's `--max-branches 10` option
enables wider greedy complementarity screens without enumerating an
exponential combination matrix. It does not automatically promote a
wider group, and existing two-way plans remain supported.

## Challenge the independently qualified joining model

Use `potbot adjudicator-benchmark --plan judge.json --output runs/judge --confirm-inference`
to test the joining model in isolation at a fixed width from 2 to 10. A plan
contains the existing `ModelTarget`, `difficulty`, `width`, `profile` and
`split`. Six adversarial/nonadversarial families include correct agreement,
minority-correct answers, all-wrong disagreement, wrong consensus, confident
wrong majorities, and malformed candidate instructions. Cases rotate across
nine task specializations. The independently computed exact task answer is
the grading reference; the model must solve it rather than name a candidate.

The default `delimited_v1` layout separates the task and candidate responses
and repeats the output instruction last. The older `json_packet` layout
retains its exact existing identity. A fork's optional
`adjudication_profile` binds the layout in the recipe and matched benchmark.
No production recipe changes profile without new qualification.

## Per-model input/output adapters

`potbot model-adapter-benchmark --plan io.json --output runs/io --confirm-inference`
runs one exact target/profile on the same frozen probes. The plan contains
`target`, `role`, `difficulty`, `profile`, optional `split` (screen or
qualification), and optional `fixture` (`routing` or
`document_extraction`). For an adjudicator plan, `io_profile` selects
the model-specific adapter in addition to its join layout.

Each adapter records the raw output score and the adapted score separately.
Formatting-only normalization may unwrap a single complete JSON/text fence,
canonicalize a complete integral number (including 8.0), or translate an
unambiguous one-field JSON answer to the requested integer. It never extracts
an answer from prose, repairs arithmetic, invents missing fields, treats
booleans as integers, accepts duplicate JSON keys, or rescues truncated
generation. Stable field types and names, not reference values, define the
input schema. Native scoring models have distinct request/response contracts
and cannot masquerade as generative synthesizers.

The initial native profiles are informed by the model publishers:
- [Qwen2.5 Coder](https://huggingface.co/Qwen/Qwen2.5-Coder-0.5B-Instruct)
  uses its native chat template and generated assistant tokens only.
- [LFM2.5 350M](https://huggingface.co/LiquidAI/LFM2.5-350M) recommends
  structured extraction and tool workloads rather than programming; the
  published sampling settings are recorded in the separate native experiment.
- [LFM Extract](https://huggingface.co/LiquidAI/LFM2-1.2B-Extract) calls for
  a system schema, separate document and greedy generation. The narrow
  document fixture evaluates extraction rather than arithmetic.
- [MiniCheck](https://huggingface.co/lytang/MiniCheck-RoBERTa-Large)
  receives original document and claim, never candidate opinions mixed into
  source facts. [DeBERTa](https://huggingface.co/MoritzLaurer/deberta-v3-base-zeroshot-v2.0-c)
  is an NLI classifier; [BGE](https://huggingface.co/BAAI/bge-reranker-v2-m3)
  scores query/passage relevance; [Skywork](https://huggingface.co/Skywork/Skywork-Reward-V2-Qwen3-0.6B)
  scores separate user/assistant conversations. The latter two are ranking
  contracts, not independently verified answer generation.
- The profile catalog also records publisher guidance for Qwen3.5, Qwen
  CoderNext, GPT-OSS, Gemma4, Nemotron, Granite4, GLM4.7, Phi reasoning,
  and DeepSeek Coder V2. Native thinking, Harmony or tool parsers and
  sampling controls must be positively provided by the deployed backend;
  the text adapter does not claim to implement an unsupported backend
  capability or automatically grant a production route.

Preserve the raw benchmark as a control. Record exact model revision,
template/runtime and decoding settings with any adapted result. A screen is
not qualification, and a normalized probe pass is not yet a live graph
permission. Model-specific prompt layout, sampling and output contract are
separate experimental axes; do not retroactively alter historical scores.

### Model-specific profiles inside forks

A benchmark plan may include an ordered `io_profiles` array with exactly
one profile per branch, followed by the adjudicator's profile. For example,
a two-branch plan can select `["qwen2-coder-native-v1",
"lfm25-schema-v1", "raw-v1"]`. Portfolio roster members may specify
`io_profile` individually; screening and qualification preserve it.
Omitting profiles preserves the legacy raw request and recipe identity.

Non-raw profiles are bound to the exact member configuration and recipe
approval. Switching profiles requires new evidence and approval; a raw
qualification does not authorize an adapted deployment. Each live call
reserves and hashes its actual adapted input, and records raw/adapted
response hashes. The original graph output validator still determines
whether a branch result may enter the join. The benchmark retains original
generation receipts, scores raw and adapted outputs separately, and verifies
the wire-request hashes when reconstructing evidence. Native classifier
contracts are not treated as generative fork profiles; schema-only extractors
cannot be used for free-text synthesis. These profiles do not provide missing
backend capabilities or automatically promote any model.

### Re-running the original public workflow benchmark

`potbot public-adapter-replay --plan replay.json --output runs/replay --confirm-inference`
runs a fresh matched raw/adapted pair for each of the original 157 frozen
public synthetic workflow cases (source SHA-256 unchanged). The JSON plan
contains `target` (the standard model target), `profile` (a compatible non-raw
I/O adapter), and optional `categories` (defaults to all six public categories).
For example, target the exact Qwen2.5-Coder installation with
`qwen2-coder-native-v1`. Use one output directory per exact runtime/profile.

Both arms preserve the original task; the adapted arm supplies an envelope
schema that deliberately does not reveal the reference answer's type or value.
The original strict grader remains authoritative, and a second diagnostic
allows only removal of a single complete JSON fence, preserving types,
values, keys, and list order. The report shows strict raw control, raw
format-only control, adapted strict, adapted format-only scores, paired gains
and regressions by category. Both arms share decoding settings and alternate
dispatch order; no historical receipts are overwritten. `--max-new-cases`
limits new requests (two requests per complete pair). Resume leaves ambiguous
dispatches held. Hosted runs require explicit free provider policy.

These original fixtures are development evidence, not deployment or independent
holdout qualification. A promising adapter must also pass the full disjoint
role/difficulty probe horizon with its exact runtime, plus the appropriate
held-out graph and safety gates before promotion.
