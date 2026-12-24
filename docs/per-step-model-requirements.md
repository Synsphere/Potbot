# Per-step model requirements

Each model-generating stage in a checked multi-step reasoning plan may declare
an optional model_requirement, independently of other stages:

```json
{"specialization":"planning","difficulty":"easy"}
```
```json
{"specialization":"evaluation","difficulty":"difficult"}
```
```json
{"specialization":"coding","difficulty":"medium"}
```

These are partial stage fields; the rest of the existing stage still needs its
owned policy ID and checked request. Accepted difficulty aliases are easy/simple,
medium/standard, difficult/hard/complex and auto. Omitting the specialization
uses the stage's ordinary specialization; omitting difficulty estimates it from
the stage workload. For explicit requirements, enable specialized_routing.
The selector checks qualification for the resolved cell even when the stage
has a single named model. It intersects independently reviewed alternatives
with the exact specialization and difficulty ranking, blocks when none qualify,
and freezes the requirement in the plan and route report. Requirements do not
override the stage's output contract, approvals, runtime or budget checks.
Different declared tier/role histories do not contaminate one another.

Atomic task graph planners may pass a model_requirements mapping to decompose,
or call set_model_requirement before leaf admission. For example:

```python
graph.decompose(
    "root",
    children,
    model_requirements={
        "review": ModelRequirement("evaluation", "difficult"),
        "patch": ModelRequirement("coding", "medium"),
    },
)
```

The graph resolves the declared or inferred category, retains the field in its
immutable admitted manifest and exposes it to AutomaticRouting.select_atomic.
A deterministic or registered tool leaf cannot request model inference.
Existing native Cog execution remains pinned by its checked binding; no route
requirement alone can replace that binding. Old graphs and plans without these
fields retain their current behavior.

Migration 72 appends support for the optional stage field and exact declared
specialization in the existing guarded reasoning plan, preserving earlier
migration checksums and the execution/receipt fences. Offline regression tests
exercise the selector and generated migration; no live PostgreSQL migration
was executed.
