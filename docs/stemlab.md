# StemLab built-in audio tool

Potbot includes a typed StemLab adapter using the existing supervised tool Cog,
native operator manifest and execution receipts. It calls StemLab itself; the
controller never imports the audio stack or executes model-selected Python.

```mermaid
flowchart LR
    A[Typed audio request] --> B[Controller admission and executable hash]
    B --> C[Sandboxed StemLab worker]
    C --> D[StemLab audio or sonic API]
    D --> E[Bounded typed result and receipt]
```

Contract diagram; it does not establish a deployed sandbox image.

## Invocation

The operation is `syn://thing/potbot-stemlab-analysis-v1`, with input
`syn://type/potbot-stemlab-request-v1` and output
`syn://type/potbot-stemlab-result-v1`. Send through the existing tool work Cog:

```json
{"path":"media/master.wav","profile":"sonic"}
```

`metadata` reads native frames, rate, channel count, duration and encoding.
`sonic` also measures loudness, dynamics, timbre and stereo using
`stemlab.analysis.sonic.analyze_sonic_features`. Results include the exact source
SHA-256 and imported StemLab version. The true peak is an oversampled estimate,
not a certified meter. Analysis does not approve lyrics or timing.

Input must be a physical relative file inside the admitted agent home. Links,
traversal, arbitrary host paths and extra flags are rejected. Limits are 256 MiB,
ten minutes, one or two channels and 8–96 kHz. Output is limited to 16,000 bytes.
The operator's existing wall-time/resource policy still applies. Sonic scratch
is created within the admitted home and cleaned on return. Temporary sonic files are disposable; pitch reports and caches are retained.

## Install in an operator-owned sandbox

Install the Potbot package (including its shared scratch helper) in the worker environment.
Install the Potbot package (including its shared scratch helper) in the worker environment.
Provision a reviewed StemLab runtime (qualified locally with 1.18.1) and its
dependencies in the sandbox image. Install `src/potbot/tools/stemlab_worker.py`
as an immutable worker script and supply a pinned executable wrapper at
`/usr/local/libexec/potbot-stemlab` that runs that script with the selected
interpreter's `-I` option. Pin the wrapper hash in `tool_entrypoints` and the
immutable image under the existing operator qualification procedure. The
native manifest loader recognises this entrypoint and installs its exact typed
binding, including `/models/stemlab`. Metadata and sonic use no weights. The `pitch` profile runs SwiftF0 through
StemLab evidence. Model downloads are enabled by default; send
`"allow_downloads": false` for offline use. Caches live under the admitted
workspace’s physical `models/` directory, which the owning project must ignore.
Evidence files are retained in the returned `results_path`. The worker declares
non-idempotent writes because model caches and result files may be created.
Network access still requires the operator’s admitted network policy; this
request flag does not bypass sandbox isolation. No hosted providers are used. Keep future model stores in the
owning project's ignored `models/`; never install host paths from requests.

Use `BoundCogRegistry.provenance(stemlab=True)` for the sealed catalogue or
let `ExecutionCogRuntime` select it from `install_stemlab(hash, policy)`.
StemLab requires a dedicated profile and rejects mixing with other transports.
Existing catalogues retain their fingerprints when StemLab is not selected.

This change supplies adapter source and tests, not a prebuilt qualified image
or live deployment. Separation, beat inference, lyrics, MIDI and loop export
remain outside these two profiles. No dependency or model download occurs just
by importing Potbot. Missing StemLab fails explicitly.

Relevant tests: `test_stemlab_worker.py`, `test_stemlab_admission.py` and
`test_native_stemlab_installation.py`. A contract diagram explains the headless
tool; interface screenshots and generated artwork add no execution evidence.
