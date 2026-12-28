# Managed runner owner publication

The Windows Home supervisor creates a fresh local publication epoch and one
Ed25519 key per explicitly provisioned managed Ollama runner. The signing key
is passed only to that runner's own manager process; the API, worker and atomic
scheduler receive only the public trust roster. Common/inherited placement-key
settings are scrubbed. The isolated Ollama child environment never inherits
this signer. If publication prerequisites are unavailable, the legacy runner
listener may still start but cannot claim a usable owner pin.

Each manager captures the verified runner configuration before launching,
rechecks source manifests, startup binary/store and policy generation profiles,
then signs the actual child process birth/image/digest and fresh manager nonce.
It publishes atomically to the user-local private runtime directory under a
new epoch. When the child exits (including exceptions), it writes a signed
revocation record. Missing exact generation configuration, changed policy or
profile, binary mismatch, or unavailable signing cannot create a positive owner
receipt. No model is loaded by this manager.

`OwnerResolver.from_environment()` verifies the per-port public signature,
current epoch, exact runner endpoint/device, bounded strict receipt, and live
actual process birth/image. A stale PID, foreign key, modified signed payload,
wrong port/device, revoked record, or missing/untrusted signer returns no owner.
The owner-bound transport separately validates the binary digest, actual
established server-side TCP tuple, and pin before sending any bytes. Signed pin
contents are local control metadata, not tray notifications or model input.

The per-launch keys are memory/child-environment scoped. This protects readers
from being able to forge manager records merely by writing the local directory.
It is not a security boundary against a compromised operator supervisor or
malicious software with the same user's process-memory privileges. The runtime
root is local operator storage, not a shared model repository. A future service
cleanup may remove expired epoch receipts only after verifying they are not the
current supervisor's epoch; there is no broad disk cleanup here.

## Remaining production work

The service now supplies authenticated pin publication/resolution plumbing only.
It does not yet build an active `PlacementCoordinator` for production. A real
`Authority` must use the signed resolver and exact receipt/policy/resource
checks, prove current runner idleness/allocation state and previous owner child
teardown. The managed listener must admit generation only with the correct
active lease and prevent untracked work; a bare loopback port and a current
signed identity do not by themselves prove no unrelated client is dispatching.
All qualification and live workers need the same admission/placement ledger,
resource observations, and generation lease boundary before automatic loading
and unloading can safely replace current behavior. UI progress may be connected
via `progress=notify_model_residency` once the coordinator is active; it remains
indeterminate because model load percentages are not measured.

Tests exercise per-port signer separation, public-only worker environments,
manager startup pin publication/revocation using harmless process fixtures,
actual signed process receipt verification, tampering, stale identity, foreign
key and epoch rejection, and transport/coordinator regression coverage. No live
service restart, model operation, or qualification job occurs.
