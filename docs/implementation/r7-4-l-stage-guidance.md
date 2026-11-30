# R7.4-L guidance at a checked stage

An operator can add guidance to a critique or synthesis after reviewing the preceding checkpoint and before the next stage is allocated. The [checked reasoning workbench](r7-4-k-checked-reasoning-workbench.md) saves the guidance separately from the original plan and shows the retained values.

![Checked reasoning workbench showing two draft constraints for the current critique stage, with Advance disabled until the draft is saved or cleared.](../media/r7-stage-guidance.png)

*The implemented workbench rendered in an isolated browser fixture with a synthetic investigation.*

## Guide the current stage

Inspect an active run before starting the next check. At an unallocated critique or synthesis, enter one constraint per line and select **Save stage guidance**. The workbench accepts one to four distinct constraints of up to 256 UTF-8 bytes each. Confirm that the configured model may receive that guidance. Reading a run and saving guidance make no inference request. The separate **Advance checked stage** control still authorizes one stage step through the ordinary worker and task budget.

The committed constraints belong to that run and stage. A repeat of the exact save returns retained status. A change after allocation would alter the checked prompt, so Potbot refuses it. Keep any guidance revision for a separate investigation. The original plan, preceding checkpoints and settled usage remain available.

If an advance races with a guidance save, the database requires the compiled prompt to match the constraints retained for that stage. A stale compilation rolls back. The controller returns the current stage for inspection. A fresh explicit advance uses the saved guidance. This keeps a lost response or simultaneous command from launching an unguided job.

## Learn from earlier checked stages

Open **Model history** under a stage to see what happened when the same reviewed model and prompt policy handled comparable tasks. Saving a new checked-reasoning plan freezes its history. Inspecting or resuming that run shows the same counts and model choices. Building the history and comparing the shortlist add no inference calls.

Potbot looks at the owner's 32 most recent runs in the workspace. Within that window it matches a different task in the same repository, the same reasoning step and answer-check kind, and the exact policy epoch and review. The record pins the recipe, baseline deployment and evaluation plan. A stage attempt begins when the controller allocates its decision. The workbench reports distinct tasks, stage results and whole-workflow completions. A synthesis can pass a provider check and still fail its factual check. Zero comparable attempts means the model has yet to supply evidence in this window.

![The synthesis stage shows one earlier attempt, one failed fact check and the prompt guidance “Recount each label”.](../media/checked-step-history.png)

*Model history rendered in a local browser from the fresh task's PostgreSQL integration-test status. The two tasks used different labels and observations. The provider supplied scripted answers.*

### Tailor the synthesis prompt

To enable feedback for a deployment, include `"context_profile": "checked_step_feedback_v1"` in its reviewed `synthesizer` recipe. Use the `model_role_schema_v1` variant, `json_object_v1` output contract and the existing supported structured provider route. A recipe change has its own digest and goes through the usual independent route review. A newly reviewed policy starts with an empty sample. Earlier benchmark transcripts remain development evidence. A pre-upgrade failed run with no retained factual verdict stays ungraded.

| Latest comparable factual result | Next matching synthesis prompt |
| --- | --- |
| No graded result, or a verified answer | Use the ordinary structured prompt. |
| Count differs from the current records | Start each label at zero, tally once and check the total. |
| Minimum-cost choice fails the frozen facts | Filter by capacity, then copy the ID, capacity and cost of an eligible cheapest record. |

Only the fixed instruction and its short focus code travel with the current task. Previous source text, answers and decision identifiers stay out of the model packet. A later verified success clears the cue for subsequent tasks. Diagnosis of a lost reply, a tool failure or an ungraded output uses the ordinary job evidence. The operator's saved guidance and the independent answer checker still apply.

### Name models for each step

Set a stage's `policy_id` and unfilled `request` to its first preference. An optional `fallbacks` array accepts one or two further objects with those same two fields, in preference order. Each option must cover the same task, stage role, atomic kind, independent reviewer, evaluation plan and compatible output contract. Hosted options keep the same provider and input limits. Native options also keep the same agent, repository state, request type and model input limits.

When a plan starts, Potbot checks every named baseline against its current independent review. Only an admitted shadow-stage baseline is eligible. A regression, expired review or canary reservation removes it from consideration. A run with no eligible choice stops before any job is queued. Retrying the same run ID returns its saved selection. A changed review between planning and dispatch stops that stage.

