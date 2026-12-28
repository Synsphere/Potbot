# Managed placement authority and physical observation

The new `ManagedAuthority` regrades exact role/difficulty native quality against
current operator policy, settings, signed manager pin and exact startup/store
profile. Native `load_native_quality` accepts an optional exact runner-version
observer: the managed authority uses the signed, verified same-socket transport
for `/api/tags` and `/api/version`, retaining the bound version observer in the
receipt's current check. The default existing native evidence call path remains
unchanged. No model loading, generation or user prompt enters an authority
check.

An operator must provision an explicit canonical placement floor catalogue.
`FloorCatalogue` rejects duplicate/malformed identities and requires exact
runner/device, model/source-manifest hash, generation configuration hash and
available RAM/free VRAM floors. Example shape (replace the hashes with the
actual model and `content_hash(profile.to_dict())` values):

```json
{"schema_version":1,"entries":[{"runner":{"port":11455,"device":"gpu"},"model":"example:latest","manifest_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","generation_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","ram_floor_mib":12288,"vram_floor_mib":4800}]}
```

CPU entries use `vram_floor_mib:0`. The present Dragon operator proposals are
Nemotron Nano 4B 12 GiB/4800 MiB, Gemma 4 E4B 13.5 GiB/5000 MiB, GPT-OSS 20B
18 GiB/5700 MiB. These are explicitly model/profile-scoped proposed floors,
not universal defaults or permission to load. `spec_for()` creates a candidate
specification from the explicit floor file but does not establish qualification
or actual residency; `permitted()` regrades, and the coordinator requires the
original live placement and generation checks.

`HostPhysicalObserver` obtains real OS available physical RAM and, when
configured, bounded pinned `nvidia-smi` telemetry for one canonical GPU UUID:
total/free memory and compute-process PIDs. No process is stopped or evicted.
The executable's exact local path/digest is checked; the only subprocess
arguments are machine-readable UUID-scoped read queries. Malformed/device-
mismatched data, N/A, stale/unknown resource readings, unknown PIDs, multiple
cold allocations and unavailable process telemetry cause an admission hold.
The independent `AllocationProof` from the cooperating worker/broker must also
prove all allocations accounted and GPU exclusivity; **an empty NVIDIA compute
list or sufficient free VRAM by themselves never authorize a load**. CPU and
GPU can use separate active leases when both independent physical proofs hold.
The test fixture injects fake telemetry and does not run the actual NVIDIA tool.

## Activation boundary

`ManagedAuthority` requires explicit independent callbacks for runner idle and
old-process-tree-gone proof, and a physical allocation proof provider. No
permissive production default is supplied. All local inference and benchmark
workers still need one protected placement ledger and exact active-token
admission at dispatch. The signed owner-bound socket transport prevents
replacement listener substitution, but a raw Ollama listener does not expose
reliable queued/active request state or prove no untracked client is using it.
The owner/broker must fence untracked generation or establish equivalent
verified workload custody before automatic unload or conflicting placement is
safe. Existing default CPU 11438 remains legacy/non-managed; it must be migrated
or explicitly integrated before it can take a managed lease. Uncertain state
remains fenced instead of being guessed from idle time. No production automatic
placement is enabled by this patch.

Tests cover actual owner-bound harmless child version reads, exact native
receipt regrade and version-observer retention, floor/profile/policy mismatches,
signed startup identity, stale/unknown/competing resource observations and
regression of the earlier owner/placement layers. No live endpoint, GPU model,
benchmark workload, user prompt or provider configuration was touched.
