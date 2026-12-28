# Private llama.cpp CPU placement candidate (not qualified)

The private stdio broker requires real exclusive custody. The optional worker in
`native/placement_llama` is a concrete candidate, not an Ollama alias. It has no
HTTP server, listening socket, tool calls, child commands, or external model
retrieval. It accepts only the manager's bounded correlated private pipe
protocol. It exposes separately named `private-llamacpp:...` inventory and version
`private-llamacpp-b12977-cpu-v1`, explicitly incompatible with native Ollama
qualification authority. Production registrations are still empty.

The native C++ bridge dynamically resolves symbols using declarations from exact
upstream llama.cpp headers. ctypes sees only this small bridge's primitive C
ABI, never guessed upstream struct offsets or struct-by-value structures. The
CPU-only path chooses precisely the x64 CPU plugin, verifies the registered
backend list is CPU-only, requests zero GPU layers and disables KQV/operation
offloading. It implements explicit GGUF load, context creation, memory reset
between requests, bounded template-based plain text greedy generation, and
context/model free. No automatic fallback to a different model or engine.
Unsupported templates, structured output, non-greedy sampling or thinking mode
are not supported; errors terminate the child and leave the broker uncertain.
The reported `size` is llama.cpp's logical model allocation size, not an
independent measured physical working set. It must not substitute for the
host's physical resource admission/settling observation.

The Python worker verifies exact pinned runtime artifacts, retains Windows
read-only handles denying write/delete throughout use, and pins the GGUF at
explicit load. No model is loaded at child startup. It holds the GGUF pin until
unload. Only a reviewed manager-owned launch is trusted; this tool is not a
general executable or arbitrary manifest authority.

## Exact development ABI and build

