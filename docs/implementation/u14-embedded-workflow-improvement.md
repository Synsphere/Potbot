# Embedded improvement of reasoning, memory and model use

**Required by Kieran, 29 November 2026. Implementation started in checked reasoning.** Potbot's
normal task lifecycle must continually improve prompts, context inputs, common
workflows and skills, and its preferred models for individual workflow steps.
The objective is the smallest measured deployment that reliably meets each
step's contract and the complete task's quality requirements. This document
specifies implementation work; the current research experiments are development
evidence and do not establish an installed, continuously learning runtime.

### First implementation in checked reasoning

The first slice connects parts of SI00, SI02, SI04 and SI06. On a new checked
run, Potbot freezes private evidence for each stage and its explicitly named
model alternatives. A reviewed synthesis recipe can use a verified failure
on another task to add a short instruction for the matching check. A later
verified success clears the instruction for subsequent runs. The workbench
shows the denominators behind each model's history.

A new ordinary run now uses those outcomes to choose among the step's reviewed
model and prompt alternatives. Two successive factual failures can give another
configuration a turn. Two verified passes for that alternative can earn it the
next comparable task. A routine repeat of measured work can also compare
configurations that already pass. Two distinct exact input matches with lower
verified charges on both can change the choice. When actual charges are
unknown, fewer provider-reported tokens on both inputs can qualify if the
estimated charge never rises. The receipt names the metric and records the
quality counts and paired totals. Each task still dispatches its usual
number of jobs.

An optional workflow step ID and exact workflow and skill revisions allow
different task inputs to contribute to one step's history. The normal run,
review and billing records supply the memory for this decision. A short window,
independent grades, retained counterevidence and review checks at dispatch
limit where it applies. Whole-workflow completion and the original review
authority remain part of admission.

