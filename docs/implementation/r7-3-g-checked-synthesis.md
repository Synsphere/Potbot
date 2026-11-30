# Comparing the checked synthesis prompts

When a research step has a count or a minimum-cost decision, Potbot can test the
prompt on the same model and the same facts with and without its verification
cue. The existing experiment runner freezes both prompts. The ordinary synthesis
grader independently recomputes each answer from those facts.

## Use a case from an ordinary task

A graded synthesis now includes a `benchmark_case` reference in its normal
controller status, whether the answer passed or failed. The reference contains
a content-based case ID, its development split and the factual verdict. An
interrupted, ungraded or older run without a retained verdict supplies no case.

The owner can read the case using the operator API at
`GET /v1/ui/checked-reasoning/{run_id}/benchmark-case` or save it with PowerShell 7.

```powershell
potbot reasoning --workspace $workspaceId --principal $principalId benchmark-case $runId |
    Set-Content -Encoding utf8NoBOM private-case.json
```

The resulting one-case suite contains the typed observations and a standard
task instruction. Source documents, the original task wording, hypotheses,
critiques, operator notes, model replies and verdict stay outside the replay.
The typed observations can themselves be private. Reading the case makes no
model call. Identical facts have the same case ID across runs.

## Run a paired comparison

Use a configured local OpenAI-compatible endpoint with JSON Schema support.
The target file declares the exact deployment revision, local URL, synthesis
role and token limit. For example, an entry in the target file's `models` array
can declare `"backend": "loopback_openai"`, `"roles": ["synthesis"]` and
`"base_url": "http://127.0.0.1:11434/v1"` alongside its ID, model and revision.
The runner requires the identified model and a finished
response. Both arms request the same application-owned schema, temperature zero
and seed 42. A caller-declared revision alone cannot attest the loaded weights.

These PowerShell commands use the included development cases. Replace the suite
path with a private exported suite to replay an ordinary task.

```powershell
$suite = 'examples/agentic-benchmark/checked-research-development.json'
$targets = 'private-models.json'
$matrix = @('--suite', $suite, '--models', $targets, '--variants', 'checked_baseline,checked_feedback',
            '--repeat', '1', '--shuffle-seed', '20261130', '--execution-order', 'model_blocks_v1')
python -m scripts.benchmark_agentic_models prepare-experiment @matrix --output experiment.json
python -m scripts.benchmark_agentic_models run @matrix --experiment-plan experiment.json --output-dir trials --store-text --confirm-prompt-disclosure
# Use the report path printed by the completed run.
python -m scripts.benchmark_agentic_models audit-experiment --suite $suite --models $targets --experiment-plan experiment.json --results $reportPath --output audit.json
```

The audit rebuilds both prompts, verifies each retained output hash and regrades
its literal reply. It pairs by case, model and trial. It reports gains, losses,
unchanged pairs and unresolved pairs for each check kind and dataset split.
Repeat attempts have their own denominator. Only fully measured pairs contribute
to the paired difference. Cost remains unknown when the backend supplies no bill.

## First measured pilot, 30 November 2026

![Case-level grades for both models and prompts. Each passed only the tied eligible offer.](../media/checked-synthesis-pilot.svg)

*Observed grades from 16 local generations using Ollama 0.40.17 on an RTX 4060 Ti.
The chart uses the retained outputs from the four authored development cases.*

| Installed model | Original prompt | With verification cue | Wins / regressions |
| --- | ---: | ---: | ---: |
| SmolLM2 360M | 1/4 | 1/4 | 0 / 0 |
| Qwen2.5-Coder 1.5B | 1/4 | 1/4 | 0 / 0 |

Both models accepted a capacity of 47 where the task required at least 48. On
the tied offer, each selected a different eligible record and the grader
accepted both. Every count answer failed the factual check, including several
well-formed JSON objects. The cue used 3,419 input tokens across eight calls
versus 3,095 for the original. The first call for each model included loading,
so the recorded elapsed times do not establish a latency advantage.

The preceding PostgreSQL tests established that a prior verified failure
changed the next prompt. This pilot measured what the change did to answers.
The earlier full-workflow experiment found 16/16 supported count fields when
the controller computed counts, up from 4/16 with its predecessor. Those
workflow fields and the exact step answers in this pilot have different
denominators. The next comparison should let the controller perform exact
aggregation and filtering, then test a smaller model on the research judgments
that still require interpretation. Neither prompt earned a routing change.

[Fresh case definitions](../../examples/agentic-benchmark/checked-research-development.json) Â·
[Frozen experiment procedure](r7-3-f-frozen-experiments.md) Â·
[Ordinary stage feedback](r7-4-l-stage-guidance.md)
