# Durable specialist routing

The opt-in specialized automatic routing mode now supports explicit specialization
grants through job specifications, worker output attribution, pinned deployment
and context records, and reviewed model-routing policies. The dashboard lists all
specialization/difficulty cells. Existing reasoning/coding grants and policies are
unchanged.

Checked reasoning now permits an independently reviewed evaluation specialist for
the critic role. Reasoning remains a backward-compatible explicit policy.
Alternative hosted generation routes can differ by provider but must retain the
same task, stage-compatible specialization, identical request limits and original
review/evaluation-plan scope. Individual provider disclosure, budget and checked
dispatch authorization remain mandatory.

With specialized routing enabled, the private operator's checked reasoning API
intersects explicitly supplied hosted stage alternatives with currently qualified,
granted models for the relevant specialization and estimated difficulty. It
freezes the first lightweight-ranked eligible policy and the ordered qualified
shortlist. Missing qualification blocks selection rather than silently selecting
an unqualified model. Selection occurs at plan start; the original checked
execution owner retains its fences. Reports distinguish reviewed-but-unqualified
alternatives. No automatic durable replay after an uncertain invocation or after
a real tool action is introduced by this patch.

Atomic model-task vocabulary is mapped to explicit specialist roles and exposed
through AutomaticRouting.select_atomic; deterministic and registered Cog leaves
do not fall through to model inference. Atomic graph execution remains sealed to
its admitted native Cog bindings. The configuration fingerprint excludes runtime
and device/resource measurements while pinning effective weights, tokenizer,
template, quantization, protocol and model parameters; it does not automatically
transfer qualification or provider grants. Cross-runner output equivalence and
workload/sampling-specific quality receipts remain future work.

Migration 71 replaces only the existing routed reasoning role guard, retaining
the original workflow/task and retry fencing and prior migration checksums.
Offline tests check migration generation but this patch has not been applied to
a live PostgreSQL database.
