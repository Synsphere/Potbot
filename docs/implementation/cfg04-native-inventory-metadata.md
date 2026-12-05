# Model file sets and installed tool details in the Python GUI

Open **Models** or **Tools** in the Python desktop and choose **Refresh**. The
selected workspace's existing backend inventory now adds bounded metadata to
its file and package observations. Use the second filter for a file format,
incomplete shard sets, console commands or GUI commands. Search also matches
the metadata shown in the details pane. Drag the divider to resize that pane.

![Model configuration and an incomplete shard set in the native GUI](../images/native-inventory-details-models.png)

*Actual Qt 6.12 offscreen capture on Windows, 28 November 2026. Workspace IDs,
timestamps, model files and configuration declarations are explicit fixtures.
One of two declared shards is present. No model was loaded.*

## Configure the managed Home inventory

Choose **Configure local inventory…** on Models or Tools in the Python GUI.
Browse to a workspace-bound `potbot-local-inventory/v1` JSON profile, review its
project directory and model/package roots, then approve **Save selection**.
Changing the path clears the review. Cancel leaves the service configuration
unchanged. A concurrent configuration or profile change requires a fresh review.

![Native review of a temporary inventory configuration](../images/native-inventory-configuration.png)

*Actual Qt offscreen widget with a synthetic project, profile and workspace.
The dialog shows the reviewed selection before Save. Functional tests separately
use real temporary profile files. This image demonstrates no production profile,
model scan, package import or service restart.*

This control is available for this installation's native Home connection.
Inspecting another workspace continues through its existing inventory API; its
operator selects the backend's profile. The desktop does not send filesystem
paths through HTTP or reconfigure a different inspected machine.

The native service retains `inventory_profile` alongside its existing settings
and passes `--inventory-profile` to the API on its next start. Saving does not
restart the service or change the running API's roots. Refresh after the next
start to observe the new selection. **Disable local inventory observations**
clears the selection for the next start and restores the explicit
`not_configured` state; it does not remove files or establish an empty machine.

The same native configuration owner supports:

```sh
potbot service inventory --profile /absolute/path/inventory.json
potbot service inventory --disable
```

New installations can use `potbot service install --inventory-profile FILE`
with their existing installation arguments. The profile's workspace must match
the service. Existing installations without this optional field remain valid.
All other service settings and native credentials are retained.

A profile selects existing directories, for example:

```json
{
  "schema": "potbot-local-inventory/v1",
  "workspace_id": "YOUR_EXISTING_HOME_WORKSPACE_UUID",
  "project_root": "/absolute/path/to/owning-project",
  "node_label": "This project backend",
  "model_roots": ["models"],
  "tool_roots": [".venv/lib/python3.12/site-packages"]
}
```

Replace the workspace and paths with actual existing values. On Windows a
typical explicit package root is `.venv/Lib/site-packages`; JSON project paths
may use forward slashes. Model roots stay under the owning project's `models/`.
Selection reads at most the bounded profile, without scanning directories.
Runtime health, qualification and task permissions remain separate observations.

The widget tests retain review captures and verify approval, cancellation,
selection invalidation, foreign-workspace denial and concurrent-change refusal.
The service test checks actual bounded metadata inspection and API command
propagation. A video of the production native dialog remains unavailable while
supported Windows capture is failing; this static fixture capture explains the
controls. Generated artwork would add no implementation evidence here.

## Model details

For GGUF, Safetensors, ONNX and PyTorch `.bin` file observations, an adjacent
`config.json` can report model type, architecture names, dtype, context tokens
and quantization method/bits. These are directory declarations; they do not
attest that a particular file has those properties.

The reader supports `model.safetensors.index.json` and
`pytorch_model.bin.index.json`. It deduplicates the declared shard filenames,
then checks their regular-file presence without opening payloads. Details show
the present/expected counts and up to sixteen missing or unavailable filenames.
An existing file absent from the index is labelled **not listed**. If all
payloads are missing, the index itself remains visible with an explicit
index-only observation; its byte count belongs to the index, not the weights.

**Complete** means that the index's named regular files were observed. Hashes,
tensor contents, size consistency, loading, runtime health and task permission
remain separate checks. A truncated, malformed, unavailable or absent index
never becomes a complete file set. GGUF headers are not read in this increment.

## Tool details

![Declared Python dependencies and command names](../images/native-inventory-details-tools.png)

*Actual Qt fixture capture from the same Windows acceptance run. The package
headers and entry-point file are real temporary files. No package was imported,
command resolved or process launched.*

Python distribution observations retain their package name/version and now show
the declared Python version range, dependency names and console/GUI command
names. Dependencies are deduplicated and normalized; versions, extras and
environment markers are not evaluated. A declared dependency may be optional
or unavailable. Command declarations do not prove that an executable is present.

Only the public headers in `METADATA` and command names from
`entry_points.txt` are projected. Package descriptions, dependency URLs,
entry-point targets, `direct_url.json`, arbitrary plugin sections and package
code are omitted. Duplicate or malformed entry-point records cannot add commands.

## Inspection boundaries and API compatibility

The native operator still supplies the existing workspace-bound
`potbot-local-inventory/v1` profile to the backend. Its project-relative model
roots must be under `models/`; package roots are explicit. Refresh does not
discover other projects or caches, accept caller-supplied paths, download,
import code, run version commands or contact model/runtime endpoints.

The existing 2,000-entry, 100-observation, four-level and two-second scan limits
remain. Metadata has a shared 1 MiB read allowance and 2,048 bounded inspection
operations. Configuration JSON is at most 64 KiB, a shard index 256 KiB, and
package/entry-point reads 16 KiB each. File sets have at most 256 distinct shards;
dependency and command lists are capped. Limit exhaustion remains visible.
Nonregular files and symlink/reparse metadata are refused; the reader checks
opened file identity and modification state before returning observations.

The existing `GET /v1/ui/inventory/models` and `/tools` routes add an optional
`metadata` object with schema `potbot-inventory-details/v1`. Old responses still
work in the native client, and the existing web projection ignores these extra
fields. Responses retain a 384 KiB body budget inside the existing 512 KiB
client limit; an omitted remainder is marked as a bounded subset. Existing row
IDs, origins, qualification and permission facets remain.
The native client validates counts and allowlists every field before displaying
it. Metadata cannot promote an observation to runnable or authorized.

The [native acceptance workflow](../../.github/workflows/native-settings.yml)
requires real Windows/Linux Qt interaction and a disposable PostgreSQL-backed
Qt-to-HTTP journey. It retains JUnit, actual captures and the scoped API receipt.
These fixtures establish the inspection and presentation contracts, not a
production host inventory or inference qualification. Static captures explain
these inspection panels; no demonstration video is claimed from the offscreen
test surface.

Registration, reviewed installation, load/qualification probes and tool upgrades
continue through their existing native owners and remain later configuration
increments. See the [native settings guide](cfg02-native-python-settings.md) and
[live configuration and node controls](cfg03-live-configuration-and-node-controls.md).

The file formats follow the primary specifications for
[Transformers sharded checkpoints](https://huggingface.co/docs/transformers/v4.57.6/en/big_models),
[Python core metadata](https://packaging.python.org/en/latest/specifications/core-metadata/)
and [entry points](https://packaging.python.org/en/latest/specifications/entry-points/).
