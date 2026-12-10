# R7.3-N Protected evaluation of production workflow prompts

A protected specialist study can freeze `qwen_workflow_v1`, the same compact packet and native CPU request used for checked research steps. Its frozen blind review uses `qwen_workflow_review_v1` with the same CPU request builder and an application-owned schema that admits only an A or B choice. Each source comparison contributes two anonymous tasks with the answers exchanged.

```mermaid
flowchart LR
    A[Freeze checked research tasks] --> B[Independent concrete gold answers]
    B --> C[Signed specialist plan and native calls]
    C --> D[Exact pass and fail answer pairs]
    D --> E[Native reviewer in both orders]
    E --> F[Offline audit]
    G[Independent signed high-water capture] --> F
    F --> H[Hold or eligible for operator review]
```

The suite supplies the typed facts and uses `expected: null` for computed labels. The gold reviewer supplies a concrete answer object that passes the existing fact oracle. For a minimum-cost tie, an independently selected eligible optimum is valid. The protocol detects reused facts even when task wording, observation order or candidate-record order changes.

[R7.3-O prepared facts](r7-3-o-prepared-workflow-facts.md) adds a separately versioned development comparison for the same checked synthesis workflow.

## Prepare the signed study

Use the existing [protected deployment assessment](r7-3-l-protected-deployment-assessment.md), with a development-only suite and exact current Ollama manifests. Use synthesis cases with the `verify_workflow_output` atomic kind and the `checked_facts_v1` grader.

- Freeze one specialist variant with `--variants qwen_workflow_v1`. Include the qualification policy when preparing the holdout protocol so the reviewer signs both the specialist limits and reviewer design.
- Build the blind suite with `--variants qwen_workflow_v1 --source-variant qwen_workflow_v1`. Keep both outputs and the exact order ledger under evaluator custody.
- Freeze and run the review with `--variants qwen_workflow_review_v1`. Use the released reviewer manifest, repeat count, shuffle seed, execution order and process measurement mode.
- Attach separately signed high-water measurements that cover both execution windows. The assessor checks the exact study, measured scope and runtime, then applies the predeclared quality and resource limits.

## Verified results

| Check | Result |
| --- | --- |
| Signed fixture under the non-root evaluator | 12 paired specialist cases and 24 reviewer verdicts passed the fixture oracle. A matching signed device fixture let the audit exercise the operator-review result. |
| Installed Qwen3.5 2B on four public workflow pairs | 8 of 8 replies matched the choice schema. Six of eight verdicts were correct. Two of four pairs were correct in both orders. |
| Installed reviewer process memory | The Windows runner supplied all eight lifetime peak readings. Its largest peak working set was 2.86 GiB. |
| Prior signed deployment study | All 52 retained calls regraded under evaluator custody. The resulting assessment matched the earlier one byte for byte and remains held. |

![Public reviewer calibration and the hold decision from the prior signed study](media/r7-3-n-protected-workflow-review.png)

*Rendered from the public calibration and the offline re-audit. The figure presents the CLI results and the saved measurement bases.*

The retained specialist phase sampled 31.13 GiB of host RAM against a 29 GiB limit and sampled 6.75 GiB of GPU VRAM. Both phases used sampled device maxima, so attributable high-water readings are still required. Arrange the observer's capture before loading the models so both signed windows cover the full runs. [Linux cgroup memory counters](https://docs.kernel.org/admin-guide/cgroup-v2.html) Â· [NVIDIA WDDM trace coverage](https://docs.nvidia.com/nsight-systems/AnalysisGuide/)
