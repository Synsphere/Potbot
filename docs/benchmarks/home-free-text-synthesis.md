# Bounded Home free-text synthesis benchmark

`home-free-text-bounded-synthesis-v1` is a new **unexecuted** synthetic benchmark,
not a qualification receipt or a live router grant. It tests the ordinary Home
synthesizer prompt against independent deterministic reference outcomes rather
than the existing receipt-catalogue JSON, checked research, or typed CART task
contracts. It does not qualify arbitrary creative text, actual tool execution,
authentication, the entire reasoning graph, or open-ended prose.

## Frozen scope and cohorts

Use `potbot.evaluation.home_free_text_bench.stage_cases` to generate exact,
reproducible cohorts. The four balanced families cover arithmetic, label/text
selection, logical constraints and evidence-status reconciliation. All tasks
forbid new tool calls; evidence fixtures are synthetic observations, never live
account data. Each controller-shaped branch contains the normal hypothesis,
revision, investigation and critique data, and uses the actual branch ranker.
Evidence projection is identical to the live role; failed, missing and
indeterminate findings cannot become verified claims. Complex evidence cases
include conflicting valid observations, invalid receipts and competing
unverified claims. The answer is one natural-language sentence in one of
several prespecified valid forms; no fuzzy scoring or answer-aware output
repair is used. The deliberately bounded language grader can reject legitimate
paraphrases outside the frozen forms, so the measured scope must retain that
limitation.

| Actual routing tier | Development | Screen | Qualification holdout | Wilson lower bound target |
| --- | ---: | ---: | ---: | ---: |
| Standard (medium) | 12 | 12 | 110 | 95% |
| Complex (difficult) | 12 | 12 | 53 | 90% |
| Simple (easy) | Unreachable | Unreachable | Unreachable | Not evaluated |

A separate easy-intent diagnostic (12 development, 12 screen, 563 holdout)
uses uncomplicated original user requests which all classify as **simple**
individually, but actually route as **standard** after the mandatory synthesis
scope and controller context are serialized. It is never treated as a simple
qualification or pooled into standard results.

The present runtime `difficulty(task + "\n" + json.dumps(projected_context,
ensure_ascii=False, sort_keys=True))` is sensitive to fixed scaffolding rather
than semantic task complexity. Even an empty branch list with mandatory scope
boilerplate classifies at least standard. Changing the router to score
semantic complexity more accurately is separate development; these cohorts
must be regenerated and requalified after such a change, not relabelled.

The split namespaces are disjoint in prompt content, case IDs and synthetic
source receipts; references never enter model packets. Use development to
tune and screen to select, then freeze the model/configuration and run holdout
once. Do not tune against holdout examples or pool cohorts. Because the
deterministic generator is public, this provides frozen disjoint tests, not
secret third-party evaluation.

## Model-specific plan and readback

`HomeFreeTextCase.packet("ollama/<exact-model>")` calls the same
`compile_reasoning_prompt(role="synthesizer")` and controller projection as
live Home. `local_manifest(...)` produces a **declared**, no-dispatch plan with
an exact Ollama manifest hash, pinned `LocalGenerationProfile`, source revision
and implementation hashes, sampling options, packet identity for each case,
and max output computed from the actual local text context guard and node
allowance. A nonpositive per-case output bound means that request cannot be
dispatched under the declared settings. Do not enlarge the context or silently
change the profile to make that request fit.

The next step is to bind a measured runner to the actual plan, independently
verify the local manifest, runtime/model versions, adapter and generation
profile, retain raw text/finish/usage and per-case packet and configuration
receipts, and regrade them independently. The current module intentionally
does not dispatch, verify installed models, create live credentials, or
promote configurations.

`grade_batch(split=..., level=..., responses={case.id: (raw_text, finish_reason)})`
returns completion, category counts and descriptive Wilson statistics. Unknown
IDs are rejected and missing responses fail. A threshold can be met only by a
complete holdout, with **zero invalid evidence answers** (conservative gate,
including benign representation failures). Diagnostic and development/screen
cohorts can never report threshold met. An observed "length" finish is a failure
even if the visible prefix otherwise matches. The grader is not authority to
promote; the exact plan and independently reviewed runtime receipts are still
required.

Do not borrow this scope from other synthesis evidence or use a high result as
proof of the full Home journey: qualify each mandatory role and continue actual
end-to-end smoke testing separately.
