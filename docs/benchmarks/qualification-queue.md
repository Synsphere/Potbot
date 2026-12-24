# Advance the qualification gap queue

Use the offline catalogue coverage matrix to identify the missing
role/difficulty cells. `potbot qualification-queue` prepares exact candidate
plans for the existing adapter and independent joining-model benchmarks,
in this order: extraction, tool selection, evaluation, adjudication,
reasoning, coding, classification, research, planning, steering. Uncovered
cells take precedence over additional candidates for covered cells; lighter
model tiers are tried first within a cell. Existing offline passes remain
recorded even when there is no installed candidate.

The roster is a bounded JSON document containing explicit benchmark target
identities and desired contracts. For an example shape (replace the endpoint,
revision and model with the operator's actual pinned deployment):

```json
{
  "schema": "potbot-qualification-queue-v1",
  "trials": [
    {
      "target": {
        "id": "candidate",
        "model": "qwen3.5:2b",
        "backend": "loopback_openai",
        "base_url": "http://127.0.0.1:8771/v1",
        "revision": "exact-runtime-revision",
        "roles": ["synthesis", "judge"],
        "tier": "small"
      },
      "role": "extraction",
      "difficulty": "simple",
      "io_profile": "qwen35-native-chat-v1",
      "fixture": "document_extraction"
    }
  ]
}
```

List raw and adapted profiles as distinct trials for deliberate matched
experiments. For adjudication, set role to `adjudication`, width to 2–10 and
optionally `join_profile`. The planner uses the independent adjudicator fixture
rather than a general answer or two-model consensus score.

```
potbot qualification-queue --roster trials.json --output qualification-runs
potbot qualification-queue --roster trials.json --output qualification-runs --run-next --confirm-inference --max-new-cases 12
```

The first invocation emits plans and reports unplanned gaps without inference.
The second starts at most one bounded batch using the existing free-policy,
resource and receipt checks. Repeated invocations reconstruct the screen score
from its journal and exact manifest; an editable report cannot advance a failed
screen. Complete, disjoint screens must pass the declared proportion before a
separate qualification horizon is prepared. The same execution pin must be
retained. Full qualification stops when the fixed confidence threshold is
mathematically unattainable after at least 24 responses. Active or unresolved
jobs prevent further dispatch onto that lane. The queue never replays an
ambiguous request, grants provider access or automatically installs a model.

A passing probe is marked for scoped qualification review, not live routing.
Native classifiers/retrievers/extractors and stateful workflow/receipt tests
need their own exact specialist contracts; the queue exposes unplanned cells
rather than filling them with unsuitable generic benchmarks.

Local batches additionally require a configurable available-RAM admission check
(default 8192 MiB; specify the stricter model/host requirement with
`--min-available-ram-mib`). This is a batch-level guard in addition to,
not a replacement for, the runner's own per-case and GPU guards. Use an owned,
idle benchmark endpoint and retain deployment-specific CPU/GPU controls.

For a native Ollama target, set a trial's `"device": "cpu"` explicitly when
the benchmark must not consume GPU resources. The queue then uses the separately
versioned explicit CPU transport: every call requests zero GPU layers and two
CPU threads and checks exact model residency with zero VRAM before and after
generation. Foreign or GPU residency fails closed; an uncertain request is held.
The device selection and transport profile pin distinguish these trials from
the original automatic-device benchmark. Omitted device remains `"auto"` for
backwards compatibility; do not use it when reserving GPU memory for another job.

A completed independently regraded passing qualification now produces
`offline-qualification.json` within the trial's immutable evidence folder.
The queue reports the exact scoped offline qualification immediately even
if no live installation is available. The receipt binds both screen and
qualification manifests/journals, model artifact or explicitly declared runtime,
I/O profile, device, execution pin, fixed horizon and recomputed confidence.
Use `potbot offline-qualifications --catalogue <receipt>` to inspect it.
A declared remote runtime is not represented as a verified weight hash.
No receipt is produced for held, partial, failed or mathematically unattainable
runs. Existing receipts cannot silently be rewritten when evidence changes.
Live provider grants, runtime identity and production workload checks are still
separate.
