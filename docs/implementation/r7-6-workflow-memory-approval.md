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

## Check an approved workflow on a specific target

Bind an explicit guard to the accepted revision. Use a stable repository target
such as `installed` or `staging`. A target observation carries three SHA-256
pins for the repository state, environment and contract, plus measured facts.
Keep observations scoped to the owning principal. Supply measured values and
omit credentials and other secret material from facts and guard definitions.

```json
{
  "mode": "dependency_guarded",
  "pins": null,
  "predicates": [{"key": "version/potbot", "op": "eq", "value": "0.10.1"}]
}
```

Use `exact_state` to require all three target pins as well as the listed
predicates. `dependency_guarded`, `project_convention`, and `general_procedure`
check their explicit preconditions within the workflow's repository.
`project_convention` requires a `contract/` feature. Supported dependency keys
start with `version/`, `file/`, `interface/`, `environment/`, or `contract/`.
File keys use relative paths and SHA-256 values. The current evaluator checks
exact equality. Missing facts and unsupported operators yield
`unknown_requires_check`.

```sh
potbot atomic-graphs --workspace "$workspace" --principal "$principal" \
  memory-bind-guard "$item" --head "$revision" --definition guard.json --confirm
potbot atomic-graphs --workspace "$workspace" --principal "$principal" \
  memory-observe-target "$repository" installed --manifest target.json --confirm
potbot atomic-graphs --workspace "$workspace" --principal "$principal" \
  memory-applicability "$item" installed --assess
```

A target manifest has `pins` containing `state`, `environment`, and `contract`
digests, and a `facts` map from dependency keys to exact string values or
`null` for unknown. For later observations, add `--expected-observation` with
the prior `observation_sha256`. Read the signed target head with
`memory-target "$repository" installed`. Without `--assess`, the applicability read returns an exact
existing assessment or reports that a check is required. An assessment
records its evaluator version, input pins, evaluated facts and reasons.

```mermaid
flowchart LR
    A[Record changed target dependency] --> B[Find assessed guards using that dependency]
    B --> C[Queue private revalidation and reopen the matching need]
    B --> D[Other dependency assessments stay eligible for cache reuse]
    C --> E[Assess the affected workflow against the new observation]
```

A changed dependency makes only affected target assessments stale and adds a
durable revalidation request for each affected current revision previously
assessed on that target. Changing a target pin also changes the exact
assessment identity. If a resolved information need relies on a guard, link
it during binding with `--need` and `--need-target`. Reopening is conditional
on the same target and the exact recorded resolution still being current.
An operator can run `--assess` to check the new inputs. These commands provide
applicability and revalidation receipts for the approved-workflow slice.
Recorded approvals and historical queries retain their original meaning.

## Process queued revalidation

Run the scoped outbox worker with the same workspace, principal and native
operator credential used for applicability. `revalidate-once` processes at
most one request. `revalidate` runs the foreground worker until it is stopped.

```sh
potbot worker --workspace-id "$workspace" --principal-id "$principal" \
  revalidate-once --worker-id workflow-revalidation
potbot worker --workspace-id "$workspace" --principal-id "$principal" \
  revalidate --worker-id workflow-revalidation
```

The worker verifies the queued request against its signed target observation.
It checks the latest target for the same accepted revision, or records that
the revision was superseded. Missing inputs still produce
`unknown_requires_check`. Identical current inputs reuse the exact assessment.

```mermaid
flowchart LR
    A[Lease private revalidation request] --> B[Verify signed request and current revision]
    B --> C[Assess latest target or record superseded revision]
    C --> D[Commit assessment and private completion under the lease]
    A --> E[Expired lease becomes eligible for another worker]
```

An assessment and its private completion event commit under the same lease.
A stopped worker leaves its request eligible for reclamation after expiry.
Revalidation reads recorded observations and updates applicability. A separate
operator decision governs workflow reuse, and reopened needs retain their
existing resolution process.

### Run revalidation under the installed user service

Enable the worker for the workspace and principal already configured on the
service. Apply the application migrations through revision 63 before verifying
the worker. The setting takes effect on the next service start.

```sh
potbot service revalidation enable
potbot service status
```

The supervisor owns the revalidation child and restarts it if it exits. The
worker waits when its database schema or native authority is unavailable and
resumes after recovery. Its wait and recovery events appear in the local
supervisor log. `potbot service revalidation disable` clears the setting for
the next start. Queued work remains available to a later authorized worker.

This increment provides workflow proposals and accepted heads for sealed
snapshot subjects. The broader object-memory plan covers graph backfill,
relationships, retrieval, projection and deletion.
