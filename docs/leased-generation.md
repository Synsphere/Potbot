# Request-bound managed generation and demand switching

This change implements the first opt-in production execution participant for
managed local models, with an actual signed owner-bound same-socket generation
path. It does **not** enable this participant by default in the installed Home
service or change the existing legacy provider behavior.

## Dispatch and settlement

The router supplies the exact model, node specialization and difficulty from
its actual classification and operator qualification/floor policy. The
placement scope pins the runner/device, manifest, effective generation profile,
role, difficulty, and cold RAM/VRAM floors. A `ProviderRequest` does not itself
carry role or difficulty, so the adapter never infers approval from a model
name. The opt-in Home route retains an internal exact role/difficulty/identity/
scope requirement; missing or changed requirements cannot fall through to raw
local inference.

`ManagedGenerationParticipant` uses the existing Ollama request-body and
completion validation plus the original provider authorize/variant and job
before-load/before-dispatch callbacks. It acquires a qualified placement lease
and verifies current owner, native quality, exact tags and measured residency.
Immediately before sending any actual generation bytes on the same verified
TCP connection, it transactionally consumes the lease once and writes a
`dispatching` receipt bound to the explicit node role/difficulty and an HMAC
of the exact request fingerprint and placement scope. The ledger never stores
raw request text or an unsalted prompt hash. A token cannot authorize a second
dispatch, a different task scope, or another request settlement. A known-unsent
failure settles as unsent; a possible-send failure remains uncertain. A verified
terminal response and original post-generation residency checks are required
before marking terminal and returning provider events. Settlement retries only
for a busy mutex, with bounded backoff; inference is never replayed by that
retry. A process loss leaves a durable fence until independently reconciled.

The placement-only public owner transport still allows no prompts. Its internal
same-socket exchange is used by the scoped generation participant after policy
and lease checks. Every receive obeys a single absolute monotonic deadline and
checks cancellation. The server-side established tuple and process incarnation
are rechecked after lease consumption before any generation bytes can be sent.

## Demand-bound switching

An opt-in candidate supplier can make exact native-quality/floor-pinned managed
candidates available at actual Home execution even when cold. They are not
reported as resident by discovery, and listing them performs no model load.
The participant can reclaim only a coordinator-owned, independently proven idle
allocation conflicting with a specifically requested and freshly qualified
new target. It verifies the old/current owner and proposed target owner and
checks actual post-unload resource eligibility; it never assumes that freeing
one model guarantees that the next fits. Immediate requested switching is
separate from the normal minimum idle age. No active, uncertain, unowned or
untracked resident model is evicted. Warm reuse does not reload. CPU is never
used as a silent GPU fallback.

## Production assembly boundary

`OpenAICompatibility` optionally accepts `managed_participant`, an exact
`placement_spec_for(model, role, level)` resolver and a `managed_candidates`
supplier ordered by the actual router's preference. `HostedProviderClient`
accepts the same participant with a request-scoped exact spec resolver. When
opted in, an absent or mismatched spec holds rather than using raw local HTTP.
Remote and non-opted-in existing provider compatibility are unchanged. Managed
fork execution is intentionally not enabled until all branches can be admitted
atomically with one resource/lease plan; a partial fork is not an acceptable
substitute.

The live service still needs a proven exclusive-workload broker/idle/process
teardown observer, operator floor config, shared private ledger and real
physical allocation accounting wired into the signed manager/authority. It
must exclude or enroll every untracked raw load/generation path before opting
in. Bare Ollama listen endpoints do not alone provide authenticated queued or
active-request custody. A distinct explicit synthetic benchmark admission
policy is needed for unqualified models, so production role evidence does not
become a prerequisite for collecting qualification evidence.

Current direct paths requiring integration or an explicit read-only/nonlocal
classification:

- Home OpenAI compatibility and `HostedProviderClient` have the new opt-in hook.
- `models.hosted_gateway` job execution needs frozen exact per-job node
  requirements and shared participant assembly; provider request lacks role/level.
- `models.coding_agent` directly calls `ollama_cpu_events`; it must adopt the
  same claim with an exact coding requirement rather than a separate loader.
- `evaluation.routing_discovery.measure` idle native qualification and
  `agentic_model_transport`/`qualification_queue`/deployment/fork/cascade/
  selector/replay harnesses need the explicit synthetic benchmark grant and
  shared resource claims, with exact role/profile and receipts preserved.
- `scripts/benchmark_agentic_models.py`, `scripts/benchmark_home_rechecks.py`,
  `scripts/benchmark_browser_adaptive_workflows.py` and
  `scripts/browser_gui_model_controller.py` need equivalent participant adoption
  or explicit exclusion; do not allow external/manual runners to be silently
  claimed by the coordinator.
- Existing default legacy CPU 11438 is not an independently signed managed
  runner. Migrate or explicitly isolate it before production managed admission;
  no silent raw CPU fallback is allowed in the opted-in path.

Tests include two actual harmless fake Windows server processes with signed
owner pins, synthetic allocation custody, staged cold proposal→warm reuse→
verified idle unload→cold synthesis, the actual opt-in Home/client execution
path, per-node receipt scopes, missing qualification/scope, unsent cancellation,
unknown send fencing and one-use token checks. Existing OpenAI compatibility and
hosted provider tests run unchanged. No live model endpoint, GPU allocation,
benchmark workload, service restart or provider settings were touched.
