# R7.1 durable temporal steering

**Implementation baseline:** merged main
`2fdce72e5f037c883d67b53838e45ff473eb40be`, reviewed 18 November 2026.

R7.1 connects the existing rule-first steering classifier to the PostgreSQL
reasoning inbox, fenced run, task-budget journal and single reasoning owner.
It implements the current-goal temporal control slice of
[R7](24-atomic-task-routing-and-specialists.md) and U08-T. No new Syn release,
task scheduler, worker queue or independent permission store is introduced.

## Operator behavior

The existing authenticated endpoint remains:

```text
POST /v1/reasoning/{run_id}/steer
{"request_id":"operator-unique-key","prompt":"USER MESSAGE"}

GET /v1/reasoning/{run_id}/steering/{request_id}
GET /v1/reasoning/{run_id}/steering
GET /v1/reasoning/{run_id}
GET /v1/reasoning/{run_id}/events
GET /v1/reasoning/{run_id}/invocations
```

Workspace membership and the existing request-body/authentication rules remain
authoritative. The original approving principal is retained with every new
request; readback does not relabel that source as the current reader.

| Component | Admission and execution |
| --- | --- |
| `interrupt` | The request transaction fences subsequent dispatch immediately. The owner acknowledges it without another model call and ends this reasoning run as `interrupted`. |
| `deferred`, current goal | Captures the exact operation active at intake. Only a confirmed successful predecessor permits graph admission at a checkpoint. If the owner was idle, the retained checkpoint is the predecessor. |
| `deferred`, next goal | Explicit next-task/after-completion requests retain a dependency on the entire current run. They are not reinterpreted as current hypotheses or automatically launched. |
| `background` | Retains literal source-linked context. New material context revises assumptions; repeated identical text retains another source without another material revision. |
| `clarify` | Retains the question and an explicit clarification outcome without dispatch. |

For example, `FYI, only 2GB RAM; stop now; add edge-case handling` yields three
independently identified components. The fact is retained, subsequent dispatch
is fenced, and the deferred instruction is left unexecuted. A mixed message is
never silently reduced to just its highest-priority label.

The classifier handles separate sentences, lines, semicolons and explicit
conjunctions. It protects quoted examples, inline code and code fences, and
records exact UTF-8 source spans and hashes. This is a bounded syntax contract,
not a claim of unrestricted natural-language parsing. Ambiguous free-form
requests remain explicit; a model is not used to decide an urgent stop.

## What an acknowledgement means

The response adds immutable `components`, original `principal_id`, append-only
`component_results`, and an `acknowledgement`. `dispatch_fenced: true` means
future calls in this run cannot pass admission. It does **not** mean a remote
request already sent has stopped. `in_flight_stop_confirmed` remains false
unless a separate executor can establish such evidence; this increment makes
no such claim.

Model transports receive a cancellation callback that also observes the
durable stop flag. A transport that cannot interrupt safely may finish its
already admitted call. Its actual completion and usage are retained before the
run stops. A transport that fails without a terminal receipt remains
indeterminate. Evidence calls use the same admission fence; there is no false
claim that every external evidence adapter supports in-flight cancellation.

Non-streaming inference reports HTTP 409 with `reasoning_interrupted` for this
terminal condition. A stream whose headers were already sent reports that code
in its final error event and emits `[DONE]`; it does not send a fabricated
successful answer.

## Dispatch and context ordering

Migration **48**, `reasoning_temporal_schema`, extends the existing run and inbox
tables. `reasoning_runtime_dispatches` records possible-dispatch boundaries and
their observations. It is an execution receipt table, not a work queue.

Steering intake and each model/evidence admission lock the same run row. A call
admitted before a concurrent stop is an existing possible effect. A call whose
admission follows the accepted stop is rejected. The dispatch also requires the
exact checkpointed node claim, live lease and context epoch. A second active
dispatch is rejected until the prior observation is retained.

Task-bound calls retain the existing budget owner. Its dispatch transaction
also checks the stop flag under the run lock. A confirmed unsent reservation is
released. A possibly sent call without usage keeps its original hold; changing
the steering state never refunds uncertain work or silently retries it.

Background context is included as literal user data in the next compiled prompt,
with source identity, source hash, context epoch and task-understanding revision.
It is explicitly not independently verified evidence. Conflicting source facts
remain separate records. A background update racing prompt compilation forces
a fresh undispatched prompt; only confirmed unsent attempts may be rebuilt.
Four consecutive context races exhaust that bounded admission attempt rather
than permit an old prompt to slip through.

Generated hypotheses retain their proposal revision. Questions produced before
a material context update cannot acquire a current revision merely because
their investigator node was created later. A fresh generator may reassess an
unexecuted duplicate proposal; otherwise stale questions are marked
`context_reassessment_required` and do not dispatch. The critic and synthesizer
receive the retained facts and the actual missing-evidence status.

Background information alone creates no hypothesis, new task or authorization.
The same registered tool authority and provider disclosure policy still govern
every admitted operation.

## Dependencies and recovery

Current-goal deferred components name an immutable dispatch UUID or checkpoint.
The controller and the transactional component-decision owner both enforce that
dependency. A failed, indeterminate or confirmed unstarted predecessor cannot
release deferred execution. An explicit next-goal component names the run and
becomes eligible for a separately admitted goal only after successful run
completion. R7.2 owns that subsequent task scheduling; R7.1 retains the request
and its dependency without claiming to have performed it.

Duplicate submission of the same original body and request ID returns its
retained receipt, including after the run ends. Reusing a key for different text
fails. A database trigger prevents source mutation and replacement of recorded
component outcomes. Fenced owner decisions cannot be published with an expired
or substituted lease. Legacy pre-migration requests remain readable and retain
their existing interpretation.

