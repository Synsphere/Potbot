# RasterMoves native tool

Potbot exposes RasterMoves through the same admitted, supervised tool Cog as
StemLab and PixelCue. It discovers native model manifests and upscales still
images or short videos. The adapter calls the released RasterMoves API; it
does not implement another upscaler or let a request select Python code.

```mermaid
flowchart LR
    Request[Typed request] --> Admit[Controller admission and executable hash]
    Admit --> Worker[RasterMoves sandbox worker]
    Worker --> Native[RasterMoves 0.8.0 API]
    Native --> Models[Project models cache]
    Native --> Output[New media and provenance sidecar]
    Output --> Receipt[Source / output / weight hashes]
```

Contract illustration; the native test evidence below verifies the media path,
not deployment of a production sandbox.

## Discover models

Operation: `syn://thing/potbot-rastermoves-v1`. Input type:
`syn://type/potbot-rastermoves-request-v1`. Output type:
`syn://type/potbot-rastermoves-result-v1`.

```json
{"action":"models","query":"photo"}
```

Discovery reads RasterMoves' bundled and already-cached passive manifests;
it does not fetch the full catalogue or load weights. It returns at most 20
matches with IDs, native scales and recorded licences, plus total count and
an explicit truncation flag. Selecting a particular model for upscaling lets
RasterMoves fetch its native manifest and weights when needed.

## Upscale a still image

```json
{"action":"upscale_image","path":"media/artwork.png","output":"media/artwork-2x.png","model":"4x-realesr-general-x4v3","scale":2,"device":"auto"}
```

Downloads are enabled by default. Set `"allow_downloads": false` for offline
use; the adapter forwards the inverse to RasterMoves' native `offline` option.
The operator must admit any network access and supply a writable project-local
model cache. A request cannot bypass a network or filesystem restriction.
Keep cache mounts under the owning project's ignored `models/`, pin identities
and review checkpoint terms. The worker disables external Python plugins and
desktop tray auto-launch. Native reports retain model/checkpoint identity and
licence evidence; licence metadata is not a new rights grant.

Paths are relative physical files within the admitted agent home. Existing
outputs, sidecars and lock paths are rejected. The output parent must already
exist. Images are saved as PNG so native alpha handling remains available.
Optional `alpha` selects `lanczos` (default) or `model`; optional `tile` is
64–512 (default 256). Devices are `auto` (default), `cpu` or `cuda`, subject to
host qualification. Scale is an integer 1–4 (default 2); aspect ratio is retained.

Input files are limited to 256 MiB and four megapixels; output is limited to
64 megapixels. Native HDR/high-bit-depth restrictions still apply. The existing
execution policy supplies wall-time, resource, task, budget and lease limits.
The source is hashed before and after processing, and the result records the
output SHA-256 plus its native JSON provenance sidecar. Cache and output writes
are declared as non-idempotent effects. After an interrupted run, inspect existing
output before another action; the adapter never silently overwrites or resumes it.

## Upscale a short video

```json
{"action":"upscale_video","path":"media/source.mp4","output":"media/source-2x.mp4","model":"4x-realesr-general-x4v3","scale":2,"allow_downloads":false}
```

Use MP4 or MKV. This is RasterMoves' spatial video upscaler: the source presentation
clock is retained and compatible audio tracks are copied. It does not interpolate
frames or create 60 fps motion from slower footage. Tests use an actual 60 fps
source; lower-rate inputs retain their provenance. Native output is progressive
SDR, 8-bit H.264; alpha/HDR, subtitles, chapters, rotation correction, deinterlacing
and temporal enhancement are outside this mode.

The worker decodes a bounded preflight (at most 1,800 frames and thirty seconds),
then uses one loaded native model. It independently decodes the result, verifies
frame count and timestamps within half an output-container clock tick, and checks
audio-stream count. The sidecar retains maximum timestamp skew and its tolerance.
The native acceptance suite additionally compares the encoded audio packets
byte-for-byte. MP4/MKV codec compatibility remains a native constraint.

## Native acceptance evidence

These images were produced by the actual RasterMoves 0.8.0/ONNX Runtime route
using an authored 282-byte, CC0 nearest-neighbour test graph. They establish
integration, dimensions, hashes and alpha preservation, not the quality of any
pretrained restoration model.

![Synthetic source with transparent colour blocks](implementation/media/rastermoves-source.png)

Source: 128×96 RGBA. Test fixture authored for this integration.

![Actual RasterMoves output with alpha preserved](implementation/media/rastermoves-output.png)

Output: 256×192 RGBA. Alpha is checked against the native Lanczos reference.

[Play the actual 60 fps synthetic video output](implementation/media/rastermoves-output.mp4).
The colour pattern changes across the source frames; the native test checks
cadence, distinct output frames, source timestamps and unchanged AAC packets.
The clip contains synthetic test imagery and a silent audio track.

## Operator installation and tests

Install the reviewed `rastermoves[onnx,video]==0.8.0` worker libraries alongside
Potbot's shared scratch helper in a supported Python 3.12+ environment. Add the
PyTorch/Spandrel backend when that backend is required. Install this worker script
behind an immutable `/usr/local/libexec/potbot-rastermoves` wrapper which runs
the exact script with its interpreter's `-I` flag. Record the wrapper SHA-256 in
the existing native operator manifest. Its argv includes the operator-selected
`/models/rastermoves` cache mount, and all temporary/library caches are routed
to admitted storage. The model cannot provide host paths, a local checkpoint
filename, an executable, a download URL or an external plugin flag.

`install_rastermoves(hash, policy)` installs the exact binding;
`BoundCogRegistry.provenance(rastermoves=True)` selects its sealed catalogue.
The normal native loader and `ExecutionCogRuntime` recognise this profile.
It uses the existing execution ledger, receipts and grants. Other transport
profiles remain separate and keep their original catalogue fingerprints.

The dedicated CI workflow runs Linux/Windows admission tests and real CPU
image/video acceptance. Tests generate their tiny ONNX fixture locally and
download no pretrained weights. Worker package presence, native media tests,
qualified sandbox execution and live deployment remain distinct. No production
sandbox deployment is established by this source change.

Generative refinement, image/video generation, model training and arbitrary
batch/directory processing are not exposed by this bounded upscale adapter.
Those native RasterMoves capabilities can receive their own typed contracts.
