# R7.5-A retained model-route drift monitoring

A route owner can compare two adjacent windows of their own Potbot allocations.
The report reads PostgreSQL evidence already retained by the checked route,
outcome, independent review and budget owners. A fixed evidence cutoff makes a
report repeatable even when a late outcome or review is recorded afterward.

```mermaid
flowchart LR
    A[Owned route allocations] --> W[Two time windows]
    B[Terminal and accounting receipts] --> W
    C[Independent outcome reviews] --> W
    W --> S[Compare matching route epochs and input-size groups]
    S --> R[Advisory findings and evidence references]
```

The diagram describes the data flow. The headless CLI emits JSON and has no
graphical interface or playback. The PostgreSQL fixture exercises the same
command with a bounded provider response and a pending allocation.

## Read a report

```sh
potbot route-drift --workspace "$workspace_id" --principal "$principal_id" \
  "$policy_id" --start 2026-11-01T00:00:00Z --split 2026-11-08T00:00:00Z \
  --end 2026-11-15T00:00:00Z --as-of 2026-11-16T00:00:00Z
```

The windows are half-open and must be equal in duration. Each window covers
between one hour and 30 days. A report includes at most 1,000 allocations.
Use a shorter interval for a busier route. Use `--as-of` to reproduce a
previous selection of retained evidence. The default evidence cutoff is now.

## Interpret findings

The route manifest pins the atomic task kind, role, runtime and prompt
contract. Within that policy, compare only the same route epoch and allocation
request-size band. This catches coarse changes in workload mix. Exact task
semantics and actual host deployment still need their own evidence.

For each group, Potbot compares failures, indeterminate outcomes, reported
refusals, literal schema failures, dispatch-to-terminal p95 latency, settled
p95 monetary cost, and independently reviewed regressions. Each metric lists its
sample count. A missing receipt is reported as unobserved and adds no numeric
measurement. Cost uses measured or provider-reported settlement. Correctness
uses conclusive verdicts with a matching evaluator revision. Both periods must
meet the requested sample floor and 80% coverage. A rise of 10 percentage points
in a rate or 20% in tail latency or cost is an investigation signal.

The report keeps decision IDs and original evidence references. Private prompt
and response text stay in their existing owners. Use the report to select
follow-up through [budgeted benchmark repeats](r7-5-b-budgeted-benchmark-repeats.md)
and the existing benchmark runner. Installed deployment measurements and
promotion retain separate gates. Generating the report has no dispatch or routing authority.
