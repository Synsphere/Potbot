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
