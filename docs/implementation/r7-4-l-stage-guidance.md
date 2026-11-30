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

Potbot selects the first named baseline with a current independent review in the shadow stage. A regression, expired or held review, or reservation for a canary makes a route ineligible. The workbench lists the choices and comparable counts for each model. When none is eligible the controller declines to save the plan. A retry using the original run ID returns the saved choice. If its admission later changes, the running task stops at the ordinary check. The next new plan can select an eligible fallback.

These observations can identify a model and step worth testing. Choosing the smallest deployment still requires paired comparisons on protected cases and measured resource use. General workflow lessons have their own admission and revalidation path. [Workflow memory approval](r7-6-workflow-memory-approval.md) · [Embedded improvement plan](u14-embedded-workflow-improvement.md).

The PostgreSQL tests exercise a failed count on one task, a checked answer on another, an unrelated check, a frozen retry and a fallback completing through the worker. Compiler controls compare both prompts on identical records under the same factual grader. The provider responses are fixtures, so these tests measure the controller's behaviour. [Integration scenarios](../../tests/integration/test_reasoning_step_feedback.py) · [Prompt controls](../../tests/unit/test_checked_step_profile.py).

## Evidence

The PostgreSQL test saved guidance after the controller had read the next stage and before it allocated the check. It observed an empty queue after the stale attempt, verified the exact operator constraints in the next compiled prompt and provider request, and observed one settled usage record for each completed stage. A direct late insert using the run owner's restricted database account was refused.

Both supported migration histories upgraded from revision 55 to 56 with every previous checksum and the original hosted outcome, sharing and review records intact. The browser fixture verified an explicitly confirmed save, loss of its reply, and recovery by inspection. The compatibility chat inbox and managed installed runtime retain their separate qualification.