Reviewed public headers from
[ggml-org/llama.cpp commit 1579b02545274244eb159d204218d8dfab37baf0](https://github.com/ggml-org/llama.cpp/tree/1579b02545274244eb159d204218d8dfab37baf0)
matching the installed b12977 build. Retrieve explicitly from that commit's
`include/llama.h` and `ggml/include/` into a dedicated header folder, then verify
the SHA-256 values before compiling:

```text
c959c06ffe64453f92101420bcd152dae5874a7751232b84679bb637322580a0 llama.h
d114067f9099c4a0e2bbc0625c676d4894d9cf0ea27168ee072c7de0e71bb51d ggml-alloc.h
31879e16308b7894f2156d34d0fb4fbf62e919c11799ebe656e5f9b2d2415052 ggml-backend.h
316279e004cdeb8e6ef78599acb602bf79a8abdf897fed9fd1914808c1518c6e ggml-cpu.h
3586de1bc8a934b5c72339e2b6937b0641e8f149b512231e666f67de0736eea2 ggml-opt.h
b9d78326a718c78caadb2d64663026853f3995587bbce6faf1a35baf1057cbc1 ggml.h
108cb431b4e2c04e1ff1f1f21a8588a019da7d1f24ceca610d0d1ff0e24769fa gguf.h
```

Compile from an x64 MSVC developer prompt (no linking against an inferred import
library; use the explicit DLL symbol resolver):

```cmd
cl /nologo /std:c++17 /EHsc /LD /I"<verified-headers>" /Fo"<scratch>\bridge.obj" /Fe"<scratch>\bridge.dll" native\placement_llama\bridge.cpp /link /IMPLIB:"<scratch>\bridge.lib"
```

No binary is distributed in this patch. Re-pin the built bridge for every
build. The development build passed native export resolution and actual calls
to the model/context default struct-return ABI without initializing a backend.
The observed local b12977 CPU library hashes were:

```text
cb05b45b711db2a108badc576c64f27252e4ad8d570c5f83487c6728f3a18a8d llama.dll
8d9e6adfdc1487c62e729402cf6f4647f2a6adf323f7fd96aaf77ff3a2b2112e ggml.dll
1197154fccbceb288ef002e27b5901b034c9c3cb2ce488e125ba26599aae6636 ggml-base.dll
781d113b75a4c09ae71fbca659fd34122b4eb350ca5df6cc257f007f80c3a9ee ggml-cpu-x64.dll
1e4222f195d84e7355109d778e751dfe3c085e42c947f7fe3d7853181329dd40 libomp.dll
```

The exact symbol `ggml_backend_dev_type` is exported by ggml-base.dll, not
ggml.dll, verified against the installed binary. Dumpbin import dependencies
for the five model DLLs showed the other pinned libraries and Windows/MSVC
runtime libraries. CPU plugin loading itself and real model operations are
not yet verified with this bridge.

## Isolated candidate manifest

This is not a live Potbot config. All absolute paths and hashes must match
the reviewed artifacts. The manifest itself, worker script, bridge, model
identity and all DLLs must be pinned in the eventual manager registration.
Example schema (placeholder paths and SHA-256 values are intentionally invalid):

```json
{
  "profile": "private-llamacpp-b12977-cpu-v1",
  "name": "private-llamacpp:example",
  "gguf": "C:\\Operator\\model.gguf",
  "gguf_sha256": "<actual-sha256>",
  "context": 4096,
  "threads": 2,
  "seed": 7,
  "bridge": "C:\\Operator\\bridge.dll",
  "bridge_sha256": "<actual-sha256>",
  "dlls": {
    "llama.dll": {"path": "C:\\Runtime\\llama.dll", "sha256": "<actual-sha256>"},
    "ggml.dll": {"path": "C:\\Runtime\\ggml.dll", "sha256": "<actual-sha256>"},
    "ggml-base.dll": {"path": "C:\\Runtime\\ggml-base.dll", "sha256": "<actual-sha256>"},
    "ggml-cpu-x64.dll": {"path": "C:\\Runtime\\ggml-cpu-x64.dll", "sha256": "<actual-sha256>"},
    "libomp.dll": {"path": "C:\\Runtime\\libomp.dll", "sha256": "<actual-sha256>"}
  }
}
```

`python -B native/placement_llama/worker.py <verified-manifest> --abi-probe`
verifies the pinned native ABI without loading a model. Without the probe
flag it starts the private child protocol; do not use it to send inference
outside the broker. The actual private child passed read-only version,
inventory, and empty residency metadata checks on Dragon using the compiled
bridge and exact native binaries. The fixture tests cover load/unload/generate
lifecycle, profile rejection, wrong artifact hash, duplicate fields, and the
real Windows deny-write lock. These tests use a non-model fixture and mock
engine; no real model weight loading or GPU execution occurred.

## Remaining before activation

This candidate must undergo independent CPU-only real load/generate/unload
verification with a spare lane and measured physical resource gates; then
independently benchmark the exact runtime, template, context, CPU plugin,
model digest, output behavior, role and difficulty (prior native Ollama
receipts do not transfer). In particular, ensure actual rendered chat template
does not imply unsupported thinking behavior, and evaluate output on stop and
length limits. Add distinct qualification authority/provider registration for
the resulting new runtime, prove dedicated process lifetime and absence of
alternative ingress, and integrate service assembly only after those checks.
Do not enable strict managed mode expecting this candidate to be automatically
available. No GPU implementation is included; a separately reviewed measured
GPU path is needed for GPU placements.

## Guarded single smoke and read-in-place candidate

An exact content-addressed existing GGUF may be read directly under its
`sha256-<pinned digest>` filename. The worker verifies the full SHA-256 and
`GGUF` magic after acquiring the deny-write/delete lock. No model copy,
renaming, or mutation is necessary. Native Ollama wrappers and auxiliary
projector/draft weights are not inherited by this distinctly qualified
candidate.

Use the smoke harness only with a manually reserved exclusive benchmark
lane. Its default mode records observations only:

```text
python -B native/placement_llama/smoke.py <verified-manifest> <new-receipt-directory>
```

After confirming the lane is exclusive and sufficient resources are
available, the explicitly selected `--execute-reserved-lane` mode can
attempt exactly one small-model smoke (single GGUF at most 1 GiB, context
at most 2048, threads at most 2). It requires 14.5 GiB physical RAM free at
both cold admission checks (12 GiB reserve plus conservative 2.5 GiB
unmeasured cold allocation), C: above 10 GiB and Z: above 0.3 GiB, known
local model listener inventories empty, and only known desktop GPU
processes. A listener whose inventory is unknown is blocked. The harness
stores unique operation receipts before transmission, monitors RAM during
every send, never retries a response with uncertain completion, and
tears down only its own child. It independently samples the child's
working set/private commit, verifies its PID did not appear in the NVIDIA
compute list at the placement observation, and records logical unload and
measured memory-release evidence independently. Actual model execution and
the unload result still do **not** constitute qualification.

Dragon's bounded preflight on 2026-12-28 verified the installed Qwen3.5
0.8B base GGUF (811843520 bytes,
SHA-256 `889ea3b9143cdc32146c7d530ce5f3d452ec18069086f6f4167ce9ae72a9691f`),
but physical free RAM was 13.66 GiB, below the 14.5 GiB guard.
C: had 31.74 GiB, Z: 1.91 GiB. Known endpoints 11441, 11453 and 11455
reported empty residency; absent/unknown listener and desktop GPU observations
were additionally fenced by the preliminary strict preflight and refined
in the controller. No model was loaded, no request dispatched, no benchmark
attempt consumed, and the qualification lane was released. The runtime is
still not qualified.

## First real owner-bound lifecycle observed, 2026-12-28

See the [sanitized functional receipt](benchmarks/private-llama-cpu-placement-smoke-2026-12-28.json).
With the local benchmark lane explicitly reserved, Potbot stopped, all known
model ports unbound, and sufficient physical RAM, an initial real private
broker load failed before weight placement returned: the child exited with
Windows fail-fast 0xc0000409. The unique load receipt remained uncertain; no
generation or unload was dispatched, and the old ledger was preserved.

A separate model-free native plugin diagnostic reproduced ggml's duplicate
uncaught-exception-handler assertion between ABI probe and CPU backend setup.
[The exact upstream source](https://github.com/ggml-org/llama.cpp/blob/1579b02545274244eb159d204218d8dfab37baf0/ggml/src/ggml.cpp)
registers a process-global terminate handler on DLL load. The old probe
unloaded DLLs and then created an engine using another load of those DLLs.
The repaired bridge uses one process-lifetime exact DLL set, allows a single
engine creation, and retains that backend across explicit weight/context
unloads. It refuses duplicate create and verifies CPU registration/devices
before calling upstream backend initialization, which otherwise discovers
all backends when the registry is empty. No assertion is suppressed.
The native bridge API is called serially by one private child thread, as
designed; no alternate ingress or concurrent DLL lifecycle is supported.

An independent model-free regression with the rebuilt bridge resolved the
failure: two ABI probes, one actual x64 CPU plugin create, an ABI probe with
the backend active, two empty unloads, engine destroy, another ABI probe,
and duplicate creation denial all passed. No model path or weights were
supplied to that diagnostic. Twenty focused synthetic tests passed.

A separately authorized distinct real functional smoke used a new owner
child, manifest, and ledger, never replaying the old uncertain load. It
observed real private model residency, generation, and the coordinator's
actual idle-unload path:

- Cold physical RAM was 15.79 GiB immediately before dispatch; the measured
  minimum stayed above the 12 GiB resident reserve.
- Logical model size 800,881,920 bytes, reported VRAM 0. The owner was absent
  from the NVIDIA compute list at the recorded placement observation.
- Independent working set increased from 19.1 MB to 983.1 MB, private commit
  12.0 MB to 537.6 MB.
- One generation returned terminal length (15 prompt tokens, 16 generated
  tokens). The actual content began a thinking trace instead of the
  requested exact word OK. This does **not** qualify the model, nonthinking
  chat template, or production response contract.
- After an actual ~61-second coordinator idle interval, unload returned
  successfully and owner residency was empty. Working set fell to 32.1 MB
  and private commit to 27.8 MB.
- The existing private backend's owner-only close terminated the already
  unloaded child (exit code 1). Independent process/listener readback confirmed
  its PID absent and no model listeners, and free physical RAM returned to
  15.75 GiB. No graceful child lifecycle claim is made from the exit code.
- The broker recorded exactly one load, one generation, and one unload,
  all returned. The distinct first attempt's uncertain ledger remained
  unchanged.

This is concrete automatic load/generation/idle-unload functional evidence
for the isolated CPU private worker, not a new qualified specialization or
production registration. The exact nonthinking template/adapter must be
verified and independently qualified; no previous qualification transfers.
Potbot remained stopped throughout.

## Distinct pinned Qwen3.5 hard-nonthinking candidate

The real functional smoke demonstrated a template mismatch, not successful
nonthinking response. Exact Qwen3.5 0.8B GGUF metadata was inspected without
loading tensor data: architecture `qwen35`; the embedded
`tokenizer.chat_template` is 7755 UTF-8 bytes with SHA-256
`273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80`.
The bounded metadata read scanned 10,942,736 bytes only. Qwen's
[official model card](https://huggingface.co/Qwen/Qwen3.5-0.8B#thinking-mode)
specifies that the old soft /think and /nothink switches are unsupported.

An independent model-free C++ program compiled against the exact b12977
header invoked the installed DLL's simplified llama_chat_apply_template
function with the embedded Jinja source and synthetic user prompt. Native
rendering ended immediately after the assistant role header, without thinking
control. Rendering the exact embedded Jinja with enable_thinking=False
instead produced the hard closed-empty thinking prefix. These two outputs
are not equivalent. No model path, backend initialization or tensor data
were supplied to that diagnostic.

The new private runtime profile
`private-llamacpp-b12977-cpu-qwen35-nonthinking-v2` accepts only the specific
verified GGUF SHA shown above and verifies the actual loaded template hash
before generation. It implements only the embedded template's one-user or
system-plus-user plain-text subset: trim message whitespace as the template
does, construct the exact role boundaries, and append the hard closed-empty
thinking prefix. It rejects reserved protocol markers, unsupported modes,
or a template mismatch. A separate bridge raw-rendered-prompt entrypoint
exposes generated special tokens for this profile instead of hiding them;
unexpected emitted reasoning or protocol markers fence the result, never
strip nonempty reasoning or declare it an answer. Legacy v1 retains its
previous simplified renderer and bridge export compatibility.

[Template-only receipt](benchmarks/private-llama-qwen35-template-framing-2026-12-28.json)
records 5/5 exact byte-for-byte comparisons against the pinned embedded Jinja
reference (single user, system/user, empty system, multiline, Unicode and
whitespace). The separately compiled new bridge passed ABI-only checks.
There is no new real weight load, no measured generation result for v2 and
no new qualification or production registration. A fresh authorized guarded
functional smoke and independent exact-role benchmark are required.

### Distinct real v2 functional smoke

A later separately authorized single functional smoke used the exact new v2
bridge, exact existing 0.8B GGUF, new manifest, owner and ledger; normal cold
and resident resource floors stayed satisfied and the old uncertain/v1
ledgers were unchanged. See the [sanitized v2 functional receipt](benchmarks/private-llama-qwen35-v2-functional-smoke-2026-12-28.json).

- One real owner-bound load returned, logical model size 800,881,920 bytes,
  reported VRAM 0; owner absent from the NVIDIA compute process list.
- The same synthetic request, "Reply with exactly the word OK.", returned
  exactly `OK`, terminal stop, 19 input tokens and 1 output token. No thinking
  markers or reasoning-stripping step occurred.
- After 61.22 real seconds idle, the coordinator returned successful unload
  and verified empty owner residency. Independent working set fell from
  981.96 MB to 32.51 MB, private commit 537.95 MB to 28.40 MB.
- The owned worker then closed (existing owner-only close exit code 1); its
  PID was independently absent, no model ports listened, and free physical
  RAM recovered to 16.04 GiB. Potbot remained stopped.
- Exactly three durable broker receipts, load/generation/unload, all returned.

The functional lifecycle and the single synthetic nonthinking contract both
passed. This is not an independently held-out role/difficulty benchmark and
does not establish general semantic qualification or authorize production
registration. The independently benchmarked effective configuration remains
the next prerequisite.
