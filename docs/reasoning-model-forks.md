# Qualified model forks

A model-fork recipe is an exact, versioned composite for one specialization
and difficulty. It has two distinct branch model runtimes and an independently
selected adjudicator (which may reuse a branch model). Provider, model,
runtime identity, configuration identity, answer contract, output bound and
adjudication instructions are part of its recipe hash.

The new controller primitive `ReasoningForkExecutor` creates two sibling model
nodes, admits both calls as a batch, persists both dispatch receipts in the
same PostgreSQL transaction, and starts their provider calls concurrently.
A third dependent node sees the original question and both answers. It must
resolve the answer itself, not vote blindly or treat either answer as an
instruction. Both branches must have confirmed valid responses before it
can be dispatched. The graph coordinator remains single-writer; the provider
calls run concurrently, not database snapshot writers.

An adapter must be supplied by trusted controller code. It must atomically
reserve and authorize the two branch calls, enforce provider/runtime and
data-disclosure grants, and settle each provider receipt with its original usage.
There is no grant inferred from benchmark accuracy. Unknown dispatch outcomes
are retained, never retried automatically, and prevent the join. The two
dispatches form one causal predecessor for deferred steering. The adjudicator
requires its own independent admission and receipt.

## Qualification

Freeze a full native horizon for the relevant specialization and difficulty
before running, with independent objective ground truth. Evaluate each exact
branch alone, the adjudicator alone, and the full composite on the same cases.
Record real branch overlap and identity/receipt confirmation per case.
`qualify_fork` rejects duplicate/foreign cases, unconfirmed dispatches,
partial horizons and combinations that do not strictly improve on all three
individual baselines. It additionally requires the existing Wilson 95% lower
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

Task-bound requests reserve both parallel branch budget tickets in one
transaction before either can dispatch. The adjudicator is separately
admitted and all three provider usage observations are retained. Interactive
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
left and right models must be distinct; a reused judge is allowed. Hosted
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

This compares all three individuals and the combined result on identical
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
