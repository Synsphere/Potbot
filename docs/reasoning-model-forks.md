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

This migration and controller primitive do not automatically enroll recipes
in the live model router or alter the existing single-model fallback policy.
A subsequent integration must bind the approved recipe registry and the
existing provider/worker admission and budget journal to this interface
before enabling automatic graph-node selection in production.
