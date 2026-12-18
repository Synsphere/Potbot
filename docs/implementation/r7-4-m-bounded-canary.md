# Bounded model canary and rollback

An operator can open a time-limited canary for a candidate with its own frozen prompt recipe and independent acceptance. The rollout pairs two existing checked route policies. Both must belong to the same workspace and operator, share the same role, task kind and evaluation plan, and name the same independent reviewer. The paired policy must match the original manifest’s exact candidate target. The reviewer must inspect the evaluation and running deployment evidence before accepting either route.

```mermaid
flowchart LR
  A[Two independently reviewed compiled routes] --> B[Bounded canary window]
  B --> C{Stable selection and remaining cap}
  C -->|Candidate slot| D[Candidate checked job]
  C -->|Baseline| E[Baseline checked job]
  D --> F[Existing worker and budget]
  E --> F
  G[Rollback or review loss] -->|Fences pending candidate dispatch| D
  G -->|Fresh allocations| E
```

## Start and stop a window

Use `ModelRouteCanaries.start` with a fresh canary UUID, the two policy UUIDs, the sampling percentage in basis points, the absolute candidate allocation cap and a deadline. Sampling covers up to 10% of the hash space. The trial cap is at most 100 candidate allocations and the deadline is at most one hour after creation. Concurrent allocations acquire the same route lock before counting slots. Each admitted candidate consumes its slot permanently, including attempts that fail before dispatch or finish with an uncertain result.

Call `ModelRouteCanaries.allocate` with a stable request key, both request templates and the shared task facts. Potbot compiles the two templates locally using their frozen recipes. The database retains one assignment and one route decision in the same transaction. Pass that decision to the existing signed operation check, then launch with the selected operation and returned request. Reusing the key after a lost reply returns its original selection and job identity. Changed inputs need a fresh key and explicit authorization. The candidate policy rejects new decisions made outside its window.

Use `ModelRouteCanaries.rollback` to stop the window. Rollback is terminal. The same lock orders it with the candidate’s possible-dispatch marker. Candidate work waiting to dispatch is fenced. Work already marked as possibly dispatched keeps its original state and budget reservation. The same request key still recovers that original work. Fresh allocations return to the baseline and require its current independent acceptance and normal worker checks. Expiry or superseding either review also closes candidate admission. Candidate promotion requires a separate rollout decision.

The diagram describes the controller and database contract. The acceptance fixture uses disposable PostgreSQL and a provider-shaped transport to measure exact call counts, including after a lost reply. This headless contract has no interface to capture. Installed worker and independently reviewed holdout evidence retain their own acceptance gates.

## Bind a rollout to a verified workflow step

Migration 70 adds an optional workflow binding. Start with the accepted revision and its [applicability assessment](r7-6-workflow-memory-approval.md). Choose a named step from that revision, an independent evaluator revision and an additional allocation limit of 1 to 100. Collect the epoch and current review ID of **each** route with `ModelRoutingService.inspect`.

Pass those values in a `WorkflowRoute` to `ModelRouteCanaries.start` with the current operator setup token. Potbot checks the signed memory, step evidence and observed target before it saves the binding and window together. The workflow must cover the entire window. An unknown validity bound, an unassessed target or a stale route pin leaves neither record behind. An ordinary canary cannot acquire a workflow binding later.

```mermaid
flowchart TD
    A[Accepted step and two reviewed routes] --> B[Sample up to the trial cap]
    B --> C{Every trial slot independently accepted?}
    C -->|No| D[Keep the reviewed baseline after the cap]
    C -->|Yes| E{Operator confirms the exact binding?}
    E -->|No| D
    E -->|Yes| F[Prefer the candidate within the extra cap]
    F -->|Cap reached| D
    B --> G[Recheck before candidate dispatch]
    F --> G
    G -->|Source changed, defect found or rolled back| H[Block queued effect]
    G -->|Current and authorized| I[Dispatch through the checked worker]
```

Use the same `step_id` for each allocation. `inspect_workflow` shows the binding digest, review pins, phase and consumed slots without returning prompts, source facts or signing material. To promote, pass that digest as `expected_binding_sha256` to `promote` with the operator token. Each trial allocation needs an acceptable outcome from the designated independent reviewer using the agreed evaluator revision. Failed, missing, uncertain or inconclusive evidence cannot fill the sample.

Promotion applies only to this window and repository. It leaves both policies in shadow and keeps the original deadline. For example, a one-slot trial with two extra slots can select the candidate at most three times. A retry after restart returns the same decision or promotion receipt and consumes no additional slot. Rollback remains terminal even when the operator retries a successful promotion.

The worker reopens the signed workflow evidence before recording possible dispatch. The database also checks the active memory revision, watched facts and target generations. Reverting a target pin to its previous value cannot revive the old window. An unrelated fact change leaves the binding intact. A delayed regression stops queued candidate work. The baseline still needs its own current review, task revision, worker grants and budget.

The [integration tests](../../tests/integration/test_workflow_routes.py) use a disposable database, signed fixture artifacts and a synthetic provider response. They exercise the controller boundary. A live deployment still needs its own qualification.
