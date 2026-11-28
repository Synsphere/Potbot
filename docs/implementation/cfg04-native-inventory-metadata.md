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
