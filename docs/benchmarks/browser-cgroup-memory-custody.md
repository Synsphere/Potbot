# Browser memory controller custody regression

Live acceptance on 25 December reached the configured native Xpra service,
attempted one controlled Chromium application start, and reconciled an
indeterminate exited session without navigation or account access. Its exact
scoped worker receipt recorded startup_collector / startup_failed. The
matching privileged scoped-worker journal identified the underlying rejection:
Browser memory controller is not root-owned.

Read-only inspection of the active Xpra leaf under the same systemd delegated
keeper verified uid 1000/gid 69 on the directory and its memory.max,
memory.swap.max and cgroup.procs files, mode 0644 on the files. The keeper
parent's memory.max was root-owned. This accords with the operator-created
delegated leaf, not arbitrary path permission drift.

The broker already accepts an authenticated configured operator, derives one
UUID-named canonical leaf under the delegated cgroup root, verifies identity
and emptiness, and binds a directory descriptor. For the exact expanded
browser recipe only, it now verifies the cgroup2 mount/device, canonical
protected root, delegated owner, non-writable mode and empty leaf, then takes
root ownership of the two verified kernel memory-control descriptors. It
checks descriptor identity and root custody, reconfirms emptiness, applies
the unchanged 2 GiB resident / zero-swap ceilings and rechecks leaf identity
before exec. No arbitrary path, populated leaf, general tool, guest mount,
or untrusted owner is adopted. Root-only control checks remain unchanged.
No live cgroup was repaired or changed as part of this diagnostic.

The regression uses isolated descriptor fixtures with mocked kernel identity,
checks exact file names, bounded root ownership transfer, no transfer for
ordinary commands, wrong device/owner/mode refusal, and empty-leaf fencing.
### Isolated Linux kernel proof

The exact patched browser-memory module was also executed under the installed
trusted root Python on an existing disposable qualification WSL distro with
its own delegated keeper. The test created one new empty UUID leaf as the
delegated uid 1000 / gid 69 and verified both kernel controls were initially
owned by that user, mode 0644, value max. After root-broker provisioning and
enforcement, both were uid 0 / gid 0, mode 0644, with memory.max 2147483648
and memory.swap.max 0. The delegated identity independently attempted to write
each control and both writes were denied. Readback remained identical; the
leaf stayed empty and exact cleanup succeeded. Native process exit 0.

This proves the root-only Linux kernel control mechanism on the disposable
runner; actual signed supervisor deployment, whole browser launch and release
qualification remain outstanding. No live managed cgroup, mount or service was
modified. The patch alone is not a live browser success.
