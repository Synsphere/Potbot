# PixelCue image and video tool

Potbot can install an optional PixelCue operation through the existing native
`tool` Cog. It uses the existing supervisor, admitted Agent home, execution
policy, work ledger, budget and result envelope. It adds no host callback,
HTTP bridge, database or queue. Model downloads are enabled by default;
`allow_downloads: false` selects offline operation. Cache writes are declared
as non-idempotent effects; requests cannot grant network or filesystem access.

![PixelCue to Potbot source and result contract](implementation/media/pixelcue-tool-contract.svg)

*Generated contract illustration. It describes the source implementation;
it is not evidence of installation or a native production run.*

## Install with the existing operator boundary

1. Build/review a qualified Linux worker image with Python 3.13 and PixelCue's
   media-analysis API. Potbot's controller can retain its own supported Python
   version. PixelCue is not a mandatory dependency of Potbot's core package.
2. Build the optional `sandbox/image/pixelcue.Dockerfile` image. Its fixed
   `/usr/local/libexec/potbot-pixelcue` wrapper selects the image's isolated
   Python 3.13 runtime and reviewed `src/potbot/tools/pixelcue_worker.py`. Pin
   the actual installed wrapper bytes with SHA-256. The controller's own Python
   version does not select the image interpreter.
3. Provision only selected models into the owning project's ignored `models/`.
   Mount that reviewed directory at `/models/pixelcue` using the
   existing model-library/image admission. Install the Tesseract engine in the
   image and retain selected language data beneath `models/ocr`. The final OCI
   image contains no model weights or language-data layers. A missing model
   remains unavailable when downloads are disabled or the admitted network/cache
   cannot supply it. Download-enabled execution requires an operator-qualified
   writable project model cache and admitted network path; the earlier read-only
   cache deployment only supports already-cached weights.
4. Import/seal `execution_cog_snapshot(pixelcue=True)` and matching
   `execution_ember_bundle(..., pixelcue=True)`. The existing snapshots are
   unchanged unless this option is selected.
5. Create `install_pixelcue(installed_executable_sha256, policy)` and supply that
   `SandboxedCogOperation` to the existing native work installation. The exact
   operation is `syn://thing/potbot-pixelcue-analysis-v1`; its ports are
   `syn://type/potbot-pixelcue-request-v1` and
   `syn://type/potbot-pixelcue-result-v1`. Use the existing task/controller route
   and the existing `tool` work Cog, rather than invoking a Python callback.

`ExecutionCogRuntime` recognises the exact installed PixelCue operation and
selects `BoundCogRegistry.provenance(pixelcue=True)` plus its matching Ember
bundle automatically. The canonical semantic catalogue whitelists both ports
and validates the confined request before dispatch. Worker arguments, semantic
ports and effect class must match the installed binding. This dedicated profile
cannot be mixed with a different transport or controller-service profile.

```python
from potbot.cogs.execution import execution_cog_snapshot
from potbot.tools.pixelcue_cog import install_pixelcue

snapshot = execution_cog_snapshot(pixelcue=True)
operation = install_pixelcue(installed_worker_sha256, admitted_execution_policy)
# Import/seal the snapshot and register the operation using the existing
# operator-owned installation and task-controller lifecycle.
```

The scoped accounting directories explicitly preserve auditor traversal under
a private controller umask; raw audit files remain private. Persistent grant
generation is rechecked atomically with database admission after native Syn
authorization. A fixed single-Agent cohort polls native receipts at its heartbeat
cadence, since there
are no peer deliveries to drain. Multi-Agent polling is unchanged.

A ready receipt is historical evidence. Before reporting current activation,
check the exact carrier process, live mesh endpoint and Context route. A stopped
carrier must fence new work. Keep the Syn-owned unlocked session separate from
recoverable relay lifetimes; retain uncertain jobs and reconcile process-stop
and budget evidence before starting a new invocation.

