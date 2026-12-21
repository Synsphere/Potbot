# Full installed-model sandbox matrix

The campaign begun on 24 November 2026 covers fourteen configurations and
twelve distinct installed weight sets. The 29 November inventory confirms nine
current Ollama tags, one AWQ checkpoint and two standalone MoE GGUF files. Two
historical tag aliases remain in the campaign with their completed results.
Completion and quality scores come from the dated result report; this document
records the frozen plan.

![Model inference, replay tools and native execution boundaries](../implementation/media/full-catalogue-sandbox.svg)

*Design illustration. Browser actions and remote discovery are semantic replay;
local Git, protected Python tests and a model-selected SQLite probe execute
natively. Live browser, GitHub and research-provider qualification is separate.*

| Configuration | Weight format | Benchmark engine |
|---|---|---|
| smollm2:360m | GGUF F16 | llama.cpp |
| qwen2.5-coder:1.5b | GGUF Q4_K_M | llama.cpp |
| qwen3.5:0.8b | GGUF Q8_0 | llama.cpp |
| qwen3.5:2b | GGUF Q8_0 | llama.cpp |
| qwen3.5:9b-text-offload | GGUF Q4_K_M | llama.cpp |
| qwen3.5:9b-q4_K_M | same 9B weights | llama.cpp |
| gemma4:e4b-text-offload | GGUF Q4_K_M | llama.cpp |
| gemma4:e4b-it-q4_K_M | same E4B weights | llama.cpp |
| lfm2.5:8b | GGUF | llama.cpp |
| phi4-reasoning:14b-plus-q4_K_M | GGUF Q4_K_M | llama.cpp |
| gpt-oss:20b | GGUF | llama.cpp |
| Qwen/Qwen3-4B-AWQ | pinned AWQ safetensors | vLLM |
| Qwen3.5-35B-A3B | GGUF UD-IQ3_S | llama.cpp, 24 CPU MoE layers |
| Qwen3-Coder-Next | GGUF UD-IQ3_XXS | llama.cpp, 40 CPU MoE layers |

The original eight tags come from the Windows Potbot store; LFM, Phi and GPT-OSS
are installed in the separate Jayne store. Qwen3-4B-AWQ is in Potbot's vLLM
checkpoint directory. Weights remain in project-local `models/` storage and are
mounted read-only during inference. The two additional MoE GGUF files were
installed and hash-verified on 25 November; recovery on 29 November reuses
installed assets without new model downloads. Each
runtime loads one model at a time on the local RTX 4060 Ti, which has 8 GB VRAM.
Aliases use automatic placement here, so this run compares their installed
weights and tags rather than the original capped offload settings. Those
alias rows share weights and are not independent model samples. The large MoE
profiles use memory-mapped weights and disable repacking; actual CPU/GPU
placement and successful loading must be verified from their runtime receipts.

## Coverage and counting

| Track | Unique cases | Presentations per configuration | Total planned |
|---|---:|---:|---:|
| Browser and repository tool use | 18 | 3 trials × 2 interfaces = 108 | 1,512 episodes |
| Focused research diagnostics | 16 | 3 trials × 2 interfaces = 96 | 1,344 episodes |
| Complete research workflows | 2 | 1 trial × 2 interfaces = 4 | 56 episodes |
| Python app stages | 12 | 1 trial × 2 interfaces = 24 | 336 episodes |
| Balanced next-operation decisions | 28 | 3 choice rotations = 84 | 1,176 decisions |
| Urgent intervention or queued task | 48 | 2 label orders × 2 trials = 192 | 2,688 classifications |
| Response correctness judging | 35 | score-only + written evaluation = 70 | 980 observations |

The 48 execution cases give 3,248 planned episodes. Planning, steering and judge
observations remain separate from executed task success. The original component
matrix contains 1,632 episodes and 672 decisions for eight tags; the expansion
adds 1,616 episodes and 504 decisions. Complete workflows and Python app stages
are first-pass pilots; component cases have three repeats. These totals describe
8,092 logical cells, not the number of generation requests or independent tasks.

Each decision's three options rotate through every position. Initial order is a
stable hash of suite/case identity and never uses the correct answer. Tool use
has 12 unique decisions with 36 presentations; research has 16 with 48. A constant
position strategy scores one third. Report both presentation accuracy and
all-three-rotations accuracy per original case. The superseded biased suites
cannot support a before/after model ranking. Strict JSON compliance and any
separately labelled post-processing diagnostic must remain distinct.

## Steering and response judging

Steering uses 24 counterfactual pairs of ongoing work and new user input. The
model decides whether the next action needs an intervention at a safe boundary
or the new work can be queued. Both label orders and two seeds are retained.
Report urgent recall, precision, false interruptions, invalid answers, paired
robustness and p50/p95 latency, including 1/2/5-second deadlines. Always queue
and always intervene each score 50% accuracy on this balanced development set;
that accuracy alone does not identify a useful steering model.