The PostgreSQL scenarios cover the reviewed alternatives and the dispatch
boundary using scripted responses. Protected model comparisons, physical
resource ordering, admission of new reusable workflow or skill memories and
integration into other runners remain open.
[Operator procedure and fixture capture](r7-4-l-stage-guidance.md#use-outcomes-from-ordinary-work).

### SI06 measured workflow replay

The [queue test](../../tests/integration/test_ongoing_step_selection.py)
runs ten different count tasks in the same order under three policies. Each
attempt gets a fresh episode and goes through proposal, critique, synthesis
and the independent factual check. The provider replies and usage reports
are scripted. The PostgreSQL queue, prompt compiler, routing decisions,
settlement and grading are real.

| Configuration | Verified workflows | Corrections after a cue | Reported tokens across all attempts |
| --- | ---: | ---: | ---: |
| Fixed model without feedback | 1/10 | 0 | 450 |
| Fixed model with feedback | 3/10 | 2 | 450 |
| Feedback and a reviewed alternative | 6/10 | 2 | 432 |

```text
Input                  1  2  3  4  5  6  7  8  9 10
Without feedback       ✓  ×  ×  ×  ×  ×  ×  ×  ×  ×
Fixed with feedback    ✓  ×  ✓  ×  ✓  ×  ×  ×  ×  ×
Adaptive               ✓  ×  ✓  ×  ✓  ×  ×  ✓  ✓  ✓
Adaptive synthesizer   A  A  A  A  A  A  A  B  B  B
```

*Recorded replay. A tick means the whole workflow passed. A cross means
the final answer failed despite all three generation jobs succeeding.*

After failures on inputs 2 and 4, the next matching request received a
count check reminder. Each verified correction cleared the cue. A different
check received no cue. After failures on 6 and 7, the router tried B twice
and selected it on a third fresh input after both trials passed.

The [paired evaluator](../../src/potbot/evaluation/workflow_learning.py)
counts all 90 generation receipts, including failures. It rejects mismatched
inputs, reused episodes and lessons from other arms. Missing usage or a
regression on any paired case prevents a savings claim. The 18-token
difference comes from three scripted changes of synthesizer. This development
test grants no live preference and measures neither hardware savings nor
the accuracy of an installed model. The [workbench capture](../media/checked-step-history.png)
shows how a previous verdict appears on a later task.

### Paired synthesis comparisons in normal use

A graded checked run now exposes a private development case through its normal
status, CLI and operator API. The existing R7.3 experiment runner reuses the
production compiler, structured answer contract and factual verifier to compare
the original prompt with its cue on the same deployment. The first 16 measured
local generations produced two correct answers per arm across eight pairs.
Both models missed the same three of four fresh cases. SI03 now has a measured
development comparison. Protected qualification, bounded automatic admission of
new benchmark jobs and per-skill deployment promotion remain open.
[Measured comparison and operator commands](r7-3-g-checked-synthesis.md).

### Count and filter before source judgment

SI01 and SI03 now cover two research steps in the ordinary prompt compiler.
A tagged evidence record supplies complete label counts or the eligible offers
and all lowest-cost ties. The routed job retains the input observations and
source excerpts. The four earlier numerical cases pass the existing factual
grader with this controller operation.

A frozen development comparison then measured the models on the interpretation
that remained. On four fresh claims, SmolLM2 360M scored 0/4 with either input.
Qwen2.5-Coder 1.5B moved from 1/4 to 2/4 by citing the correct eligible offer.
The per-model audit records full passes, verdicts and source IDs separately.
Each model still missed both venue cases. No deployment gained a preference
from these four cases.

SI01 now has a reviewed subject-linked synthesis profile. It names the most
frequent status, keeps ties and empty samples explicit and associates excerpts
with the subjects named in their source data. Replaying the four development
packets checks those associations and retains every quote. The next SI03
accuracy comparison needs fresh venue tasks, an insufficient-evidence case,
conflicting sources and the same verdict-and-citation grader. Only production
receipts or independently qualified cases can affect a workflow preference.
[Research evidence and measured comparison](r7-3-g-checked-synthesis.md#controller-prepared-research-evidence).

This extends **U14-L**, **U08/U09/U10/U11**, **R7.3–R7.6**, **B06/B09/B10**,
and **RD32–RD37**. Keep their existing identifiers, owners and qualification
gates. PostgreSQL, the reasoning graph, memory admission, PromptCompiler,
ContextEngine, skill lifecycle, EvaluationService and operator job/Cog gateway
supply the integration points. All improvement work uses those normal owners.

![Proposed flow from ordinary task evidence through memory and paired evaluation to versioned step preferences and normal reasoning](media/embedded-workflow-improvement.svg)

*Design illustration: the proposed loop reuses the normal execution, memory,
evaluation and routing lifecycle. It is not a screenshot of installed behavior.*

## Required behavior during ordinary use

1. At normal task planning, retrieve applicable admitted workflows, skills and
   lessons. Compile a bounded context packet and select each step's qualified
   model/profile using the current versioned preference policy.
2. At each meaningful step checkpoint, retain the actual input/context identity,
   model deployment, selected and used memory, tools, output, independent checks,
   uncertainty, costs and resource observations through existing receipts.
3. At task completion, failure, correction or a later discovered defect, update
   the existing outcome/feedback record. Successful, failed, unknown and flaky
   attempts all contribute evidence; missing measurements remain unknown.
4. Existing memory consolidation proposes narrow, source-linked lessons and
   workflow improvements. Existing admission decides whether they can be used.
   Repeated failures, frequent use, drift and expensive escalations raise the
   priority of an existing evaluation job for the affected step or workflow.
5. Within the remaining approved improvement budget, normal jobs compare a
   bounded candidate change with the current baseline. Preserve independent
   grading and protected cases. Qualifying results update a proposed preference
   or artifact revision through the existing promotion process.
6. Subsequent normal tasks pin the admitted revision. The existing health
   monitor detects regressions and restores the last qualified configuration.
   Corrections invalidate only affected lessons, profiles and dependent routes.

"Continually improve" means every eligible task supplies evidence and the
controller regularly considers an improvement. It does not require another
model call for every receipt, a rewrite on every request or an unbounded tuning
loop. A no-change decision records a reason such as sufficient evidence, no
useful candidate, uncertain attribution, protected data or exhausted budget.
Collect administrative lifecycle events without recursively launching another
learning job; use the existing memory collector origin filter/idempotency key.

## One shared workflow contract, tailored presentations

Normalize frequently used workflows and skills into the existing versioned
workflow/skill records. Preserve their original author, origin, licence,
resources, prerequisites and approved meaning. A normalized step declares:

| Contract component | Required content |
| --- | --- |
| Identity | Workflow and skill revision, stable step ID, task/atomic kind and dependencies |
| Inputs | Typed fields, source/receipt references, freshness, missing/unknown states and applicability |
| Execution | Existing admitted operations, finite bounds, permissions, retry/idempotency and escalation rules |
| Outputs | Typed result, evidence requirements, uncertainty and explicit completion conditions |
| Verification | Independent checks, negative controls, failure classes and the complete workflow's acceptance checks |
| Reuse | Scope, environment/version guards, source lineage, counterevidence and invalidation dependencies |

Separate deterministic work such as counting observed entities, schema checks,
permission enforcement and receipt comparison from model judgments. Report
controller and model contributions separately. Preserve semantic distinctions
such as unknown versus zero and transmitted versus accepted.

PromptCompiler renders this shared contract for an exact model deployment and
role: smaller atomic requests, concrete valid examples from development data,
typed values, short evidence-first decisions and explicit abstention. The
provider adapter retains tokenizer/chat-template and native tool dialect
ownership. Tailoring may change presentation, decomposition and bounded context
selection; it cannot remove mandatory constraints, verification or approvals.

ContextEngine supplies progressive disclosure, scoped relevant sources, memory
support/counterevidence bundles, precise IDs and compact state summaries.
Retain the exact rendered packet, tokenizer-based input length, selection and
omission reasons, memory revisions, compaction lineage and prompt hash. If
required qualifications do not fit, defer or escalate the step. Do not drop the
qualifications while keeping an attractive claim. Learned memory is input data;
only admitted compiler/skill revisions supply executable instructions.

## Evidence-based preferences for every skill and workflow step

Extend the existing model-role evaluation and routing records with a preference
projection keyed by **workflow revision + skill revision + stable step ID +
task stratum + permitted deployment environment**. Aggregate role priors can
help cold starts, but a whole-workflow winner does not establish every step's
best model. An extraction, policy decision, critique and final synthesis in one
workflow can have different preferred deployments.

Each cell retains the following proposed fields; reconcile names with existing
schemas before implementing an additive migration:

| Field group | Information retained |
| --- | --- |
| Exact candidate | Model/weights revision and hash, quantization, backend, tokenizer/template, host and context/offload settings |
| Tailoring | Prompt/compiler version, context/retrieval profile, normalized step/skill digest and memory snapshot |
| Evidence | Compatible suite/grader versions, actual attempts and denominators, quality/confidence, failure strata, receipt links and last validation |
| Efficiency | End-to-end and step latency, input/output/cache tokens, RAM/VRAM, measured storage and cost per verified success |
| Decision | Preferred qualified deployment, ordered qualified fallbacks, applicability, sample sufficiency, expiry/invalidation and reason |
| Lifecycle | Candidate/shadow/canary/qualified/held/superseded state, authorizing policy/decision, predecessor and rollback target |

Show the eligible alternatives and practical reason for each preference. An
untested or insufficiently evidenced cell remains unknown. A synthetic pilot,
model self-confidence, parameter estimate or installation alone cannot qualify
it. Similarity to another task is a candidate-selection signal with explicit
transfer limits, not a substituted success measurement.

Among candidates meeting the step-specific correctness, evidence, safety,
reliability and latency floors, prefer the smallest measured working deployment
under a predeclared resource/cost ordering. Use real RAM/VRAM and complete
loading/context requirements; MoE active parameter counts do not describe total
weight storage. Prefer an existing deterministic operation when it satisfies
the contract. Account for retries, verifier calls, model switches, load time and
escalation when comparing whole-workflow cost per verified success.

R7.4 chooses through this projection before admitted leaf dispatch. Use the
qualified larger fallback when ambiguity, required context, failed independent
checks, distribution drift or resource admission defeats the small model.
Bound repairs and escalation, preserve partial evidence, and reconcile uncertain
effects before any retry. Verify complete workflows as well as isolated steps:
locally successful steps can still produce a failed task.

## Integration with reasoning and admitted memory

| Existing owner | Required connection and retained invariant |
| --- | --- |
| [R7.1/R7.2 reasoning and atomic tasks](24-atomic-task-routing-and-specialists.md) | Normal graph planning uses normalized step contracts and current preference revisions. Preserve urgent steering, dependencies, finite decomposition, exact operation admission and budget reservations. |
| [R7.3 independent comparisons](r7-3-a-paired-atomic-benchmarks.md) and [R6.6 monitoring](23-agentic-model-benchmark-and-monitoring.md) | Share run/attempt identities, deployment pins, paired outcomes, cost and health events with B06/B09/B10. Reuse reviewer calibration, protected gold and deployment bindings. |
| R7.4/R7.5 selection and monitoring | Preferences are scoped, explainable routing inputs. Shadow/canary, promotion and rollback use current admission; runtime health invalidates stale preferences. |
| R7.6 and [object memory](../object-memory/implementation-plan.md) | Actual task/checkpoint evidence proposes episodes, conditional procedures and lessons through memory.propose/consolidate/admit. Existing accepted-head CAS, scope and lineage rules decide use. |
| [RD32–RD35 feedback and memory](recent-potbot-development-reconciliation.md) | Preserve explicit/inferred feedback, technical result versus preference, success/failure/unknown/flaky state, applicable_procedure, counterevidence and dependency_impact. Correct a lesson without rewriting past knowledge. Silence supplies no positive feedback. |
| [PromptCompiler](18-model-prompts-r3-r4.md), U09 and ContextEngine | Compile exact model/role presentations from admitted contracts and scope-filtered memory. Record candidate, included, actually used, verified and measured-utility stages separately. |
| [Skill acquisition and authoring](u04-a-portable-skill-acquisition.md), U11/C/S | Propose immutable new workflow/skill revisions with semantic diffs and resource hashes. Follow existing review, install/activate, compatibility, rollback and revocation; preserve imported originals. |

The learning chain is **observed execution → candidate lesson → admitted
conditional memory → candidate prompt/context/workflow/step preference →
independent evaluation → admitted revision → subsequent ordinary task**.
Each transition keeps source identities and epistemic status. A model's own
explanation of why it failed is a hypothesis until checked.

Enforce memory eligibility before retrieval/ranking, pin valid_at/known_at and
deletion generations, and propagate correction/revocation through derived
summaries, context caches, tailored skills, experiment exports and routing
evidence. Source deletion immediately excludes dependent reusable content;
restore respects the deletion journal. Retain only permitted minimal audit
identities after erasure. Persistent user-memory integration waits for the
existing qualified memory slice and its deletion/restore gates.

Demonstrate P125 two-task learning: task A exposes a verified failure; its
admitted, applicable lesson changes task B's context/procedure; independent
grading checks B against an untouched later case. Include a no-lesson ablation,
a contradictory/corrected lesson and an unrelated task. Training candidate
weights under P149/P150/P152 remains optional post-baseline work with its own
provenance, consent, deletion and reversible deployment requirements.

## Embedded benchmarking and analysis

Observational telemetry from ordinary use identifies candidates and problems;
it does not prove a causal gain. Use compatible paired evaluation to distinguish
a prompt, context, memory, workflow or model change from easier tasks or a new
grader. Keep the baseline and independent grader fixed within each comparison.

- **Development:** replay saved failures, include positive/negative controls,
  and explore a bounded candidate set. Label development fixtures and seen
  failures; optimizing on them cannot establish held-out generalization.
- **Qualification:** freeze candidates, input strata, budgets, seeds, source
  identities and primary metrics before protected cases are opened. Split by
  task/repository/time and exclude gold/future feedback from all model/context
  inputs and proposal-generation memory. Refresh compromised holdouts.
- **Ablation:** change one component at a time where practical; then test the
  combination end to end. Compare prompts at fixed context, context at fixed
  prompt/model, admitted memory versus no memory, normalized workflow versus
  predecessor, and candidate model versus the qualified route.
- **Analysis:** report paired case differences and uncertainty, Ns, failures,
  abstentions, false completion, evidence support, safety outcomes, tokens,
  latency, interventions and cost per verified success. Separate deterministic
  assistance from model reasoning, warm from cold loading, infrastructure
  errors from task errors and censored attempts from completed cases.
- **Promotion:** apply predeclared role/step floors, minimum evidence and
  non-regression margins, independent security tests and workflow acceptance.
  Retain rejected/no-gain candidates and total search costs. Correcting a grader
  creates a new version and explicit regrading; never silently alter historical
  scores. Model judges need the existing calibration/order-bias checks.

Follow B-series repeated-trial guidance and R7.3 reviewer/deployment gates.
Small authored pilots select the next experiment; release or live routing
claims require independently reviewed protected evidence and actual intended
host/provider qualification. Do not turn a winner on a few cases into a global
default. Every active preference must name the evidence and scope that support it.

## Admission, resource limits and normal job scheduling

Normal run finalizers emit deduplicated improvement observations into existing
jobs/outbox records. Existing priority/capacity controls admit bounded analysis
or benchmark work during permitted idle capacity or the established maintenance
window. User work and urgent steering retain priority. Protect active hardware
owners and checkpoint only through their existing procedures.

The operator's existing policy sets finite calls, tokens, cost, time, disk,
GPU/RAM and candidate-count caps per task/window; preserve reservations and
measured settlement across restarts. Coalesce identical proposals and stop after
the candidate bound, exhausted budget or repeated no gain. Charge the whole
improvement job, including failed attempts, setup, analysis and stronger models.
Keep comparison work off the critical path where feasible. Offline fixtures use
normal admitted execution without repeating real sends or uncertain operations.

Promotion remains explicit through the existing operator-managed workflow. Any
future unattended promotion requires an explicit scoped policy, independent
evidence, atomic predecessor check, canary and rollback. Current advisory
qualification reports stay advisory until that integration is implemented.
Learning cannot modify permissions, independent graders, security rules or
protected user preferences. Preserve existing external-action approvals.

Use project-local models/ and model-specific caches, existing verified weights
and supported read-only sharing where qualified. Admission includes scratch,
VHD/host free space, reserve and cleanup estimates. No model downloads or full
catalogue sweeps follow merely from a learning event. Keep privacy-filtered
aggregates separate from private prompts/traces and enforce retention/deletion.

This change adds requirements to normal usage; it creates no automation or new
scheduler. If an existing scheduled task is later updated, preserve its purpose,
timing, owner, state, notifications, costs and approvals; use a fresh project
chat for each run and include an explicit actual-result blogworthiness check.
Every completed improvement job records Blogworthiness: PASS/FAIL with evidence,
duplicate check and next action under the standing completion rule.

## Implementation sequence and acceptance

The SI identifiers below are a local crosswalk within U14-L; they do not
renumber R7, B00–B10, P, MG or the 48 canonical tool stages.

| Slice | Existing owners | Deliverable and exit evidence |
| --- | --- | --- |
| SI00 | U01/U08/U14, B01/B06 | Join normal task/step outcomes, feedback and improvement hypotheses to existing run/artifact IDs; prove idempotent restart, uncertain outcomes and no collector recursion. |
| SI01 | U09/U11, R7.2/R7.6 | Normalize two frequently used research workflows/skills with stable step IDs and independent contracts; semantic/permission parity and imported-source lineage verified. |
| SI02 | U09/U10, R3/R4/R7.6 | Exact model prompt/context profiles consume admitted scoped lessons; prove tokenizer bounds, counterevidence, privacy, deletion and correction propagation. |
| SI03 | U07/U14, R7.3, B06/B09 | Benchmark the step/model/profile matrix through normal jobs; saved failures, protected fresh cases, no answer leakage and full budget accounting. |
| SI04 | U07/U08/U13/U14, R7.4 | Inspectable per-skill/per-step preferred and fallback projection; unknown/insufficient cells visible, independent checks, exact deployment identity and reason recorded. |
| SI05 | U08/U10/U14, R7.5/R7.6 | Existing promotion/shadow/canary/rollback joins memory and routing revisions atomically; stale grants, source changes, delayed defects and restart cannot silently activate an invalid candidate. |
| SI06 | U08/U10/U14, P125/B10 | Demonstrate two-task learning and repeated normal-use drift/correction cycles; no-memory/fixed-route ablations, complete-workflow success and resource benefit measured. |
| SI07 | U11/U13/U14, C/S/B07 | Expand by observed frequency and failure cost to common skills/workflows; retain portability, real pinned package checks, per-step preferences and whole-workflow regression evidence. |

Start SI00/SI01 using the retained research failures and the existing normalized
contracts. SI02/SI03 integrate with the current reasoning/context and qualified
memory slices. SI04/SI05 require their independent routing/admission evidence;
SI06 proves ordinary-use learning before broad SI07 rollout. Keep existing
Syn-dependent deployment holds and actual-host gates separate from source work.

Required acceptance includes two different preferred models in one workflow
when measured evidence supports that choice; the smallest model rejected when
it misses the floor; a qualified fallback; context overflow; invalid/poisoned
lessons; user correction; deleted sources; stale quantization/backend/host;
uncertain execution; resource exhaustion; unchanged baseline/grader; and a full
task that fails despite locally successful steps. Each result names actual
source/runtime state rather than treating a saved plan as installed behavior.

The diagram shows the overall design. The first workbench capture shows the
actual counts and guidance for a second task in the PostgreSQL fixture.
[Recorded synthesis detail](../media/checked-step-history.png).
