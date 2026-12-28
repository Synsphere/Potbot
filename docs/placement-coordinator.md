# Cooperative local model placement coordinator

The new `models.placement_coordinator.PlacementCoordinator` implements a
shared, durable CPU/GPU placement ledger and owner-scoped inference leases.
It is an incremental component, **not yet activated in Home, hosted provider
execution, or benchmark workers**. Existing cold GPU placement fences remain.

## State and guarantees

- A shared Windows host-wide mutex serializes placement changes and lease
  checks. One private canonical SQLite ledger must be used by every participant,
  not one ledger per benchmark process. SQLite autocommits a synchronous durable
  `uncertain` record before any possibly mutating load/unload request.
- An active lease binds the exact managed listener incarnation, endpoint/device,
  model/source-manifest, generation profile, role/difficulty, and random
  token. A matching idle allocation can be reused only after fresh authorization
  for the new role/level. A stale or changed token cannot settle another lease.
- The caller's independent authority must prove the exact receipt/policy/floor
  pins, authenticated owner, runner idleness and current physical RAM/VRAM.
  The coordinator checks unknown or stale observations, explicit model load
  floors, and other GPU leases; CPU and GPU inference leases can coexist when
  both independent physical resource reservations permit it. No CPU fallback.
- An exact empty-message load uses only the pinned tag and exact `num_ctx`,
  `num_thread`, and `num_gpu` placement options. No user data enters that load.
  Only a confirmed `load` response, unchanged owner, matched manifest and actual
  exact device residency allow an active lease. Before generation a caller
  validates the lease again and must retain the original provider/discovery
  residency and role checks. The production transport must enforce the lease at
  generation dispatch, rather than trusting an old validation result.
- Existing untracked model residency is not adopted. Active or uncertain leases
  are not unloaded. Only the coordinator's verified idle allocation, with a
  separately verified no-active/queued/uncertain-work owner, is eligible for
  an empty-message `keep_alive:0` unload after at least 60 seconds idle. A
  confirmed unload response and empty inventory clear the record. Ordinary
  keepalive expiry can also clear an idle record after verification.
- A pre-claim failure backs off 1, 2, 4, ... up to 60 seconds. A timeout, owner
  change, wrong manifest or mismatched residency **after load intent** does
  not authorize another attempt. It leaves durable uncertainty. A generation
  caller must settle with its exact token and a proven terminal response; if
  settlement is temporarily blocked by the cross-process lock, it must retry
  that settlement, never rerun the inference. Reconciliation after failure
  requires a new independently verified owner, proof the old listener and its
  children are gone, verified idle new owner and empty residency. There is no
  age-based recovery or automatic stop of any third-party process.

## Production activation prerequisites

The `Authority` and `OwnerTransport` protocols deliberately have no permissive
production defaults. An ordinary loopback HTTP response or a PID alone does not
prove ownership, and checking a port before a raw HTTP request has a replacement
race. The supervisor must provide an authenticated owner-bound request channel,
not an unauthenticated arbitrary-port adapter. The owner must serialize or fence
all generation, loading and unloading requests and verify the active token at
actual dispatch. The private host ledger must be operator ACL protected.

Implement a real authority that combines managed binary/store/profile identity,
current role/difficulty evidence (including cold receipt inspection), the exact
operator resource floors, fresh all-participant host/device observations and
actual instance/process-tree custody. The observer must account for active
inference reservations and unknown external GPU activity; free VRAM alone is
not proof of exclusivity. A missing observer is a hold, not an optimistic pass.
All production and qualification workers must use the same ledger and lock;
legacy/raw benchmark runners are not yet cooperating. Keep preflight-only UI
and periodic inventory operations read-only. Admission side effects belong only
at actual execution, not discovery; release and idle reclamation need a bounded
coordinator loop. Do not enable the new API on Dragon until those are verified.

The 16 new tests exercise synthetic owner transport, actual SQLite persistence,
actual Windows global reservation, role/difficulty scope, concurrent CPU/GPU
leases, resource holds, incorrect/foreign residency, changed owner, uncertain
load/unload and owner replacement. They do not contact a real Ollama endpoint,
allocate VRAM, change provider policy, or establish production security bounds.
