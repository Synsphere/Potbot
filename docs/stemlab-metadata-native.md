# Native StemLab metadata-only deployment

The existing StemLab analysis Cog remains non-idempotent because sonic analysis
can create scratch files and pitch can populate caches. This separate profile
is deliberately **read only** and does not grant those operations. The request
binds a physical relative audio path to its already approved SHA-256, and the
worker refuses extra flags, absolute/traversing paths, links, changed bytes,
non-regular files, oversized media and unsupported channel/rate/duration.
The exact source descriptor is held over digest and metadata inspection.
The result includes only source identity and metadata, not audio, lyric or
timing data. No model, downloader, service credential or network is required.

## Build and selection

The dedicated `stemlab-metadata-v1` image build is separate from the ordinary
system image. It uses the existing signature-verified system base, exact
Linux/amd64 CPython image digest, six exact public package wheel SHA-256 pins,
and deliberately installs the metadata dependency subset without Torch.
The fixed worker is smoke-tested against a synthetic silent WAV under an
unprivileged user, without network. CI validates pull requests and manual
build-only runs using a read-only token. A separate publish job is skipped
unless `publish=true` is explicitly selected on main; it publishes exactly the
tested OCI archive, verifies the archive and registry manifest digest and only
then signs the immutable variant.

For an independent build-only check after the workflow is merged:

```sh
gh workflow run stemlab-metadata-image.yml --repo Synsphere/Potbot --ref main -f publish=false
gh run list --repo Synsphere/Potbot --workflow stemlab-metadata-image.yml --limit 1
```

Inspect the run and its `stemlab-metadata-build` artifact. Build success is
not a deployed or host-qualified image; do not select its unsigned digest.
Only when publication has been explicitly approved, dispatch the same workflow
with `publish=true` on main and inspect the signed `stemlab-metadata-image`
artifact.

After successful build/publication, use the **actual** signed image's digest
and source commit (not sample hashes) in the administrator-owned existing
`sandbox-image.json` selection for a dedicated workspace:

- `profile`: `potbot.sandbox-image-selection/1`
- `workspace_id`: actual registered workspace UUID
- `variant`: `stemlab-metadata-v1`
- `source_commit` and `image_digest`: actual signed image identities
- `pixelcue_models_root`: null; no model mount override is needed.

The existing image verification, qualification and native manifest builder
pin the exact fixed executable under `tool_entrypoints`. Do not edit a signed
rootfs, set arbitrary image paths, migrate another live workspace's image or
reuse a broad analysis grant.

## Native profile/admission

Add only this operation to the dedicated administrator-reviewed profile, with the
actual approved repository digest and wall budget:

```json
{
  "operation_ref": "syn://thing/potbot-stemlab-metadata-v1",
  "entrypoint": "/usr/local/libexec/potbot-stemlab-metadata",
  "input_type_ref": "syn://type/potbot-stemlab-metadata-request-v1",
  "output_type_ref": "syn://type/potbot-stemlab-metadata-result-v1",
  "repository_digest": "<actual repository digest>",
  "max_wall_ms": 60000
}
```

This is not a complete profile or a grant. Use the existing registered Agent,
actual workspace/image/qualification pins, current task, budget, live Syn mesh
and persistent READ capability with exact installation and source bindings.
The worker accepts no arbitrary arguments. The distinct metadata semantic
catalogue retains historical analysis catalogue identity. Both the native
job preflight and the sealed worker reject broader requests before execution.

The native companion must be explicitly assigned to `cog.execute`, using the
existing closed hosted policy and the administrator-owned native Cog profile.
Follow the existing [private controller storage contract](pixelcue-tool.md#production-job-registration):
the Windows workspace store, if required, exists only in a private controller
namespace and is not a guest mount. Stage only the explicitly approved source
as an ordinary single-link Linux-owned file in that registered Agent home,
verify its hash, then submit the exact digest-bound metadata request. Do not
copy the user's broader release directory into the sandbox or relax the scoped
launcher, telemetry, identity, lease, grant or no-Windows-filesystem checks.
A service restart or production image selection is an explicit separate action.

## Actual incremental evidence

A disposable non-root Linux Bubblewrap proof installed all six exact pinned
wheels offline from verified public package bytes. Its final mount probe
reported no Windows filesystems and only loopback networking; the first broader
library bind had exposed a WSL driver share and was refused. Narrow native
interpreter/library binds corrected the test without relaxing isolation.

The actual StemLab 1.18.1 worker inspected a locally generated silent stereo
WAV from read-only Linux storage; exact sample count, rate, channel count,
duration and source digest matched. Wrong digest, traversal, extra pitch
parameter and symlink cases all failed; original bytes remained unchanged.
Exit 0. This proof does not establish the signed image build, installed native
Cog grant, audited production supervisor dispatch, model selection or full
release workflow execution. Those remain separate acceptance stages.
