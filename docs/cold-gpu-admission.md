# Cold native GPU admission prerequisites

The automatic router continues to require a verified, already resident GPU
model before any inference. An idle managed listener alone is not enough.
A native qualification receipt is quality evidence, not a memory reservation.
Neither `Discovery.scan()` nor `Discovery.current(live=True)` changes here.

`evaluation.gpu_cold_admission.inspect_cold_native()` independently regrades an
explicit model/role/difficulty against the exact managed runner profile,
manifest, native trust pin, runner version, and generation configuration. It
requires the caller's independent listener ownership check and never generates
or loads the model. A cold receipt stays in a separate type, never in the live
candidate catalogue. `cold_hold()` compares generation-pinned operator floors
with a fresh physical snapshot and still does not authorize dispatch. Unknown,
competing, stale or mismatched state is held. A successful gate is not proof
of placement. Evidence is checked before the physical snapshot, which must be
no more than two seconds old; configuration and evidence must be refreshed
again before any future actual dispatch.

`models.gpu_placement_reservation.reserve_gpu_placement()` is a nonblocking
Windows Global mutex, shared across participating Potbot processes. Tests
exercise real cross-process contention and release. An unavailable or abandoned
mutex defers the attempt. This mutex does not serialize unrelated applications
or legacy benchmark workers that do not take it.

## Remaining coordinator requirements

1. Prove exact running managed endpoint ownership, including server PID and
   creation identity, binary path/digest, supervisor ownership, and unchanged
   startup configuration. Do not trust an occupied port or an HTTP response
   as ownership evidence. Recheck ownership when performing placement.
2. Adopt the same reservation in all GPU qualification and production placement
   paths. Keep it through model loading, residency verification and the
   allocation/dispatch boundary; ensure long-lived inference/benchmark claims
   prevent conflicting placement. Do not silently use CPU or unload unrelated
   models. A timeout or process crash is not evidence that loading stopped.
3. Bind explicit operator-defined cold-start RAM/VRAM floors to the exact
   model source digest and the effective generation-profile content hash.
   A fresh host observation must cover the configured GPU device and every
   participating runner, without assumptions about unknown occupancy. Actual
   free device memory alone does not prove no other process is allocating.
   If the required observations cannot be established on the host, defer.
4. Only after the above gates and an exact required role/difficulty pass,
   issue a bounded zero-user-content load to the verified local endpoint with
   exact generation options. Require a confirmed load response, then the
   original provider and `Discovery.current(live=True)` placement checks,
   including digest and minimum VRAM fraction. Any ambiguity fences dispatch.
5. Refresh policy, qualification trust, settings and placement before the
   actual user request. Keep cold inspection outside periodic qualification
   probing and recommendation/UI reads so they cannot load models. The live
   selector must never return the cold evidence type or claim it is resident.

The intended initial operator thresholds for the present measured Dragon
profiles are available physical RAM/free device VRAM respectively:
Nemotron Nano 4B 12 GiB/4800 MiB; Gemma 4 E4B 13.5 GiB/5000 MiB; GPT-OSS
20B 18 GiB/5700 MiB. These are proposed measured starting floors, not
universally safe defaults or permission to load; local policy must explicitly
pin them and re-evaluate the actual workload and hardware.

This prerequisite intentionally does not provide automatic preloading, issue
an `/api/chat` request, modify service startup, or loosen any residency gate.
