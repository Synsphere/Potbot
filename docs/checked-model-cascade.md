# Qualified checked-stage model fallback

A workflow may supply one or two explicitly reviewed fallback policies for a
model-only stage. With a qualified selector, Potbot freezes the ordered
shortlist and exact qualifying runtime pins. The first choice is used normally.
Before an allocation and again before launching a checked job, the runtime
must still be available, approved and qualified for the frozen task tier.
A tag resolving to different weights, runner profile or connection is not
substituted silently. Old active qualified runs without runtime pins must be
reviewed and started with a new identity, rather than guessed.

After a confirmed role-invalid response, incorrect frozen factual answer,
or confirmed output-token limit, Potbot can proceed to a later distinct
qualified model on that shortlist. It skips currently unavailable runtimes.
It retains the same stage, original request limits, task, evidence and constraints.
Every attempt has its own original decision, check, job and usage accounting;
the original answer is never overwritten. The successful alternate is attributed
to its own policy in stage history. A completed stage is never repeated.

The database independently requires a single confirmed model-only invocation,
settled budget reservation and usage record, exact workload, same review
scope and frozen alternate. Lost replies, cancellation, unconfirmed
transport outcomes, missing accounting and tool/Cog execution are never
automatic retry triggers. Context-feedback and protected-study recipes remain
pinned. The existing compact output-limit retry is retained when no qualified
alternate can be used. The route report shows the original shortlist; the run
view shows the currently active policy. No benchmark evidence or permissions
are created by fallback.

Migration 73 adds effective-stage and confirmed-receipt guards. Apply it
through the normal migration process before running upgraded checked jobs.
The new PostgreSQL integration tests use only a synthetic transport fixture;
they require the dedicated disposable integration database.

## Forward repair and independent database verification

Migration 74 replaces two generated PL/pgSQL guards without altering the
checksums of migrations 72 or 73. The stage requirement projection must be
parenthesized before subtracting JSON keys; the cascade's local stage variable
must not collide with `model_route_policies.stage`. Both problems were detected
by executing migrations and synthetic model jobs against an actual PostgreSQL
17.12 instance. The targeted acceptance tests include a prefix-73-to-74 upgrade
and valid/invalid checked model replies, including a lost response that must
never be sent again. A dedicated CI job runs these tests against the repository's
pinned disposable PostgreSQL/pgvector fixture on every relevant change.

## Pre-dispatch failover (migration 75)

If a planned model loses qualification or availability before dispatch, the
controller may choose a later distinct, frozen, still-qualified model instead
of blocking the workflow. PostgreSQL allows an absent original allocation, a
terminal internal check with no model job, or an explicitly failed model job
with no dispatch marker, no output, and no hosted request record. A pending
check must settle first. Active, cancelled, or indeterminate model jobs are not
eligible, nor are failed jobs with any hosted request; the existing settled
completion guard still applies to confirmed invalid output. The ordinary run
lock prevents the superseded model from being launched later. Original request
limits, task tier, ownership, independent review and runtime pins remain in force.

The run view now exposes a bounded `route_attempts` history (stage, policy,
decision, check/job states and dispatch flag), without prompts or generated
content. An unavailable model skipped before allocation has no attempt or
charge; a completed internal check or failed unsent job retains its decision.
The original ordered shortlist remains in `model_choices`.
