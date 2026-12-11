# Research procedures for smaller local models

These optional development profiles reuse the installed native runtime, W01/W02
public source worlds, native probe and independent grader. They change the
model-facing procedure. Historical results retain their original source identity.

![Research discovery, evidence and verification](../implementation/media/research-benchmark-flow.svg)

*Design illustration, not evidence of measured model improvement. Actual comparison
reports must include a measured chart and retain the underlying model responses.*

| Profile | Model output ceiling | Procedure |
| --- | ---: | --- |
| `original` | 512 by default | Original model-selected research loop, unchanged |
| `contracts-512` | 512 | Explicit field contracts, constrained JSON, incremental findings and visible progress |
| `contracts-1024` | 1024 | Same contract procedure; isolates the larger output allowance |
| `staged-512` | 512 | First staged pilot: controller reads requirements and records the procedure; model discovers and assesses; controller saves and reopens |
| `staged-512-v2` | 512 | Refined staged procedure: inspect unread discoveries first, align citation validation, one field repair, explicit required-probe fallback |
| `evidence-512-v3` | 512 | Typed values, quote extraction before decisions, source-backed canonical IDs and controller-computed counts |

Set `workflow_profiles` and `max_output_tokens_per_request` in a fresh native
campaign plan. Profiles must be unique supported names. The runtime ceiling must
cover the selected profiles; the request still uses each profile's exact ceiling.
A six-model, two-workflow, two-interface matrix has 24 cells per procedure.
The retained development comparison contains 24 originals plus 96 new cells
across the four optional profiles; it preserves the first staged pilot separately.
Use the same pinned weights, quantization, seed, temperature, worlds and grading
for the historical comparison. Do not combine different procedure identities into
one raw/guided pair or quietly replace an original result.

## Contracts and corrections

Each generation receives a JSON Schema and the current inspected evidence and
progress. A response contains one operation and its arguments; there is no
simultaneous first-response plan field. `plan_research` remains a distinct action.
Report identifiers are separate named fields: `sqlite_fts5/probe` is spelled
`subject=sqlite_fts5`, `criterion=probe`. Vocabulary is specific to the task.

Only discovered source IDs are available for inspection; only inspected source
IDs may be cited. One finding is validated and merged per reconciliation call.
A failed validation preserves earlier findings. Errors identify the field and
correction. One format correction is permitted; unchanged failed actions cannot
loop indefinitely. Native truncation remains a failed response, with the original
response and token usage retained. An uncertain transport exception instead
retains an interruption, never a scored result or an automatic retry.

## Staged procedure and ownership

```mermaid
flowchart LR
  A[Controller reads requirements] --> B[Model searches and inspects]
  B --> C[Model identifies canonical entities]
  C --> D[Model assesses one field]
  D -->|more fields| D
  D --> E[Model states outcome and limitations]
  E --> F[Controller saves and reopens]
  F --> G[Unchanged independent grader]
```

In v1/v2 the model chooses queries, which available source to read, canonical entities,
values, citations and outcome. In `staged-512-v2`, discovery starts with search and
requires inspection of discovered unread sources before more search or field review.
Already read sources are excluded from the inspection choice. If W01 reaches field
review without a probe, the controller executes the named authorised SQLite probe
once, unless the probe is already unavailable. This is labelled controller assistance;
a failed or unavailable probe cannot satisfy the unchanged grader. The controller supplies field names from the public
report contract, never trusted expected values, source requirements or gold entity
lists. It labels every controller-initiated call. Discovery is bounded to sixteen
model-selected tool calls; a repeated unchanged action advances to finding review.
The refined profile requires at least one inspected citation for each finding,
including evidence for an unknown, matching the recorder's existing contract. It
allows one correction after a definite field-validation error, then stops with an
explicit failure. The first pilot's permissive empty-citation schema and results
remain preserved; do not silently reinterpret them as the refined procedure.

Each episode retains the forty-tool, forty-one-request and 900-second between-turn
bounds. A source-stage stop does not establish adequate source coverage.

Report persistence is procedural evidence. An assisted saved/read report can still
fail because its conclusions, identities, citations or coverage are wrong. Record
controller-assisted completion separately from original autonomous performance.
The same grader can evaluate all profiles, but differing prompt, controller and
storage conditions prevent a causal claim from a single development trial.

## Quote extraction and source-backed counts

`evidence-512-v3` reuses the staged discovery bounds and actual W01 probe rule.
It moves answer descriptions out of value-shaped fields, rejects literal template
values, and validates counts as bounded decimal strings or explicit unknowns. A
worked example uses unrelated archive data; it contains no benchmark answers.

For each noncomputed field the model first selects up to six exact quotations,
each at most 140 characters, from inspected `content` or `scope`. The controller
checks the source identity and literal span before asking for the value. The value
request contains the validated quotations and public constraints. Citation IDs
come from selected quote references. Matching text proves provenance; it does
not prove entailment, source truth or the complete evidence bundle. The original
independent grader still checks values and required/corroborating source coverage.

The registry reads explicit `candidate_id`, `existing_candidate_id` and
`organisation_id` declarations from inspected source text. Explicit alias records
resolve to canonical identities. Conflicts preserve the prior registry and stop
the conflicting ingestion. These declarations never come from trusted checks.
Alternative slots exclude the existing dependency. Organisation membership follows
an inspected directory's declared complete scope; absence or conflicting scopes
does not become a zero count. Transmission counts require an unambiguous bounded
declaration in inspected history. Both count fields are recorded as controller
computations with source citations, separately from model-generated conclusions.

