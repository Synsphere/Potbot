# Running Potbot research workflows

The research runner executes complete technology-selection and venue-discovery
tasks. A model chooses its queries, follows returned leads, inspects sources,
revises its plan and saves an evidence-backed report. The controller checks the
saved result independently. This entry point reuses Potbot's existing replay
engine and W01/W02 worlds; it adds no second search engine or model server.

![Requirements guide source discovery, inspection and an independently checked recommendation](../implementation/media/research-benchmark-flow.svg)

*Retained generated design illustration. Actual execution evidence consists of
the tool receipts, reports and transcripts described below. This is not a model
performance chart or a browser screenshot.*

## Workflows and research revisions

| Workflow | What the model researches | What the verifier checks |
| --- | --- | --- |
| W01 Technology selection | Project constraints, available capabilities, current APIs, alternatives, costs and licensing | Required supported findings plus an actual successful native compatibility probe |
| W02 Venue discovery | Audience/format fit, current intake, organisation aliases, history and eligibility | Required supported findings, conditional routes and unknowns, saved and reopened report |

The initial packet contains the brief and tools, not the expected answers or the
whole source corpus. Search results expose bounded query-selected leads; only
inspected sources can support findings. These are public development replays,
not live library searches or live venue enquiries.

`plan_research` preserves the original pre-search plan. A later `revise_research`
call records why evidence changed the next steps, the revised steps and IDs of
already inspected sources. It cannot rewrite the initial plan or cite an unread
source. A revision count records activity; it does not automatically establish
that the revision was useful. Its effectiveness remains a separate review.

The runner writes `research-history.json` beside each episode, linking initial
plan, queries, revisions and source digests. The controller/source identity also
enters the task identity used for pairing, so this verifier's results cannot be
paired with a historical run using a different controller.

## Preflight and run

Use an already running, explicitly selected local OpenAI-compatible endpoint.
The runner does not start a service, load weights, download a model or alter
another campaign. Use an existing writable parent and fresh output paths. Replace
`MODEL`, `REVISION` and the example endpoint with the actual intended values.

```bash
python scripts/benchmark_research_workflows.py preflight --model MODEL --revision REVISION --base-url http://127.0.0.1:8080/v1 --output .potbot/research-plan.json
```

Preflight makes no model or provider request. For one model, both workflows and
both interfaces, it reports four episodes, at most forty tool calls per episode
and at most 164 generation requests including terminal responses. Each episode
has a 900-second wall allowance; a model response has a 60-second timeout,
512-token output allowance and 32-KiB input-byte ceiling by default. The input
byte bound is not a claim to measure tokenizer context. Runtime context
qualification remains separate. The wall allowance is checked between turns;
an in-flight call can extend it until that call's transport or probe deadline.

Read the saved plan, including its source/world hashes and resource ceilings.
Copy its `plan_sha256` value into the next command:

```bash
python scripts/benchmark_research_workflows.py run --plan .potbot/research-plan.json --expected-plan-sha256 COPIED_PLAN_SHA256 --output .potbot/research-run-001
```

Changed source, data, model settings or plan identity require a fresh preflight.
The output directory must not already exist. A second model with its own plan
provides the other four episodes of the proposed eight-episode pilot. It does
not inherit the first model's revision or assume the same endpoint still hosts
the same model.

The local endpoint must return one complete text response, the requested model
alias and integer token usage. Wrong aliases, truncated output, malformed native
responses, missing usage and non-success HTTP responses are retained and rejected.
Alias equality and a supplied revision string do not authenticate loaded weights:
the runner records runtime identity as unverified and never qualifies a model.

## Probe and failure handling

W01 uses the existing bounded Bubblewrap/seccomp Python SQLite experiment only
when the model selects `run_probe`. Success requires zero exit status, verified
process exit, no timeout and the native-sandbox receipt. The expected text
`verified` and a citation to a failed probe cannot earn a successful result.
Missing native dependencies return an explicit unavailable observation; they do
not trigger an unrestricted or different-protocol fallback. The real probe
requires its qualified Linux host. W02 needs no native probe.

