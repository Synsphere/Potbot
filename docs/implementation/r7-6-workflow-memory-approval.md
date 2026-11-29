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

This increment provides workflow proposals and accepted heads for sealed
snapshot subjects. The broader object-memory plan covers graph backfill,
relationships, retrieval, projection and deletion.