```mermaid
flowchart LR
  A[Inspect sources] --> B[Build source identity registry]
  A --> C[Model selects exact quotations]
  C --> D[Validate quotation provenance]
  D --> E[Model proposes one value]
  B --> F[Code derives bounded counts]
  E --> G[Save and reopen proposed report]
  F --> G
  G --> H[Unchanged independent grader]
```

*Design diagram. It describes controller/model ownership and is not measured
evidence of improvement.*

The new pilot keeps previous results intact and compares v2 against v3 on
`fresh-evidence-2026-11-29/fresh-a` and `fresh-b`. Each has W01/W02 in raw/guided
form. Two installed GGUF configurations give 32 trials; profile order reverses
between variants. Both arms see identical fresh sources, including public identity
and directory-scope declarations. Fresh policy/version conclusions and counts
differ from the earlier worlds. Historical scores are context, not matched fresh
controls. Freeze cases and implementation before inference; retain failures and
do not tune on this pilot's model outputs. Classifications and model-claimed
outcomes remain model proposals; this profile does not add policy decisions or a
production truth verifier.

## Native structured-output admission

Some vLLM versions choose a formatter on the readiness request and refuse to switch
for a later JSON Schema. For the qualified AWQ runtime in this experiment, set
`structured_output_backend: "guidance"` in the native campaign plan. The adapter
passes the explicit backend at server startup; omitting it preserves existing
startup arguments. Do not classify an HTTP 400 before generation as a model-quality
failure or retry an uncertain dispatch. Retain the rejection and use a fresh run
with a pinned corrected plan after verifying owned runtime exit.

## Admission, tests and comparison

Use project-local caches and existing read-only weights where qualified. Check the
actual host backing volume before any native copy, supervise free space throughout,
and release temporary inputs only after verified runtime exit. Checkpoint and resume
any authorised conflicting benchmark without altering its frozen task definition.
Do not download models or change shared WSL/pagefile policies for this experiment.

```bash
python -m pytest -q tests/unit/test_research_evidence.py tests/unit/test_research_evidence_profile.py tests/unit/test_evidence_research.py tests/unit/test_small_model_research.py tests/unit/test_small_model_research_v2.py tests/unit/test_vllm_structured_output_backend.py tests/unit/test_native_research_workflows.py tests/unit/test_research_workflow_runner.py tests/unit/test_workflow_corroboration.py tests/unit/test_research_bench.py
```

Authored controls prove schema enforcement, non-leakage, incremental preservation,
bounded corrections, honest interruption handling and sensitivity to wrong reports.
Their simulated probe receipts are explicitly not actual native execution or model
performance. Native trials must retain runtime qualification, weights before/after,
exact prompts/responses, tool ownership, independent scores and verified shutdown.

A retained comparison reports each model/profile's complete successes, saved and
reopened reports, supported required findings, invalid responses, repetitions,
truncations, native token usage and research time. Keep loading/setup separate.
A larger budget is an ablation, not a silently granted retry. Preserve unrun and
interrupted cells, original results and every protocol deviation. Include an actual
measured chart. No graphical interface is driven by this command/API workflow;
screenshots or a waiting-terminal video add no execution evidence.

## Measured development pilot

![Actual smaller-model research comparison across five procedure profiles](media/small-model-research-comparison-2026-11-29.png)

*Actual retained observations from 29 November 2026: 24 original cells and 96 new
cells on six installed configurations. Staged profiles include controller assistance;
these are development worlds and one trial per cell, so this is descriptive evidence.
Report readback and supported findings are separate measures.*

[Public-safe aggregate measurements](../../examples/research-benchmark/small-model-observations-2026-11-29.json)
retain each model's pinned weights and procedure-specific observations. Detailed
responses and local process/storage receipts remain in the private experiment pack.


## Fresh evidence-profile comparison

![Actual paired fresh-case evidence-profile results](media/evidence-v3-research-comparison-2026-11-29.png)

*Actual 32-trial development pilot: two installed models, two W01/W02 variants,
raw/guided interfaces, fixed grading, reversed procedure order between variants.*

Fresh v2/v3 mean supported required findings were **15.69% / 16.32%**; both
had **0/16 verified complete successes**. V3 removed 12 saved literal placeholders
and all 13 unexpected findings, and code-derived count support rose from 4/16
to 16/16. Non-count support fell from 11/84 to 3/84. Input tokens rose 60.2%
and research time 28.0%. Quote copying produced 76 rejected operations. Keep
this complete procedure experimental; the count gain is controller assistance.

[Public-safe aggregate results](../../examples/research-benchmark/evidence-v3-observations-2026-11-29.json)
retain the per-model results and historical matching-model subset. Historical
fixtures differ, so only fresh v2/v3 cells are paired. This does not qualify
production research or establish a general model ranking.

The [embedded normal-use improvement plan](../implementation/u14-embedded-workflow-improvement.md)
connects these failure analyses to the existing reasoning, admitted memory,
prompt/context, workflow/skill and per-step model-preference workstreams.
Its continuous runtime integration is planned and separately evidence-gated.
