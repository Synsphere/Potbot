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
