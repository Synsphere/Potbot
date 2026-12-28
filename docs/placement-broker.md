# Managed placement: exclusive broker gate

The manager-owned broker now provides an exact one-use path for placement and generation. Durable control intents bind load/unload kind, runner, model and exact zero-content body. Durable dispatch receipts bind the generation wire body by HMAC and the approved role, difficulty and generation profile; the broker does not persist prompts. It denies raw POSTs, duplicate claims, overlapping transmissions and uncertain outcomes. The coordinator retains its separate physical resource and placement checks and only unloads a model whose manager-owned residency is known idle.

The native Windows Ollama owner transport proves process identity and connection ownership. This is necessary, but **not exclusive workload custody**: another process can independently use a bare loopback Ollama API, including requests that may be queued or in flight and invisible to an idle observation. As a result, the native backend is registered for read-only metadata only. No automatic unload, eviction, preload or generation is enabled merely because a listener is pinned or reports adequate space.

A manager-private child stdin/stdout transport is implemented and tested with two harmless fixture child processes and no public model listener. Each registration pins the executable, launch arguments and model artifacts. The child protocol receives bounded JSON-line requests and returns correlated responses; uncertain transport results are fenced. Production runtime registrations are deliberately empty. An independently reviewed and qualified private runtime (or independently demonstrated and enforced OS-level exclusive socket custody for the original runner) is needed before enabling real managed placement. The fixture is not evidence of a real model or GPU qualification. In particular, changing Ollama to a different inference engine requires independent qualification of the effective configuration.

## Explicit service configuration

The optional operator configuration file is `.potbot/managed-placement.json` in the Potbot project; do not enable it until a qualifying exclusive backend exists. Example schema (all paths and pins must be replaced with real verified values):

```json
{
  "schema_version": 1,
  "enabled": false,
  "backend": "native_loopback",
  "floor_catalogue": "C:\\PotbotOperator\\placement-floors.json",
  "nvidia": null
}
```

The backend may be `native_loopback` or `private_stdio_v1`. The floor catalogue uses the documented `managed-placement-authority.md` schema, matching exact runner/model/manifest/generation hashes and physical memory floors. A non-null NVIDIA observation pin includes `binary` (absolute path), `binary_sha256` and `gpu_uuid`. A malformed present configuration holds rather than silently reverting to raw local operation.

The automatic routing catalogue reports `managed_placement` readiness and its reason without launching runners, contacting models or creating a ledger. Strict opt-in propagates to Potbot-owned workers; the service suppresses raw native Ollama launches and legacy local provider dispatch, native evaluation and browser raw model POSTs are denied under that mode. Hosted routes remain governed by their own grants. This is a deliberate fail-closed hold, not automatic switching readiness. Non-opted-in existing behavior is unchanged. Arbitrary third-party processes and old independent benchmark jobs are not made exclusive by this gate; they are never stopped or assumed idle.

Before real activation, register the reviewed production runtime, verify an independent exclusion boundary against external callers, wire the exclusive participant into every managed worker, qualify exact runtime profiles, and exercise the full service with independently observed physical allocations, cancellation, restart and uncertain recovery. Do not enable strict mode in a live installation expecting ordinary local Home chat to continue until these prerequisites are satisfied.
