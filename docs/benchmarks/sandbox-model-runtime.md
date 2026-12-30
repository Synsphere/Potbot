# Local model benchmarks inside the Linux sandbox

The standalone benchmark adapter runs a pinned llama.cpp CUDA server inside
Potbot's Bubblewrap and seccomp boundary. It accepts an existing GGUF file and
returns measured text through a private Unix socket. The caller verifies the
runtime and weights, owns the server until confirmed exit, and grades the
response outside the inference process.

![The controller sends task inputs through a private Unix socket to an isolated CUDA server; weights and runtime are read only and Internet sockets are denied](../implementation/media/sandbox-model-inference.svg)

*Generated diagram of the tested mount and IPC contract.*

This adapter now serves balanced planning decisions and model-driven full
replays. The [full matrix](full-sandbox-matrix.md) separates semantic browser and
provider replay from actual local Git, protected Python app execution and a
model-selected research probe. A correct next-operation answer does not
establish that the operation ran. Live providers and production admission
remain separate qualification work.

The [local model qualification results](local-model-qualification-results.md)
track a separate 21 December Windows-host experiment: frozen synthetic workflow
scores, an independent holdout, and the native difficulty gate.

## Runtime and files

The 24 November 2026 run uses official
[llama.cpp b12679](https://github.com/ggml-org/llama.cpp/releases/tag/b12679),
source `af5c58347fdbc2cd19e65b278e81c8f528f8a175`, with the CUDA 13.5 Linux
binary and runtime archives. Their release SHA-256 values were checked before
extraction. Existing model bytes were checked against their installed weight
digests. Image and audio projectors are outside this text-only track.

Ubuntu 20.04 needs a newer C library, C++ library and OpenSSL for this binary.
The experiment extracts verified packages from signed Ubuntu 24.04 repository
metadata beneath its own `models/runtime/` tree. It invokes their private ELF
loader rather than changing the host's system libraries. Model assets, CUDA
caches and temporary state remain in the owning project or private guest
temporary directories. No additional model is downloaded.

The private-loader wrapper must preserve the literal argument array and change
into the engine directory before execution. The pinned upstream
[backend loader](https://github.com/ggml-org/llama.cpp/blob/af5c58347fdbc2cd19e65b278e81c8f528f8a175/ggml/src/ggml-backend-reg.cpp#L480)
searches the executable directory and current directory. Its
`GGML_BACKEND_PATH` override names one library file. A directory supplied as
that override does not discover the CUDA backend. Explicit loader execution
also makes `/proc/self/exe` identify the loader, which is why the working
directory matters here.

When invoking Linux from Windows, use `wsl --exec` and pass an argument array.
Transfer generated shell scripts as file bytes. Preserve `"$@"` literally;
shell expansion during transfer can replace the entire native argument list
with an empty argument.

## Isolation and real generation checks

The inference process receives read-only system runtime files, the selected
read-only GGUF file and read-only inference runtime. Its only persistent
writable mount is an owned IPC directory. GPU access is explicit through
`/dev/dxg`; the CUDA driver libraries come from the WSL runtime. Capabilities
are dropped, mount/PID/network/user namespaces are private, and Potbot's
maintained seccomp filter permits Unix IPC while denying Internet sockets and
namespace escape operations.

The native check requires separate mount and network namespaces, zero
effective capabilities, `NoNewPrivs=1`, active seccomp, denied IPv4/IPv6 socket
creation, absent host home directories, denied writes to the model/runtime and
a successful CUDA device initialization. These are tested predicates, rather
than full adversarial or production-worker qualification.

The initial generation check on the RTX 4060 Ti returned:

```json
{
  "gpu_layers": [33, 33],
  "model": "smollm2:360m",
  "content": "{\n  \"ready\": true\n}",
  "finish_reason": "stop",
  "shutdown_exit_verified": true,
  "socket_removed": true
}
```

This is a health probe outside the scored decisions. Actual offload evidence
comes from the native model load log; seeing a CUDA device alone is
insufficient. A load or inference failure remains unavailable and earns no
model-quality score. The controller requires positive GPU offload and keeps
CPU-only fallback separate from the selected GPU configuration.

Bubblewrap 0.4 does not implement `--clearenv`. The adapter instead supplies an
explicit two-entry environment to both child launch paths, then builds the
guest's allowed runtime environment with `--setenv`. The same network and
filesystem probes must pass on that host.

## Configuration and lifecycle

`potbot.evaluation.sandbox_llama_runtime` exposes `LlamaSandboxSettings` and
`SandboxLlamaServer`. The settings cover context, output cap, thread count, GPU
layer count, free-memory target, Flash Attention, seed and an explicit
`cuda_graphs` boolean. Defaults are 4,096
context tokens, 384 output tokens, eight threads, automatic GPU placement,
768 MiB of free-memory headroom, Flash Attention enabled and seed 42. Sampling
temperature is zero and native thinking is disabled for this decision track.
The decisions have no response grammar. Full episodes constrain output to a
JSON object without forcing an operation or its arguments. The full run uses
8,192 context tokens and 512 output tokens per turn.

Use already verified, canonical absolute paths for `runtime`, `executable`,
`model`, `ipc` and `log`. Keep the Unix socket pathname below Linux's size
limit, and keep writable IPC disjoint from read-only model/runtime inputs.
The existing operator identity runs the controller; the benchmark allocates
no Agent identity or custody keys.

```python
server = SandboxLlamaServer(
    runtime=runtime_directory,
    executable=verified_launcher,
    model=verified_gguf,
    ipc=private_ipc_directory,
    log=owned_log_path,
    alias="qwen3.5:2b",
    settings=LlamaSandboxSettings(
        gpu_layers="auto", threads=8, context_tokens=8192, output_tokens=512, cuda_graphs=False
    ),
)
try:
    boundary_receipt = server.qualify()
    load_receipt = server.start()
    response = server.request("POST", "/v1/chat/completions", task_packet)
finally:
    shutdown_receipt = server.close()
```

The paths and `task_packet` in this example are caller-supplied verified inputs.
Persist the dispatch record before requesting inference, retain the complete
response and pin its input/prompt hashes. Keep calibration, load time, decode
speed and wall latency distinct. Confirm process exit and socket removal before
releasing a model or starting the next batch. An uncertain attempt is retained
without automatic replay.

## Interpretation and production integration

The original v1 development suites had a positional confound: every browser
and repository answer was first, and every research answer was second. Always
choosing second earned 16/28 matches. The balanced v2 successor now rotates
each decision through all three positions after a gold-independent initial
permutation. There are 36 tool-use and 48 research presentations; a constant
position earns one third. The current pass uses one generic prompt profile.
Neither rotations nor profile repeats are independent underlying tasks, and
the superseded biased results are not a direct before/after ranking.

The first full pass with CUDA graphs enabled timed out. A retained unscored
160-request stress run completed with graphs disabled, and the full matrix
uses `cuda_graphs=False`. The cause is not established; this is a measured
workaround, not proof of a graph defect or universally optimal performance.
Native JSON parser rejections retain their actual errors and unknown usage
without fabricating response text or replaying a dispatched mutation.

`potbot.evaluation.sandbox_vllm_runtime.SandboxVllmServer` supplies the installed
AWQ track. It uses a Unix API socket and an explicit `private_model_ipc` seccomp
profile for namespace-confined Unix/TCP engine communication and `NETLINK_ROUTE`
interface queries. The upstream
[Gloo transport](https://github.com/pytorch/gloo/blob/main/gloo/transport/tcp/device.cc)
enumerates interfaces even when configured for loopback. The native probe checks
successful enumeration of loopback only, no external route, a failed external
connection, denied other netlink protocols, raw IP/packet and Internet datagram
sockets, read-only checkpoint/runtime, absent host homes and working CUDA.
The native CPU prerequisite completed a one-rank Gloo all-reduce of the value 7
under PyTorch 2.14.0+cu130 with no GPU visible or model loaded. Exact domain
branches keep this filter practical on the installed libseccomp version; the
earlier overlapping comparisons consumed sustained CPU and were stopped before
model dispatch. Eager execution, one sequence, GPU memory budget, checkpoint hashes and engine
version are retained. Runtime files and compiled caches stay beneath the
project's ignored `models/` tree. The engine still needs actual generation
checks; a passing boundary or import probe alone is insufficient.

This is a standalone benchmark route. Production use still needs the existing
deployment, image, identity, model-admission, worker-monitoring, invocation and
independent qualification contracts. The experiment does not change a
production route or install the new runtime into an active worker image.

### Optional WSL host memory ceiling

Set `POTBOT_WSL_MEMORY_DEFAULT=1` before Potbot starts to opt in to adding a
physical-RAM ceiling when your `.wslconfig` has no explicit memory value.
Potbot records the selected ceiling and activation state in its private
service directory. The ceiling takes effect on the next WSL VM start.

The actual demonstration is the native request, response, GPU allocation and
shutdown receipt. There is no new graphical interface to capture, and a video
of this single API request adds no useful evidence. The diagram and recorded
response explain the applicable behavior.

### Explicit cache-disabled benchmark profile

Request-level `cache_prompt: false` alone does **not** disable llama.cpp's
server-wide RAM prompt cache or context checkpoints. For a **new** independent
benchmark plan, set the top-level `llama_benchmark_cache_policy` object:

```json
{"schema":"potbot.llama-benchmark-cache-disabled/1","binary_sha256":"<64 lowercase hex digits>","help_sha256":"<64 lowercase hex digits>"}
```

The help pin is SHA-256 of the exact selected binary's model-free `--help`
stdout, one NUL byte, then stderr, observed under the same explicit sandbox
environment. Obtain and freeze the pins before inference. The launcher checks
binary and help pins, actual option declarations, and adds `--cache-ram 0
--ctx-checkpoints 0 --no-cache-prompt`. Unsupported runtimes or contradictory
flags block rather than silently falling back. Native startup must explicitly
report both caches disabled; the owned log is checked before and after every
generation call for cache or checkpoint growth. The wire explicitly carries
`cache_prompt: false`; direct callers with the policy must also include it.

This changes the benchmark execution identity: the complete plan, runtime
receipt, launch arguments and derived benchmark revision bind the new policy.
Create a fresh plan/directory and qualify the new configuration independently.
Existing plans lacking the policy keep their original argv and request shape;
creator-qualified production Home profiles, existing receipts, placement and
resource floors are unchanged. This profile is not a memory-guard waiver or a
production qualification. A failed/uncertain native dispatch remains fenced.
