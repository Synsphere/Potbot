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
denominators. The source-judgment comparison below follows up on those failures.
Neither checked prompt earned a routing change.

[Fresh case definitions](../../examples/agentic-benchmark/checked-research-development.json) Â·
[Frozen experiment procedure](r7-3-f-frozen-experiments.md) Â·
[Ordinary stage feedback](r7-4-l-stage-guidance.md)

## Controller-prepared research evidence

For a source judgment, supply the observations in the normal reasoning plan's
`evidence` list. The compiler recognizes the following record. Keep literal
excerpts and their source identities in adjacent evidence records.

```json
[
  {"schema":"potbot-research-facts/v1","facts":{"kind":"counts","labels":["listed","held"],"values":["listed","listed"]}},
  {"id":"A","quote":"The listing still requires confirmation."}
]
```

The worker receives counts of two listed and zero held alongside the original
quote. For `minimum_cost`, supply `minimum_capacity` and records with `id`,
`capacity` and `cost`. The worker sees all eligible rows and every cheapest
eligible ID. An empty eligible set yields two empty lists. Missing or invalid
observations fail validation. Potbot checks input and rendered size, and retains
the raw records in the normal route's compilation binding. Use this projection
for questions about eligible offers. A task that needs individual rejected
rows can still carry those rows as literal evidence.

On the four numerical cases from the preceding pilot, all four controller
projections passed the original factual grader. Both tied offers passed when
checked separately. Each small model had passed one of those four cases with
either prompt.

### Fresh source judgments, 30 November 2026

![Verdict and citation correctness for each of four cases across the two models and both evidence presentations. Qwen gained one correct citation on the export case.](../media/research-source-judgments.svg)

*Each cell shows which parts of one actual response matched the frozen answer.
The recording case required an insufficient-evidence verdict and no citation.*

| Installed model | Raw evidence, full passes | Prepared evidence, full passes | Correct verdicts, raw / prepared | Correct citations, raw / prepared |
| --- | ---: | ---: | ---: | ---: |
| SmolLM2 360M | 0/4 | 0/4 | 2/4 · 2/4 | 1/4 · 1/4 |
| Qwen2.5-Coder 1.5B | 1/4 | 2/4 | 2/4 · 2/4 | 1/4 · 2/4 |

Qwen gave the same verdict on offline exports both times. The raw prompt led it
to cite a statement about an undersized offer. With prepared evidence it cited
Teal, one of the two cheapest eligible offers. Both models missed the recording
case with either presentation. Evidence that a performance took place left its
recording-release status unknown.

The comparison used four authored development cases, one repeat, 16 generations
and one low-priority CPU core. The local llama.cpp servers loaded the installed
GGUF files. Within each pair the task, source excerpts, instruction, schema,
temperature, seed and target were identical. The existing JSON subset payload
grader required the verdict and source ID to match together. Across eight
answers per arm, input fell from 2,903 to 2,808 tokens. These measurements cover
individual steps. The earlier GPU pilot tested numerical answers and used a
different inference runtime. Model preference and whole-workflow qualification
remain open.

Use the existing `prepare-experiment`, `run` and `audit-experiment` commands
above with the source-judgment suite and the two variants
`research_raw,research_prepared`. The audit's `paired_research_context` groups
complete pairs by target, split and fact kind. Each arm includes full passes,
separate `field_passes` for the verdict and citation, and the measured tokens.
Incomplete pairs have their own denominator. Reference answers stay outside
the compiled prompt and decoder schema.
[Source-judgment cases](../../examples/agentic-benchmark/research-source-judgments.json).