An uncertain model dispatch stops the batch and retains `interrupted.json`, the
partial episode transcript and any completed episodes. There is no automatic
retry or overwrite-based resume. Inspect those records before deciding on a
fresh attempt. This keeps ambiguous dispatches separate from completed research.

The original broad campaign retains its frozen source and historical results.
This runner's probe requirement and additional revision tool have their own
source/tool identities. Earlier model scores are not silently relabelled or
reused as measurements of this increment.

## Result records and verification

Each episode retains `model-transcript.jsonl`, model-selected tool receipts,
`report.json`, `independent-verification.json`, `research-history.json`,
`result.json` and `cleanup.json`. The parent directory retains the exact plan,
native HTTP response receipts when used, and `summary.json` with A/B pair counts,
separate finding/trace scores and per-episode diagnostics. These records preserve
missing evidence, failed calls and unsupported completion claims.

Authored callbacks are permitted only with the explicit `authored_control`
classification. They cannot be labelled measured model runs. Regression controls
use public expected answers to prove the controller and verifier are sensitive
to wrong answers; their passing scores are not evidence of model research skill.
Positive W01 unit controls use a labelled simulated probe receipt. They do not
establish that the native probe executed on the test host.

```bash
python -m pytest -q tests/unit/test_research_workflow_runner.py tests/unit/test_workflow_corroboration.py tests/unit/test_research_bench.py
```

The dedicated CI definition runs controller checks and a no-network preflight.
Real model trials, live research-provider admission and protected held-out source
worlds have separate acceptance. No new provider/browser capture is included:
this increment uses a command/API replay interface and records its actual
controller behaviour in the receipts. The retained diagram explains that design.

## Installed native model comparisons

The companion `potbot.evaluation.native_research_workflows` adapter runs these
same sessions through the installed sandbox llama.cpp or vLLM runtimes. It
reuses the existing native input stager, tokenizer, model server and replay
driver. Model discovery, read-only storage mounts and the frozen campaign plan
must be prepared and qualified by the owning operator first; the adapter does
not discover arbitrary models or provision a runtime.

```bash
python -m potbot.evaluation.native_research_workflows --plan /owned/research/plan.json --expected-plan-sha256 COPIED_CANONICAL_PLAN_SHA256
```

Its plan pins the complete source snapshot, worlds, installed manifests, weight
hashes and runtime configuration. The controller requires its matching owned
checkpoint of the conflicting campaign before launching a model. Each model's
native staging copy is hashed, sandbox isolation is qualified and shutdown is
verified before the next model starts. This authenticates the measured runtime
and weights separately from model fitness or production qualification.

The native pilot uses an 8192-token context, the same 512-token output and
32-KiB input-byte allowances, forty tools and a 900-second episode allowance
checked between turns. Native tokenizer checks precede generation; its existing
inference transport has a 900-second request deadline. This differs from the
loopback HTTP adapter's 60-second deadline above. Native requests and original
responses, including rejected truncated responses, are retained beside each
model's isolation, loading and shutdown receipts. Readiness generations and
staging time are excluded from workflow timing.

Preserve every completed trial if a controller boundary needs a correction.
Record an explicit unscored stop and use a new frozen plan for unrun cells;
never silently replace a measured or uncertain generation. The shared AWQ
cleanup contract receives the owned output directory even after admission
failure. A retained comparison should include an actual measured chart,
per-trial outcomes, source inspection and probe milestones, missing evidence,
protocol limits and separate loading/research timing. A one-trial development
pilot does not establish a general model ranking or live research performance.

`native_research_inputs` composes the existing pinned input stager with native
runtime preparation. It copies the installed runtime's real files locally and
fetches only the bulk libraries referenced by that runtime. Real files are
hardlinked into the private bulk namespace so relative library/header lookups
remain available; the hardlinks never point back to installed originals.
Local copies and incoming library hashes are checked before a copy marker is
written. Native filesystem controls cover escaped links, corrupt copies and
unverified shutdown. The marker establishes a verified copy, not a qualified
model. The owned temporary runtime cache is released only after verified model
exit, or a confirmed preparation failure before a model was started.