The two judging prompts evaluate the same 35 candidate responses: one returns
only a correctness score, while the other also returns a textual evaluation,
criterion verdicts and supporting evidence. Twenty authored controls and fifteen
anonymous model responses have seven gold examples at each score from 0 to 100
in steps of 25. Score-only responses have a 32-token cap; written responses have
512. Invalid or truncated written answers stay visible. Report valid coverage
beside conditional score error, and count invalid answers as misses for all-case
exact-score accuracy. An always-50 score has MAE 30 and 20% exact matches. A
zero MAE from one valid answer out of 35 is not evidence of a strong judge.
Structured evidence checks support the written track; a blind review pack
retains its prose for human assessment.

## Runtime and evidence

The run uses 8,192 context tokens, temperature zero, disabled optional thinking,
512 output tokens per full turn and 384 for decisions. Full turns constrain the
output to a JSON object; they do not force a correct operation or argument.
Decisions have no output grammar. Context preflight uses the native tokenizer;
budgets, malformed responses and repeated unchanged calls produce retained
terminal results. Missing native response text or usage remains unknown.

llama.cpp b12679 uses CUDA 13.5, automatic GPU placement and Flash Attention.
CUDA graphs are disabled after the original graph-enabled pass timed out and a
160-request unscored graph-disabled stress run completed. This is a retained
workaround, not a demonstrated root cause or proof that one runtime is fastest
for every model. vLLM 0.34.0 uses the installed AWQ checkpoint, eager execution,
one sequence and an explicit GPU memory budget. Different engines and weight
formats are recorded rather than treated as interchangeable measurements.

Inference uses private user, mount, PID, IPC and network namespaces, dropped
capabilities, NoNewPrivs and seccomp. llama.cpp shares one Unix socket with the
controller and denies Internet socket creation. vLLM additionally needs private
TCP rendezvous for its own engine. Its explicit profile allows Unix/TCP streams
and `NETLINK_ROUTE` interface queries inside the private namespace. Gloo uses
interface enumeration even for a singleton loopback group. A native probe
verifies loopback-only interfaces, no external route, unreachable external
destinations, denied other netlink protocols, raw IP/packet and Internet datagram
sockets, read-only inputs and accessible CUDA. An actual CPU Gloo collective
also passed without a GPU model loaded; this is a prerequisite, not proof that
vLLM model inference completed. Host homes, credentials and benchmark answers are absent
from the inference guest.

The controller owns the answer checks. It records model-selected calls and
independently inspects final artifacts. Browser dashboards, remote repository
discovery and research providers are public synthetic replay. Repository edits
use actual Git, and Python tests run in a second protected sandbox. W01/W02 use
coherent worlds, bounded query-selected leads, primary-source reads, explicit
unknowns and a saved/reopened report. W01 includes an optional model-selected
native SQLite FTS5/filter/update probe. Only executing that probe can establish
local compatibility; it never establishes production qualification.

Raw and guided interfaces receive identical initial tasks, source bytes and
tool order. Guidance adds generic recovery and verification advice after tool
observations. Scores separate planning, executed milestones, independent final
state, supported research findings, missing evidence, false success claims and
budget failures. Pairing checks identities rather than assuming every A/B result
is comparable. Cache effects, controller filesystem work and alias repetitions
limit timing interpretation; a task's wall time is not pure GPU decode speed.

## Reproduction and limits

Authoritative journals and progress checkpoints stay on a native Linux
filesystem. A failed optional Windows progress mirror must not abort the
campaign. The detached Windows launcher owns Windows writes and verifies
exported sizes and hashes through a pipe. Independent WSL launches can have
different mount namespaces, so the export route uses the verified shared native
storage path rather than assuming a controller's private bind mount is visible.
Temporary model copies are hash-verified and removed only after confirmed
runtime shutdown; original installed weights and prior evidence are preserved.


Retain immutable run plans, model manifests and verified weight hashes, full
source manifests, exact model/server settings, isolation probes, unscored health
checks, per-turn transcripts, tool receipts, independent verification and verified
shutdown. Superseded partial passes and native parser failures remain separate.
Never silently replay a mutation whose dispatch is unresolved. New model-store
discoveries extend the matrix; they do not erase already completed attempts.

The canonical adapters are in `src/potbot/evaluation/`; catalogues are under
`examples/tool-use-benchmark/`, `examples/research-benchmark/` and
`examples/python-app-benchmark/`, `examples/steering-benchmark/` and
`examples/model-judge-benchmark/`. The dated private run workspace records
machine-specific launch commands and paths without adding model weights or
private receipts to Git. See [Python stage details](python-app-development.md),
[research design](research-capabilities.md) and
[runtime qualification](sandbox-model-runtime.md).