The existing run-recovery rule remains: interrupted or expired calls are never
automatically replayed. Inspect the run, component outcomes, event history and
budget invocations before creating a newly admitted run. There is no implicit
`resume` of an interrupted process. A pending next-goal component is evidence of
an unperformed request, not an execution receipt.

The existing file-only steering prototype is unchanged. Durable R7.1 behavior
requires the production PostgreSQL inbox and run store configured together, as
the service launcher already does. Apply migration 48 before starting the
updated API and reasoning workers.

## Bounds and qualification

Intake accepts 1–8192 UTF-8 bytes and at most 16 literal components per request.
A run retains at most 128 ordinary requests and at most 128 admitted background
components / 32768 background text bytes. One additional urgent stop can be
admitted after the ordinary request capacity is exhausted. If a mixed stop also
exceeds background capacity, the stop still commits and those new background
components carry explicit blocked outcomes. Existing pending next-goal requests
cannot hide a later stop behind a page boundary.

The dedicated workflow `.github/workflows/reasoning-r7-1.yml` runs deterministic
classification, tree, HTTP and regression checks plus real PostgreSQL
migration/RLS/lifecycle tests. Its fixture model transports and source adapters
are explicitly synthetic; no paid model or live vendor credentials are needed.

Acceptance covers mixed intent and exact Unicode spans; quoted/code examples;
idempotency and source immutability; independent API/owner transactions; expired
leases; stop before model and evidence admission; stop during a call; held versus
released task budgets; background races before dispatch and during hypothesis
generation; next-goal retention; and context-capacity emergency handling.

These tests establish the supported local controller behavior. They do not
qualify live provider cancellation, arbitrary natural-language parsing,
distributed atomic scheduling, installed-host capabilities, Syn activation or
the entire U08/R7 programme. Existing Syn release-dependent work and global
runtime qualification remain separate gates.

## Correction study intake (advisory only)

Steering timing and a possible correction of flawed previous reasoning are independent classifications. The second signal never changes an interrupt, deferral, background/context or clarification outcome. It is not confirmation that a reasoning failure happened. Literal quoted and fenced examples, ordinary new work, changed preferences, questions, and the owner correcting their own expression should not be treated as definite flaws.

A clear correction produces an immutable `case_study` in the existing steering component JSONB, with source request/component IDs, source text SHA-256 and principal, run ID, observed checkpoint, event cursor, context epoch and active dispatch ID (if present). The observed dispatch is only a context anchor, **not** an identification of the affected decision. Its `affected_decision` is unconfirmed, status is `pending_investigation`, and `verified_fault` and `training_eligible` are false. The original steering text already exists in the scoped inbox; the investigation index never copies it. Duplicate submissions return the original record. A correction remains visible even if a separate explicit stop subsequently fences the run. No graph mutation, retry, feedback export or training-data admission is authorized by the flag.

`GET /v1/reasoning/steering-case-studies?limit=100&offset=0` lists recent pending investigation references scoped to the authenticated workspace, with a bounded page and `has_more`. `GET /v1/reasoning/{run_id}/steering-case-studies` lists one run. Existing steering get/history also exposes case-study references; authorized investigators can inspect the existing source prompt, checkpoint and events to establish the actual faulty decision, including competing evidence. Case-study review/verified-example intake must remain separate: consent, source identity, correctness, privacy and holdout lineage checks are required before the existing continual-training store accepts a reviewed example.

Four local CPU numerical logistic candidates were actually trained on synthetic family-labelled examples. Each new iteration retires prior experiments into development and uses new screen/holdout phrasing families. Runtime pure-Python scores were compared with sklearn probabilities; all 488 predictions can be replayed from retained checkpoints. Results (screen / medium holdout): v1 10/12 / 84/110, v2 12/12 / 97/110, v3 12/12 / 95/110 (zero false positives), v4 12/12 / 98/110. None met the 109/110 conditional promotion gate and zero false positives, so no checkpoint is installed for live classification. The bounded conservative explicit-correction fallback is used instead. Failed cases and exact weights/lineage are retained in `benchmarks/steering-correction-v{1,2,3,4}` for further training. This advisory fallback is not an offline model qualification.

### Source-linked investigation opinions

Migration 79 adds `reasoning_correction_reviews`, an append-only, RLS-scoped ledger separate from the original immutable intake. A reviewer can append a bounded opinion with `review_id`, `verdict` (`reviewer_concludes_fault`, `reviewer_rejects_fault`, or `inconclusive`), `target_sequence` (integer or null), and `review_note` (1–2048 UTF-8 bytes) through `POST /v1/reasoning/{run_id}/steering-case-studies/{case_id}/reviews`. A fault opinion requires a committed decision event no later than the correction's observed cursor. The database derives the event subject/type and digest from the actual event, refuses a forged source/principal or non-consecutive revision, and never modifies the original case. A repeat of the same review ID and contents is idempotent; a changed body conflicts. Review history is available through the same path with `GET`.

The workspace queue includes unreviewed and latest-inconclusive cases; a conclusive review removes the item from the pending queue without deleting its history. A later review can append a revised opinion. The review is an authenticated person's assertion, not a certified failure or consent to train. `verified_fault` and `training_eligible` remain false; the separate trusted-verifier and consent gates are still required.

A matched native Nemotron4B thinking correction classifier subsequently passed 12/12 and 110/110 with zero false flags, providing a scoped offline-qualified alternative. The live steering intake still uses the conservative local detector; this evidence does not authorize automatic route substitution or send private messages to external models.
