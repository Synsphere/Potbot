# Bounded WSL core dependency retention

Every source revision previously received a new full copied Python environment in
`/var/lib/potbot/core-source/<source-sha256>/.venv`. Copying preserves the
root-owned service group and avoids cross-trust links, but retaining every
materialization increases the host VHDX. A half-finished copy may also consume
substantial space. The storage preflight is a prevention measure, not a VHDX
repair.

Normal Windows bootstrap checks the actual volume headroom before WSL setup and
again before the root bootstrap. The guest reports `core-storage-preflight`
before locked dependency sync. It inventories generated source markers,
ownership, actual allocated environment bytes, and live process references.
It keeps the current source, the newest prior known environment (rollback),
all active sources, and all unknown or unsafe paths. It bounds new full
materializations to three, and requires both observed host and guest free space
to cover the estimated remaining copy plus a 1 GiB reserve. This is an estimate,
not a guarantee against concurrent allocation, guest package installation,
or a host disk filling during the copy.

Normal startup does not delete older environments or malformed environments.
A same-source valid partial environment can resume using the existing locked uv
cache when sufficient headroom is available. Invalid layout requires explicit
reconciliation; dependency pins, service ownership and copy semantics do not
change.

## Maintenance

Stop Potbot's services and verify the exact managed guest is accessible. Read
the preflight JSON; review only the listed `candidates`, leaving current,
rollback, active and unknown materializations untouched. After explicit operator
authorization of the exact candidate hashes and plan digest, guest root may run
the exact current source's `core_source_retention.py` with the original
`--current`, `--service-gid`, and measured `--host-free-bytes` arguments,
plus `--approve-plan-sha256 <digest>` and a repeated
`--delete <source-sha256>` for each selected candidate. The tool requires a
fresh matching plan and rechecks process references and filesystem identities
under the same bootstrap lock before removing only each reviewed .venv.
It preserves the source tree, markers, caches, workspaces, and evidence.

Guest deletion does not promise immediate host VHDX shrinkage. Any VHDX repair or
compaction is a separate explicitly scoped operation; never rerun bootstrap against
a known damaged or inaccessible virtual disk.
