# R7.3-O Prepared facts for checked workflows

Potbot's checked synthesis can prepare an answer from typed evidence before asking a model to format the response. It tallies every declared label, including zeros, or selects a minimum-cost record that meets the capacity threshold. Equal-cost records use a stable record ID order for preparation. The existing independent verifier scores the model's literal reply against the original facts and accepts a correct tied record.

![Correct answers and input tokens for the original and prepared profiles on Qwen3.5 0.8B and Qwen2.5-Coder 1.5B](media/r7-3-o-prepared-workflow-facts.png)

*Development comparison rendered from the offline audit of 16 live Ollama calls. Each model saw the same four synthetic tasks under both profiles. The counts measure the combined workflow with Potbot's deterministic preparation.*

| Model | Original correct | Prepared correct | Original input tokens | Prepared input tokens |
| --- | ---: | ---: | ---: | ---: |
| Qwen3.5 0.8B | 2/4 | 4/4 | 1,614 | 1,144 |
| Qwen2.5-Coder 1.5B | 1/4 | 4/4 | 1,554 | 1,084 |

The four cases covered counts with absent labels, capacity thresholds, a cheaper ineligible record and a lowest-cost tie. Five originally incorrect replies became correct with the prepared profile. Both arms shared the same native CPU request settings, decoding schema, token cap and verifier. The prepared arm consumed 2,228 input tokens across eight calls, compared with 3,168 for the original arm. The temporary listener used the installed Z: weights and was stopped after the comparison.

## Use the prepared profile

A reviewed route can select the following recipe for structured synthesis. The run plan supplies its ordinary `answer_check` and the compiler derives `context.prepared_answer` from it. The task, evidence and operator constraints travel through the standard request compiler. The output schema and result check use the original frozen `answer_check`. Prompt and recipe identity bind the profile to the selected route.

```json
{
  "schema": "potbot-route-prompt-recipe/v1",
  "model": "qwen3.5:0.8b",
  "role": "synthesizer",
  "variant": "model_role_schema_v1",
  "output_contract": "json_object_v1",
  "context_profile": "checked_facts_prepared_v1"
}
```

## Freeze a matching comparison

Freeze `qwen_workflow_v1,qwen_workflow_prepared_v1` on the same `checked_facts_v1` inputs and exact local model manifests. Potbot binds the compiled prompt identities and response-schema digests. The audit reports wins, regressions, unresolved pairs and usage by model and task kind.

```sh
python -m scripts.benchmark_agentic_models prepare-experiment \
  --suite suite.json --models models.json \
  --variants qwen_workflow_v1,qwen_workflow_prepared_v1 \
  --execution-order model_blocks_v1 --shuffle-seed 29 --output experiment.json

python -m scripts.benchmark_agentic_models run \
  --suite suite.json --models models.json \
  --variants qwen_workflow_v1,qwen_workflow_prepared_v1 \
  --execution-order model_blocks_v1 --shuffle-seed 29 --experiment-plan experiment.json \
  --confirm-prompt-disclosure --store-text --output-dir runs

python -m scripts.benchmark_agentic_models audit-experiment \
  --suite suite.json --models models.json --experiment-plan experiment.json \
  --results runs/RUN_ID/report.json --output audit.json
```

This is development evidence for a reviewed recipe candidate. Operator review still depends on an independently signed deployment study with separate reviewer calibration. The previous signed study regraded byte for byte to its original hold with zero new model requests. [Protected workflow assessment](r7-3-n-protected-workflow-review.md)