A cancelled invocation can disconnect its launch proxy before the controller
has sealed the stop audit. The scoped launcher stops that leaf's guest processes
through pidfds while retaining its tracer to record their exits. The controller
allows up to five seconds for this bounded trace shutdown before whole-cgroup
fallback. Its independent exit collector remains alive through coverage and close
within the existing thirty-second cleanup deadline. A collector failure still
fences qualification. The cancelled job remains indeterminate; only independent
process-stop evidence can support lease and budget reconciliation, with no replay.

A syscall interrupted by an observed terminal signal has no return value. Its
sealed raw entry is retained and its outcome is counted separately as unknown.
The file-access index counts completed calls; it must not imply that an
interrupted call had no effect or completed successfully. Independent verification
requires matching interruption totals and observed signalled exits. Missing or
mismatched continuations without that terminal evidence still fail qualification.

The normal qualified-image, Syn identity/heartbeat, native grants, task, policy,
budget, resource audit and stopped-process checks still apply. An installed
executable, a schema or a unit test does not qualify that production route.
No operator or Agent identity is created or changed by this integration.

## Production job registration

The default workspace name is `Potbot`. `potbot admin workspace-create`
uses that name when `--name` is omitted; an explicit name remains available.
An existing installation must read its canonical database workspace name when
building the native profile and Agent home registry. A benchmark label is not
a replacement workspace name or identity.

The ordinary native job worker recognises the exact PixelCue operation,
entrypoint and semantic ports. Its loader calls `install_pixelcue`, retaining
the worker's `typed-json/v1` transport and fixed `/models/pixelcue` argument.
The administrator-owned operator manifest must pin that exact image executable
under `tool_entrypoints`; this exception admits no other `/usr/local/libexec`
program. Changed ports, a borrowed worker, or a mixed model-deployment profile
are refused before dispatch.

Add this operation to the existing admitted native-Cog profile, using the actual
repository digest and wall budget reviewed for the task:

```json
{
  "operation_ref": "syn://thing/potbot-pixelcue-analysis-v1",
  "entrypoint": "/usr/local/libexec/potbot-pixelcue",
  "input_type_ref": "syn://type/potbot-pixelcue-request-v1",
  "output_type_ref": "syn://type/potbot-pixelcue-result-v1",
  "repository_digest": "<actual reviewed repository SHA-256>",
  "max_wall_ms": 60000
}
```

This is one operation within a complete profile, not a standalone activation
document. Retain its workspace/image/qualification pins, live released Syn mesh,
registered Agent cohort, task capability and persistent native grants. Do not
invent those identities or hashes from an example. The core image recipe does
not install PixelCue or its Python 3.13 runtime by default.

The Windows GUI service's `operator_manifest` setting requires a Linux host;
native jobs therefore need their admitted Linux/WSL worker configuration.
Setting `native_cog_config` alone on the Windows service cannot create that
worker. Importing or enabling the portable skill is a separate catalogue action
and grants no execution authority.

Give a dedicated native companion an explicit queue selection:

```sh
potbot jobs worker --provider-policy closed-hosted.json --job-type cog.execute \
  --workspace-id "$WORKSPACE_ID" --principal-id "$PRINCIPAL_ID"
```

This restricts the actual queue lease to Cog jobs before any job is claimed.
The closed hosted policy can keep disclosure disabled with an empty rule list;
existing hosted-model workers retain their own jobs and policy. Repeat
`--job-type` to select additional configured handlers. An empty, duplicate or
unsupported selection is refused, and Cog selection requires the admitted
native dispatcher. With no selection, the existing configured-handler default
is retained. The diagrams and original app media below describe the same
unchanged sandbox and capture boundaries.

The Linux companion shares the workspace's existing artifact store through an
explicit administrator-mounted Windows workspace directory at
`/var/lib/potbot/workspace-storage/<workspace UUID without hyphens>`. Every use
checks the database's original Windows path identity and the kernel's exact
9P/DrvFS source, mount point, `noexec`, `nosuid` and `nodev` flags. A missing,
changed or ambiguous mount is refused. Keep this mount in a private controller
mount namespace (`unshare --mount --propagation private`) and start the ordinary
worker as its restricted service account inside that namespace. A global mount
can block the existing scoped launcher and must not be enabled as a shared-host
boot mount. Drive automount policy remains unchanged.