### Use outcomes from ordinary work

A shared workflow template can name its model and prompt alternatives once. Each subsequent run uses the ordinary checked-reasoning CLI or workbench. The controller looks back over up to 32 settled runs on the same repository, owned by the same principal, for that role and the eligible policies. It compares the workflow and skill revisions, constraints, request limits and type of factual check. Each other task supplies at most one grade per configuration. A synthesis can earn a grade from its independent factual check. For other roles, a favorable grade requires an acceptable outcome review and a completed workflow. Unchecked replies, inconclusive reviews and runs that needed a separate operator instruction supply no favorable comparison.

| Evidence at plan start | What runs on the current task |
| --- | --- |
| New step, changed revision or too little evidence | First currently admitted configuration in the declared order. |
| First choice failed its last two graded tasks | One ordinary task can try a reviewed alternative. Concurrent starts share the opportunity. A failed alternative gives the next eligible option a turn. |
| Alternative passed its last two graded tasks while the first choice still has two failures | The same alternative and its reviewed prompt recipe. |
| Reliable first choice has verified usage on two different inputs, and one of those workloads recurs | One comparison on the naturally repeated work. The controller can try an alternative on up to two distinct observed workloads in the window. |
| Both passed on at least two identical pairs of compiled inputs, with a lower recorded charge on every pair | The first qualifying cheaper alternative. A failure on either route, a missing charge on a matched input or a tie prevents this preference. |
| Both passed on the same compiled inputs and actual charges are unknown | Fewer provider-reported tokens on every pair can decide the choice if the settled cost estimate also stays level or falls on each pair. |

To group different tasks under a shared workflow step, supply the optional top-level `workflow_step` record below. Use actual revision digests from the workflow and skill. The runner adds the reasoning role to the identity. A literal source excerpt cannot set this field. Without the record, checked synthesis can still compare like factual checks. Other roles use the task text as part of their scope.

```json
{
  "schema": "potbot-workflow-step/v1",
  "workflow_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "skill_revision": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "step_id": "venue-status"
}
```

The workbench shows the reason, observed pass and failure counts, the selected context profile and the unit behind any comparison. Hosted measurements use the settled invocation on each exact stage input, including upstream outputs. The current gateway records a provider token count and estimates money from the rate card. A monetary preference requires measured or provider-reported charges. Unknown local resource use stays unknown. Operators can place the smallest qualified deployment first, then use these results to see whether its whole workflow meets the required quality.

![Checked-reasoning workbench showing the selected configuration and its evidence from ordinary tasks](../media/ongoing-step-choice.png)

*The workbench component rendered from a PostgreSQL integration run. Its scripted provider exposed two model identities. Across the two matched inputs the fixture reported 30 tokens for the first configuration and 18 for the selected one. Both passed both checks.*

### Give a smaller model the relevant source context

A reviewed synthesis recipe can select `research_subjects_v1`. The compiler tallies every label, names the most frequent labels and preserves ties. For a capacity-constrained decision it keeps the eligible offers and all cheapest ties. A `potbot-research-excerpt/v1` record contains a source `id`, its literal `quote` and a list of named `subjects` supplied by the workflow. The packet keeps contrary and untagged quotes too. With several fact sets it makes no inferred link between the tables and the sources.

On the saved venue-recording case the packet now names *completed*. Its source establishes that the event happened and leaves the recording release unknown. On the venue-date case it names *provisional* and keeps the source that forbids advertising a confirmed date. These are checks of the input that the model receives. A fresh independent model comparison is needed to measure any change in judgment accuracy. [Four saved development cases](../../examples/agentic-benchmark/research-source-judgments.json) · [Routing and source controls](../../tests/unit/test_ongoing_step_selection.py) · [Real queue integration test](../../tests/integration/test_ongoing_step_selection.py).

## Evidence

The PostgreSQL test saved guidance after the controller had read the next stage and before it allocated the check. It observed an empty queue after the stale attempt, verified the exact operator constraints in the next compiled prompt and provider request, and observed one settled usage record for each completed stage. A direct late insert using the run owner's restricted database account was refused.

Both supported migration histories upgraded from revision 55 to 56 with every previous checksum and the original hosted outcome, sharing and review records intact. The browser fixture verified an explicitly confirmed save, loss of its reply, and recovery by inspection. The compatibility chat inbox and managed installed runtime retain their separate qualification.