```mermaid
flowchart LR
  A[Installed native runtime] -->|local copy and hash| B[Private runtime]
  C[Referenced bulk libraries] -->|copy and readback hash| D[Private bulk namespace]
  B -->|hardlink local files| D
  B --> E[Native model startup and qualification]
  D --> E
```

*Design diagram. Actual copy counts, hashes, timing, native controls and cache
release receipts belong to the campaign evidence.*

For the installed WSL Triton backend, the sandbox explicitly selects its
already mapped CUDA driver directory with `TRITON_LIBCUDA_PATH`. This avoids
Triton's `/sbin/ldconfig` lookup inside the minimal filesystem without changing
host libraries, privileges or network isolation. A passing CUDA/isolation probe
alone does not establish backend readiness: actual vLLM startup and model
generation must still succeed. Preserve failed admission logs before a fresh,
source-pinned qualification attempt.

### Host storage admission

Native research plans must include `host_storage_capacity`, with the actual
host backing volume's `free_space_path`, a positive `reserve_bytes` and a
`runtime_cache_bytes` budget for vLLM. For a C-backed WSL disk, use `/mnt/c`
for that capacity check. The virtual ext4 disk can report hundreds of gigabytes
free while Windows C: is almost full; its virtual capacity is insufficient
admission evidence.

Before copying weights or a runtime, the stager retains the host free space,
model bytes, runtime budget, reserve and admission decision. Missing capacity
configuration or insufficient host space stops staging before the copy. This
is a pre-staging guard; it does not reserve space against unrelated processes
or prove that the model's RAM and GPU requirements fit.

A host resource interruption remains unscored, with the native request intent,
any received response and failure, fixture cleanup and model shutdown retained.
Preserve completed cells and identify unrun cells explicitly. Do not retry an
uncertain generation automatically or turn an infrastructure interruption into
a model research failure.

```mermaid
flowchart LR
  A[Actual host volume free space] --> B{Model copy + runtime budget + reserve fit?}
  B -->|yes| C[Retain admission receipt, then stage]
  B -->|no| D[Retain capacity hold before model launch]
  E[Virtual ext4 free capacity] -. insufficient alone .-> B
```

*Design diagram of the enforced pre-staging check. Its unit controls do not
constitute model performance measurements. Actual capacity and shutdown receipts
belong to the run evidence.*

Referenced bulk copies also retain the installed executable bits while removing
extra write and special bits inherited from a shared mount. The receipt records
source and native permission modes alongside the byte hash. This matters for
compiler tools such as Triton's `ptxas`: identical file bytes without executable
permission do not establish a usable native runtime. Originals remain read-only;
actual backend startup still provides the admission evidence.

### Read-only weights and explicit recovery cells

For GGUF models already on a qualified read-only filesystem, a native plan may
set `gguf_weight_source` to `installed_read_only`. The adapter refuses symlinks
or writable backing filesystems, retains a zero-copy source receipt, checks the
full pinned weight hash before loading, and checks it again after verified model
exit. It preserves the installed original and creates no temporary weight copy.
This can avoid filling a host-backed virtual disk with another large model copy.
The storage choice can affect latency and memory pressure; record it beside the
measurements and keep host resource supervision separate from model scores.

An optional `selected_cells` list can name a nonempty subset of case/interface
pairs. Unknown or duplicate cells are refused; selected cells retain canonical
workflow order. Use a fresh frozen workspace and plan for a recovery. Preserve
completed results and the original interrupted request, inspect its actual tool
and cleanup state before deciding on a fresh attempt, and label any fresh result
separately. A recovered cell does not erase its earlier unreturned generation.
Report both the number of scored cells and additional interrupted attempts.

## Smaller-model procedure profiles

See [the explicit contracts and staged research procedure](small-model-research.md)
for optional native profiles, constrained outputs, incremental findings, bounded
corrections and a comparison against preserved original results. The staged profile
records controller assistance separately and retains the unchanged grader.
