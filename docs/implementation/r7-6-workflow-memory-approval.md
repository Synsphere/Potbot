# Approve verified workflow memory

An operator can retain an independently verified atomic workflow against a
sealed Syn snapshot subject. The workflow and subject must belong to the same
repository. The memory item is private to its owning principal. Potbot retains
a canonical private Ember containing the review and its evidence references.

```mermaid
flowchart LR
    G[Settled atomic jobs] --> V[Independent acceptance checks]
    V --> P[Immutable memory proposal]
    P --> A[Operator reviews and approves exact digest]
    A --> R[Recheck retained workflow evidence]
    R --> H[Advance accepted head and queue notice]
    P --> X[Operator rejection]
    R --> C[Predecessor conflict or unavailable evidence]
```

Use the existing workspace, principal and native operator setup capability on
the host. Keep these headless JSON receipts in the owner's private storage.
The diagram depicts the controller and PostgreSQL path, which has no graphical
surface. The disposable integration test exercises approval, rejection,
a missing result artifact and competing approvals.

## Retain a proposal

Use the exact review digest from the first command and select an already
sealed subject in the same repository.

```sh
potbot atomic-graphs --workspace "$workspace" --principal "$principal" \
  review-reuse "$graph"
potbot atomic-graphs --workspace "$workspace" --principal "$principal" \
  memory-propose "$graph" --review-sha256 "$review_sha256" \
  --snapshot-id "$snapshot" --subject-ref syn://cog/example --item-key inspect-artifacts
```

The proposal records both the review digest and the reviewed predecessor.
For a revision of an existing item, add `--expected-head "$head_revision"`
using the current accepted revision from `memory-head "$item"`. Each proposal
can be read with `memory-inspect "$revision"`, including after restarting the
client.

## Record the operator decision

```sh
potbot atomic-graphs --workspace "$workspace" --principal "$principal" \
  memory-approve "$revision" --proposal-sha256 "$proposal_sha256" --confirm
```

Use `memory-reject` with the same arguments to record a rejection. Approval
rechecks the original signed acceptance binding, output bytes and settled
accounting for every job. A stale predecessor records a conflict. Missing or
changed verification leaves the proposal pending. The accepted head and its
private outbox notice commit together. Exact decision retries return the
original receipt.

## Record and inspect a dated correction

On a new proposal, set `--valid-from` and `--valid-until` for the interval
where its reviewed workflow applies. The start is inclusive and the end is
exclusive. Use a timestamp with an explicit offset, or pass `open` for a
deliberately unbounded side. A missing bound means unknown. The proposal
digest covers the original timestamp spelling, including offset and precision.

Propose a correction with the current `--expected-head`, its new interval
and the reviewed workflow. Approve its exact digest in the usual way.
The controller records when the decision was made from PostgreSQL's clock
and includes `recorded_at` in the decision receipt. Accepted generations
order decisions for the same item, including decisions with the same
recorded time.

```mermaid
flowchart LR
    A[Original approval recorded Monday] --> B[Correction recorded Friday]
    A --> C[As known on Wednesday: original]
    B --> D[As known on Saturday: correction within its interval]
    B --> E[Outside the correction interval: original if applicable]
```

```sh
potbot atomic-graphs --workspace "$workspace" --principal "$principal" \
  memory-as-of "$item" --valid-at 2026-11-18T09:00:00Z \
  --known-at 2026-11-21T12:00:00Z
```

The read considers accepted generations recorded at or before `--known-at`.
It returns the newest approved revision covering `--valid-at`. If a newer
revision could cover the instant but has an unknown bound, the read reports
`validity_unknown`. Earlier undated approvals retain their original digests
and count as unknown for this read. A completed search with no applicable
revision returns `no_applicable_revision`. A scan that needs more than 100
generations returns `history_limit`. Historical inspection grants no dispatch
authority.

This increment provides workflow proposals and accepted heads for sealed
snapshot subjects. The broader object-memory plan covers graph backfill,
relationships, retrieval, projection and deletion.
