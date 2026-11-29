# Moving the managed WSL disk

Potbot can retain an explicitly reviewed move of its existing Windows-owned WSL2
distribution to another fixed local volume. The Windows operator root and DPAPI
vault stay in place. The distribution name, registration identity, Linux paths,
Syn identities, selected controller and workspace data remain the same.

```mermaid
flowchart LR
    C[Existing Windows operator root and DPAPI vault] --> R[Same pinned WSL registration]
    R --> Z[Reviewed disk location on another local volume]
    Z --> L[Existing Linux filesystem and identities]
```

*Storage contract illustration. It is not evidence that a particular disk was
moved or that native jobs passed. Private credential prompts are not captured.*

The default remains the operator root's `distro` directory. A different location
requires the explicit `potbot.syn-wsl-storage/1` selection retained in the guarded
host receipt. Merely changing the receipt's `location` or moving a folder does not
admit it. New host instances validate the selection, and every dispatch rechecks
the selection, actual per-user Windows registration and pinned registration ID.
Redirected, network, compressed and encrypted paths are refused. The disk-copy
hash is historical evidence from the offline move; a running VHD changes normally
and is not treated as an immutable image.

## Prepare the cutover

First inventory the actual registered disk, destination volume, producer
lifetimes and required working space. Use the installed WSL command's documented
`--manage <distro> --move <location>` capability. Reconcile every launcher that
uses the host before cutover: older versions deliberately refuse the new location.
Keep the destination outside the Windows custody root and protect its parent ACL
without granting additional access. Preserve a verified rollback copy or snapshot
and the complete original owner receipt.

After the producer pause is authorized, call the trusted Windows operator API:

```python
from hashlib import sha256
from pathlib import Path
from potbot.syn_release.host import WslOperatorHost

host = WslOperatorHost()
owner_sha = sha256(host.receipt.read_bytes()).hexdigest()
move = host.prepare_storage_move(
    Path("D:/Potbot/SynOperator/distro"),
    expected_receipt_sha256=owner_sha,
)
```

This call **changes the host to storage maintenance and blocks new setup and
dispatch**. It is not the read-only inventory step. It stops no producer, copies
no data, changes no registration and unlocks no identity. A stale owner receipt,
an overlapping/existing destination or an unfinished controller setup is refused.
Repeating the same pending preparation is idempotent; a different move is refused.

Pause/drain the admitted Windows producers, stop only the owned distribution,
and verify it is absent from the running-distribution list. Hash the complete
closed source VHD and retain its byte length. Perform the native move, retaining
rollback evidence. Never unregister/reimport the distro or substitute a junction
to make an unexpected registration appear valid.

## Verify and retain

Keep the distribution stopped until the new location has been verified:

```python
ready = host.retain_storage_move(
    expected_receipt_sha256=owner_sha,
    vhdx_sha256=actual_closed_source_sha256,
    vhdx_bytes=actual_closed_source_byte_length,
)
```

Use the actual source measurements. The API verifies the same registered distro,
new location, WSL2 state, complete destination hash and size, and a stable file
identity. It checks for a running distro before and after hashing. Any failure
leaves the host fenced. It performs no stop, copy, import, key creation or reset.

After retention, construct a fresh host instance and verify its dispatch route.
Restart only the reviewed producers and independently verify their health, exact
controller/image selections and retained Syn state. An application catalogue entry
or a successful disk copy does not qualify a native image or ordinary job.
Keep rollback until the agreed verification has passed; remove only the exact
task-owned rollback material when it is no longer needed.

## Interrupted cutover

`host-setup` refuses an unfinished `storage-migration` phase instead of replacing
the distribution or silently marking it ready. Read the actual registration,
disk locations and retained journal before deciding how to continue.

Before a physical move, `cancel_storage_move(expected_receipt_sha256=owner_sha)`
can restore the original host metadata. After a physical move, cancellation is
refused until the operator has restored and independently verified the original
registered location. Do not clear the fence by editing JSON after a failed copy.

The source tests use small filesystem/registry fixtures and no Syn identity.
They verify fencing, stale selection rejection, copy corruption, mutation during
hashing, changed registration and cancellation. Actual platform cutover and native
execution require their own retained evidence. Screenshots of a private prompt
would add no storage evidence; the diagram shows the relevant public contract.
