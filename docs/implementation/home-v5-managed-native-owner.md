# Home V5 managed native owner

This is the opt-in Windows host adapter for the packaged creator-qualified
standard verified-only supplied-fact synthesis profile. It is not unrestricted
chat, a new qualification, external action authority, or an operator
qualification requirement. The existing deterministic Home path remains
available when the native owner is not available. No model is loaded during
service configuration or API construction.

The actual Windows Home service starts the API on its configured local host
(usually 127.0.0.1:8765). WSL handles its separate workspace/browser services.
The adapter is intentionally Windows host-only; no unsupported WSL port
forwarding or arbitrary endpoint adoption is permitted.

## Configuration and execution

A trusted local administrator selects a JSON configuration with exactly the
absolute existing paths below. The two directories must be dedicated,
current-user-owned, protected DACL directories with one explicit inheritable (not inherited)
FullControl grant to the current user, not shared/repository storage.

```json
{
  "binary": "C:\\path\\to\\llama-server.exe",
  "gguf": "C:\\path\\to\\exact-model.gguf",
  "private_root": "C:\\Users\\Owner\\AppData\\Local\\PotbotNative",
  "temp": "C:\\Users\\Owner\\AppData\\Local\\ExactQualifiedTemp"
}
```

Configure the existing service on its next start with:

```powershell
potbot service home-creator-native --config C:\path\native-owner.json
# configuration only, does not start or restart:
potbot service home-creator-native --disable
```

The direct Windows `potbot serve` option is
`--home-creator-native-config C:\path\native-owner.json`, with the ordinary
authenticated service arguments. Selecting configuration does not confer an
operator key or permission to perform other activities.

The packaged profile is exact, including real loaded dependency path hashes,
GPU/driver/UUID, environment, tokenizer/template, executable and GGUF bytes.
Merely relocating a binary or environment directory does not establish
equivalence. A different observed profile fails closed and needs separate
creator evidence. The exact qualified environment must already be available;
this adapter does not download, install, deduplicate, modify ACLs, kill other
processes, or fabricate profile observations.

Normal cold and resident resource/ownership guards remain mandatory. The
existing strict publisher guard fences competing known listeners, including
3100 and managed Ollama ports. A standalone local API with otherwise free
resources can use the adapter; the normal multi-component GUI service can
still be held by its frontend/managed-listener occupancy. A future verified
supervisor-owned listener exemption and shared residency arbitration must bind
the exact live PID, birth, image and socket; this change does not silently
allow these endpoints or disable the GUI. Conservative RAM/VRAM override
permissions from the historical benchmark are not reused.

## Per-request lifecycle

For a supported independent verified supplied fact, the adapter obtains the
bundled exact profile, reserves host placement, performs a pinned artifact
and tokenizer check, creates its own suspended Windows native child, checks
actual pre-resume environment and process identity, and assigns a
kill-on-close Job Object. Ready state requires exact live owner-bound health,
independently observed argv, effective OpenMP and loaded modules, startup
renderer and device observations. Only this exact child can be used.

Host admission binds the authenticated actor, operation, exact owner/profile,
source and exact wire. Each operation gets a one-use private directory.
The actual native transaction uses same-connected-socket owner validation,
independent template and tokenize observations, a context fence, and a
durable hash-only intent before a single POST. It checks actual sampling
configuration/trace, exact EOS/no embedded EOG and both owner-bound
detokenizations, matched token accounting and same owner, before persisting
a terminal receipt and rendering the independently verified central slot.
The receipt is a local operation verification record, not a publisher
benchmark signature or release attestation.

A cancellation, invalid/uncertain completion, token boundary failure, lost
owner or occupied endpoint never causes a retry or conversion into an
apparently successful model result. A stable operation identity prevents
replaying previously admitted operations even after manager restart. No
model remains idle after a completed, failed, or unused observation. Raw
native trace stays in the configured private root; the per-operation
journal omits raw request/response content. No unrelated process is stopped.

Synthetic integration tests exercise the actual authenticated API and
managed collector/lease/receipt logic with mocked native socket/OS
observations, including invalid terminal and replay. Separate harmless
Windows process tests exercise actual protected ACL and suspended child Job
Object kill-on-close; these are not actual live model/service acceptance.