This is public development evidence with bounded text interfaces. It does not
qualify a production route, live external provider, browser UI, image/audio
capability or a general-purpose autonomous developer. This CLI/API experiment
has no new graphical interface to capture; the diagram explains the design and
actual receipts supply execution evidence. No screenshot or video is claimed.

## Public synthetic workflow benchmark

Export the built-in development suite without model calls, credentials, or input files:

```powershell
python scripts/benchmark_agentic_models.py prepare-public-workflow-suite --output public-workflows.json
python scripts/benchmark_agentic_models.py preflight --suite public-workflows.json --models models.json --variants generic
```

The export refuses to overwrite an existing file. The receipt distinguishes the frozen
source case digest from the native suite identity. The 157 exact-answer fixtures are
interleaved across workflow (19), atomic operations (42), tool selection (12), research
(16), queue steering (48), and response judging (20). They are fictional, public-safe
text replays. They do not execute tools, send messages, read private data, or open files
from model prompts. Answer keys stay in the local suite, outside the compiled model input.

This is a development benchmark, not held-out qualification or evidence that a live
workflow succeeded. Use `generic` for a conventional native benchmark; its message
wrappers differ from the original standalone endpoint screen, so compare those runs
separately. Preparation and preflight do not change model routing or authorize inference.

### Read-only matched diagnostics

Compare two model lanes from the Samba-backed CPU workflow receipt format, including
a live partial run, without calling the model endpoint:

    python scripts/benchmark_agentic_models.py compare-public-workflow-runs --schema samba-ollama-v1 --left-run run-folder --left-model qwen3.5:4b --right-run run-folder --right-model granite4:micro

Pass separate run directories to compare different runs of the identical frozen
public corpus. Each directory supplies plan.json and append-only results.jsonl.
The command snapshots both selected lanes, checks corpus, manifest, case index,
and model/case duplicates, and ignores only an unterminated final append. A
missing results file on a valid plan is all missing, not 157 failed cases.

Compare returned responses on the same cases, not raw totals for partial runs.
Correctness pairs include valid wrong, invalid final answers, and truncations as
non-correct. Transport errors, other execution errors, and never-attempted cases
are reported separately and not counted as two graded replies. Only observed
cold/warm latencies and CPU residency are reported. Settings and manifest pins
are recorded for interpretation, not proof of equivalent deployments.

This schema explicitly covers the public synthetic Samba Ollama receipt layout;
it does not guess from other JSONL formats or read prompt/response payloads, service
policy, models, or network state. It is development diagnostics, not routing
qualification.

### Public steering and response-judging held-out diagnostic

Export the distinct opt-in 16-case corpus without network calls:

    python scripts/benchmark_agentic_models.py prepare-public-workflow-suite --corpus steering-judging-heldout-v1 --output public-steering-judging-heldout.json

This checked-in set is independent of the frozen 157-case corpus. It covers
eight steering cases and eight response-judging cases. Steering asks for both
the next action and its basis; judging allows either, both, or neither
candidate and asks for the decisive criterion. Both use exact JSON scoring.
It contains only fictional text fixtures and does not invoke actual tools.
Keep its identity and scores separate from the 157-case results. It is
public and development-only, not a sealed qualification holdout or a routing
promotion signal. Omit the flag to export the original frozen suite unchanged.

### Benchmark a pinned local GGUF specialist

Full specialist GGUF checkpoints use the existing pinned llama.cpp weights fields.
For a single LoRA on the native isolated local campaign, add this to a **new** model
entry with a distinct model ID/name. Keep the base entry separate for comparison.

    "lora": {
      "path": "/absolute/local/specialist.gguf",
      "bytes": 123456,
      "sha256": "<adapter SHA-256, lowercase hex>",
      "base_sha256": "<same SHA-256 as weights_sha256>",
      "scale_milli": 750
    }

Check the exact base and adapter files without starting the server:

    python -m potbot.evaluation.local_campaign --plan candidate-plan.json --check-specialist-inputs

Set the adapted entry's `identity_sha256` to the reported composite pin **before**
starting a fresh campaign with `--run-id`. The composite binds base, adapter and
scale and is recorded in runtime and scoring evidence. Never edit an already
pinned campaign. The adapter mounts read-only and the server must confirm
it's active at the exact scale before the first generation. This requires
llama.cpp with `--lora-scaled` and the read-only `GET /lora-adapters` endpoint.
It does not install, download, train or dynamically reconfigure adapters.
Other backends, production model routing, user tools and automatic model
promotion are outside this support.
