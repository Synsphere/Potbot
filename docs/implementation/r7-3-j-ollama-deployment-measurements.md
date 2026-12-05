# R7.3-J Ollama deployment measurements

A local role benchmark can now retain Ollama's loaded model size, VRAM figure, active context length and generation timings alongside each objective result. Use the resource figures to compare runs on the same deployment. The audit independently rebuilds these summaries from individual attempts.

```mermaid
flowchart LR
    A[Pinned manifest in Ollama registry] --> B[One completed chat request]
    B --> C[Matching running model and manifest]
    B --> D[Server durations]
    C --> E[Attempt receipt and regraded result]
    D --> E
    E --> F[Role and prompt cohort comparison]
```

*The transport uses the same registry, chat and running-model requests as the frozen benchmark.*

## Run and inspect a comparison

Use the existing `loopback_ollama_v1` target with its exact manifest revision, an explicitly authorized local listener and the usual prompt-disclosure controls. Follow [frozen experiments](r7-3-f-frozen-experiments.md) for preparation, execution and offline regrading. Signed holdouts retain the [independent evaluator's custody](r7-3-i-protected-holdout-admission.md).

`comparison.html` shows each cohort's medians and coverage. In `report.json`, the optional `ollama_deployment` field in a result contains one sample. The corresponding summary groups results by model revision, role, split and prompt variant. `audit-experiment` rebuilds this summary without a model call and checks it against the supplied summary when present. `compare-atomic` includes the same descriptive statistics next to each holdout comparison arm with retained samples.

Ollama reports model bytes, VRAM bytes and loaded context in its running-model response. Its chat response supplies durations in nanoseconds. [Running models](https://docs.ollama.com/api/ps) Â· [Chat response](https://docs.ollama.com/api/chat)

Potbot retains explicit zero VRAM or duration values. Unavailable or malformed optional measurements stay unknown. Earlier reports can still be audited without a resource sample. Preserve the completed and planned counts when comparing cohorts with different measurement coverage.

This evidence covers server-reported samples after completion. The frozen prompts and sampler controls determine the benchmark inputs. [R7.3-K process memory evidence](r7-3-k-ollama-process-memory.md) adds a frozen OS observation for the matched model runner. Cold or warm residency before dispatch, device-wide memory peaks, loaded weight attestation and independently qualified routing each require their own evidence.
