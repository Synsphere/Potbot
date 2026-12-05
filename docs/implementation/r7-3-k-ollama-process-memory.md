# R7.3-K Process memory evidence for specialist and reviewer benchmarks

Freeze process observation with the same experiment that fixes model revisions, task inputs and prompt variants. The normal runner observes a single local Ollama model process and retains its OS-reported lifetime peak alongside the result. Specialist comparisons and reviewer calibration use the same retained samples and coverage counts.

```mermaid
flowchart LR
    A[Frozen Ollama experiment] --> B[Observe local listener identity]
    B --> C[One generation and checked resident manifest]
    C --> D[Match live runner to manifest weight layer]
    D --> E[Quality and process memory receipt]
    E --> F[Offline specialist or reviewer comparison]
```

## Run a measured experiment

Use explicit `http://127.0.0.1:<port>/api` targets on the evaluator's host. Keep the selected model as the only resident runner while collecting process evidence. The scope supports native Ollama and deterministic references in the same matrix. On Linux use the usual `ss` and `ps` utilities with permission to read the listener and its child in procfs. On Windows the evaluator needs access to the local listening process and its child through the system process APIs.

```sh
python -m scripts.benchmark_agentic_models prepare-experiment \
  --suite suite.json --models models.json --variants generic \
  --measure-ollama-process-memory --output experiment.json

python -m scripts.benchmark_agentic_models run \
  --suite suite.json --models models.json --variants generic \
  --experiment-plan experiment.json --output-dir runs \
  --confirm-prompt-disclosure --store-text
```

The frozen plan carries the observation mode into preflight, execution and regrading. Continue to use the [protected holdout's separate custody](r7-3-i-protected-holdout-admission.md) for confidential cases and [reviewer calibration](r7-3-c-reviewer-calibration.md) to run both answer orders. Where retained process evidence identifies a shared weight layer, calibration refuses to count the same weights as an independent reviewer under a different manifest. Matching declared manifest pins also prevent aliases before dispatch.

## Interpret the peak in context

The sampler checks that the selected model's manifest is still resident and that the same loopback listener has one direct model runner. The runner's model path must agree with the model layer in the pinned manifest. Reports carry opaque process identities and the layer digest. Each method reports its sample count, distinct runner count and largest observed lifetime peak.

Windows reports the peak working set in bytes. Linux reports the kernel's `VmHWM` estimate converted from KiB. A reused runner can include memory from earlier work. These observations complement the server's loaded size and VRAM declaration. Device-wide peaks and weight attestation have separate evidence requirements. [Windows peak working set](https://learn.microsoft.com/en-us/dotnet/api/system.diagnostics.process.peakworkingset64) Â· [Linux process counters](https://docs.kernel.org/6.6/filesystems/proc.html)

An unavailable process, mismatched manifest or ambiguous runner leaves memory unknown and preserves the original quality outcome. Frozen audits report process coverage against planned attempts. The comparison remains advisory alongside the independent gold and deployment gates.

For a signed comparison of independent specialist and reviewer runs with device-wide evidence, use the [protected deployment assessment](r7-3-l-protected-deployment-assessment.md).

## Example on the Windows CPU listener

In two public JSON fixtures, the Qwen2.5 Coder 1.5B specialist peaked at 1,134.18 MiB and failed both checks. The deterministic reference passed both. The Qwen3.5 0.8B reviewer ran both orientations of each comparison, peaked at 1,766.31 MiB, and made two wrong-answer approvals across four verdicts.

![Rendered Potbot reviewer report showing four observations and a 1,766.31 MiB runner lifetime peak](media/r7-3-k-reviewer-process-report.png)

*Actual report from this public fixture run. The last column includes the observation method and coverage. Answer-order calibration counts each source task once.*
