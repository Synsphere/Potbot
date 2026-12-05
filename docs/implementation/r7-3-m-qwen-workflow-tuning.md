# R7.3-M Qwen workflow tuning

Potbot's normal Ollama policy uses a compact task and data packet for `qwen2.5-coder:1.5b`, `qwen3.5:0.8b`, and `qwen3.5:2b`. The packet keeps the frozen task, source text, constraints, and context. The role compiler supplies the system instruction. Structured steps use their existing application-owned JSON Schema and independent answer check.

The workflow benchmark uses the same CPU generation payload builder and completion validation as the service. The default generation uses the native chat template, `think: false`, temperature 0, seed 0, an 8192-token context, and one CPU thread. Admitted requests can specify explicit sampling settings. The benchmark's wrapped control and production-layout arm share the same output limit and native schema. The request receipts retain the exact dispatched prompt, and earlier receipts can still be read through their original request identity. [Ollama thinking controls](https://docs.ollama.com/capabilities/thinking), [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs).

## What worked on the installed models

| Model | Atomic diagnostic | Checked research, original â†’ compact | Observed input tokens, original â†’ compact |
| --- | --- | --- | --- |
| `qwen2.5-coder:1.5b` | 0/12 â†’ 7/12 strict JSON | 0/4 â†’ 3/4 | 1,452 â†’ 1,349 |
| `qwen3.5:0.8b` | 1/12 â†’ 3/12 strict JSON | 0/4 â†’ 1/4 | 1,504 â†’ 1,409 |
| `qwen3.5:2b` | 0/6 â†’ 3/6 both orders | 0/4 â†’ 1/4 | 1,504 â†’ 1,409 |

All checked research cases used the existing fact grader. The four cases covered exact counts and minimum-cost selection with a capacity constraint. The three models each also completed a cold call via the ordinary CPU provider. Each cold call's generation payload matched the corresponding frozen workflow benchmark payload.

![Paired accuracy by model for the atomic diagnostics and checked research](media/r7-3-m-qwen-workflow-tuning.png)

*The figure draws from the saved benchmark results. The comparison is static because the work runs through a command-line API and the retained payload digests establish request parity.*

The Coder's diagnostic combines a short direct instruction with the native classifier schema. Qwen3.5 0.8B's diagnostic uses direct input and short examples. The 2B reviewer compares the source and anonymous answers with one example for each choice position. Review accuracy counts a pair only when both presentations are correct. The model authors document native templates and explicit thinking controls, and recommend non-thinking use for these small Qwen3.5 models. [Qwen2.5-Coder model card](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct#quickstart), [Qwen3.5 0.8B model card](https://huggingface.co/Qwen/Qwen3.5-0.8B#best-practices), [Qwen3.5 2B model card](https://huggingface.co/Qwen/Qwen3.5-2B#best-practices).

A separate single-seed run applied the Qwen3.5 authors' non-thinking text sampling settings to the same diagnostic prompts. The 0.8B model stayed at 3/12. The 2B model fell from 3/6 to 2/6 correct in both orders. Potbot uses the deterministic default for these checked requests.

## Benchmark the production layout

Use an independently graded checked synthesis suite with `verify_workflow_output` as the atomic kind. Pin each native Ollama target by its installed manifest and choose the output cap used by the workflow being measured. `qwen_workflow_v1` runs the production layout. Pair it with `qwen_workflow_wrapped_v1` to measure the effect of layout under the same controls.

```sh
python -m scripts.benchmark_agentic_models prepare-experiment \
  --suite suite.json --models models.json \
  --variants qwen_workflow_wrapped_v1,qwen_workflow_v1 --output plan.json

python -m scripts.benchmark_agentic_models run \
  --suite suite.json --models models.json \
  --variants qwen_workflow_wrapped_v1,qwen_workflow_v1 --experiment-plan plan.json \
  --confirm-prompt-disclosure --store-text --output-dir runs

python -m scripts.benchmark_agentic_models audit-experiment \
  --suite suite.json --models models.json \
  --experiment-plan plan.json --results runs/RUN_ID/report.json --output audit.json
```

The narrow `qwen_atomic_v1` diagnostic remains available for strict JSON classification and its blind review. Normal workflows use a deterministic parser for mechanical JSON validation. Accuracy from both comparisons is development evidence. Deployment assessment uses a separate [signed holdout and device study](r7-3-l-protected-deployment-assessment.md).