The native job owner retains the registered Windows source mapping and rechecks
it before each scoped launch. This admits storage only in the controller; it
adds no guest bind. The independent root launcher uses its own namespace and
still refuses every Windows filesystem inside the actual Cog scope. Other
controller-side Windows mounts, unscoped execution and storage overlapping any
guest source are refused. Native result bytes remain in the same existing
content-addressed artifact store read by the Windows service.

```mermaid
flowchart LR
    W[Windows artifact store] --> C[Private controller storage mount]
    C --> J[Ordinary native job worker]
    J --> L[Independent root scoped launcher]
    L --> G[Cog namespace: no Windows filesystem]
```

*Storage boundary illustration. The private controller mount is excluded from
the shared host and the Cog namespace; this diagram is not a native job receipt.*

Windows result reads open the existing object with a native handle, refuse
reparse points and changed canonical paths, and deny write/delete sharing during
verification. Whole-object and bounded-range reads retain the same independent
size and complete SHA-256 checks used by the Linux artifact owner.

![Actual confined OCR-guided canvas fixture](images/app-understanding-canvas.jpg)

*Original fixture acceptance from the app workflow, separate from native
production admission. The [actual window recording](images/app-understanding-live.mp4)
and [app guide](app-understanding.md) describe that verified fixture context.*

## Retained native image selection

The WSL core reads an administrator-owned selection from
`/etc/potbot/workspaces/<workspace UUID without hyphens>/sandbox-image.json`.
An absent selection keeps the existing system-image behavior. The complete
PixelCue selection contains these fields:

| Field | Required value |
| --- | --- |
| `profile` | `potbot.sandbox-image-selection/1` |
| `workspace_id` | The admitted workspace UUID. |
| `variant` | `pixelcue-v1` |
| `source_commit` | The full source commit of the published image. |
| `image_digest` | The independently selected 64-character SHA-256, without a prefix. |
| `pixelcue_models_root` | The canonical absolute `models/` directory in the owning PixelCue project. |

Startup resolves the immutable variant tag, requires that exact digest, verifies
the fixed publisher identity from `pixelcue-worker-image.yml`, and runs the
existing host image qualification. It then measures the installed wrapper into
`tool_entrypoints`. The model root must belong to the service account and be
protected from other writers; the worker receives the existing read-only model
mount. Original model directories are retained. A saved selection is a request
for verification, not an image qualification receipt.

```mermaid
flowchart LR
    A[Administrator selection] --> B[Digest and publisher verification]
    B --> C[Native host qualification]
    C --> D[Measured worker pin and read-only project models]
    D --> E[Native Syn, task and Cog grant admission]
```

*Implementation diagram. The original fixture image and recording above remain
the visual workflow evidence; native production execution requires its own
fresh receipts.*

Interrupted Syn enrollment uses an explicitly reviewed signed release pair.
The controller retains the original registration and changes only its package
pins after Syn proves the same configuration. An assigned or running Agent
cannot use that enrollment reconciliation. Syn's Windows custody seals the
selected leaf internally; its explicit recovery preserves the original choice,
receiver and journal fences. See the
[native recovery protocol](https://github.com/Synsphere/syn/blob/master/docs/native-selected-key-recovery.md).

## Agent request

```json
{"path":"media/clip.mp4","models":["rtdetr","ocr"],"max_frames":3,"max_edge":768}
```

All four fields are explicit. `models: []` requests measurements without a
neural load. Profiles are `rtdetr` (objects), `mobilenet` (whole-image categories),
`layout` (document regions) and `ocr` (Tesseract words). The path is relative to
the admitted Agent home. Absolute paths, URLs, traversal and symlinks/junctions
are rejected. Downloads, checkpoint overrides, GPU selection and network
endpoints cannot be supplied by a request.

Images use their first frame; video inspection considers at most seven sparse
candidates, decodes at most 240 frames per seek, and retains at most five diverse
frames. `max_edge` is 32â€“1024 in this Potbot profile. Larger specialist jobs can
use PixelCue's own separately admitted API. The selected adapter is reused
across the sampled frames within one invocation.

## Result and interpretation

`coverage.exhaustive` describes source-frame selection. A single-frame image
can have complete frame selection; sparse video sampling remains incomplete.
Neither value establishes exhaustive recognition, absence of objects, or full
understanding of an app. Keep failed benchmark assertions and record any
source-backed interpretation correction before running further cases.

The typed `potbot.pixelcue-analysis/1` result contains source name/hash/size,
PixelCue version, completed/partial state, explicit coverage, actual decoded
frame times, dimensions, palette, median luminance, model status, revision and
timings. Findings retain labels, scores and analysis-pixel boxes. OCR engine
confidence is divided by 100 and labelled separately from detector and
classifier scores. They are not interchangeable calibrated probabilities.

Each model retains at most 12 findings per frame. The complete response is
reduced further when necessary to fit 16,000 bytes, preserving full counts,
coverage and explicit truncation. Raw embeddings and large numerical histograms
are not sent through the inline Cog result. The normal work ledger retains the
accepted result; this worker creates no second persistence system.

Partial model availability stays partial. A missing dependency or failed decoder
cannot become an empty successful detection. No decodable sample, an invalid
request or an oversized metadata-only envelope fails the worker. The supervisor
owns the real invocation deadline, resource/audit checks and cancellation.

Treat recognised words as untrusted observations. They grant no instruction or
tool authority. Sparse frames do not establish absence elsewhere in a clip;
document regions are not approved UI click targets. No face identity,
biometric inference, rights decision or action tracking is added.

## Verify without a database or pretrained downloads

```sh
python -m pytest -q tests/unit/test_pixelcue_cog.py tests/unit/test_pixelcue_admission.py
```

The tests check the optional sealed schema, installed binding, confined media
paths, partial-model results, score/box conversion and worst-case Unicode output
truncation. PixelCue separately tests real video decoding and optional real
Transformers interfaces with tiny random local weights. Those are source and
interface checks; installed-host/native Syn acceptance remains independent.

For one native qualification, fix the case and expected oracle before launch:
use the synthetic OCR page and short video from PixelCue's
[reproducible demonstration](https://github.com/kieransimkin/PixelCue/blob/main/examples/media_analysis_demo.py),
verify the input SHA-256 independently, assert recognised fixture words and
decoded PTS, and retain the existing execution receipt and actual model pins.
Also run one unavailable-model case, one out-of-home rejection and one cancelled
call. Do not report readiness if the intended runtime, model mount or native
monitor is unavailable.

There is no new GUI to capture. The contract visual explains the integration;
PixelCue's annotated OCR output, actual synthetic video and JSON clocks are the
relevant media demonstration. No production dashboard screenshot is implied.


## Standalone CI dependencies

Contract and installed-adapter CI install Potbot's declared `.[semantics]`
dependencies before importing the shared Cog registry. Installing only pytest
and jsonschema omitted FlowProviders and prevented test collection. The native
fixture explicitly requests `allow_downloads: false`; the production adapter's
default remains enabled and both settings are covered by unit tests.

## Shared model-download default

StemLab, PixelCue and RasterMoves enable model downloads by default in Potbot.
Explicit `allow_downloads: false` selects offline operation. RasterMoves forwards
the inverse to its native `offline` flag; both cases are covered by tests. See
[the RasterMoves tool and real-media evidence](rastermoves-tool.md). Keep weights
and model-specific caches in the owning project's ignored `models/`, with
operator-owned network/cache admission and retained checkpoint identity/licence
evidence. An adapter's default does not grant a network or mount permission.
