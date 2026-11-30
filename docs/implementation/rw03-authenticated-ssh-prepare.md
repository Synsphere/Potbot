# Authenticated SSH inspection and native Prepare

In the Python GUI, open **Workspace swarm → Set up remote workspace**. Machine,
Workspace and Review retain the shared planning API. The new SSH request and
Prepare controls use the same scoped connection, setup capability and native
credential owners as settings and node controls. Home stays active.

![Actual native Qt preparation result with an original attempt and checkpoint](../images/native-remote-bootstrap-prepared.png)

*Actual Windows Qt 6.12 widget capture, 29 November 2026. The displayed machine,
identities, release pins and native receipts are synthetic fixtures. This image
demonstrates the controls, not an installed production node.*

## Inspect an existing host

Enter the address, port, login user, public Ed25519 host key and matching SHA-256
fingerprint obtained independently. Export **public SSH selection**. It contains
only the node registration and native project root, including the node UUID.
Bind an existing native identity to that exact registration:

```sh
potbot remote-workspace bind-ssh --input remote-ssh.json \
  --identity-file /absolute/path/to/existing-native-key \
  --credential-profile YOUR_NATIVE_SERVICE_PROFILE --confirm
```

Use `--agent-public-key /absolute/path/to/existing-key.pub` instead to select a
key already held by the native SSH agent. The vault stores a bounded identity
reference, not private-key bytes. Changing the address, login, port, pin or node
generation invalidates the binding. The GUI and HTTP API accept no private key.
An encrypted key without an available unlocked agent fails closed.

The native operator processes confirmed requests using its existing owner,
administrator database connection and setup token:

```sh
potbot remote-workspace process-provisioning \
  --workspace-id HOME_WORKSPACE_UUID --owner-principal-id OWNER_UUID \
  --credential-profile YOUR_NATIVE_SERVICE_PROFILE \
  --release-root /absolute/project/.potbot/remote-provisioning/releases \
  --watch --confirm
```

This is an explicit native operator process; the GUI does not start it or promote
an application login to administrator. Ownership must already have been installed
through native bootstrap. Without this process, the GUI reports that a request is
awaiting its native operator.

Choose **Inspect host over authenticated SSH**. A fixed read-only program reports
the OS, architecture, Python version, kernel boot UUID, running systemd status and
free storage at the selected project's nearest existing directory. It makes no
accounts, directories, downloads or service changes. A fresh nonce, exact
registration/root binding and five-minute validity period identify the receipt.
Imported probe JSON remains a planning input and cannot enable Prepare.

OpenSSH uses only the selected node's host key in a temporary known-hosts file.
It disables passwords, keyboard prompts, agent forwarding, proxy commands,
multiplexing and local commands; `-F none` prevents user SSH configuration from
executing hooks. File identities disable the agent. On Windows, the bounded
environment includes `PROGRAMDATA`, required by the native OpenSSH client.
See the official [SSH command](https://man.openbsd.org/ssh.1) and
[configuration reference](https://man.openbsd.org/ssh_config).

## Review and prepare

After inspection, continue to Workspace, select the exact Syn and minimal runner
release pins, and generate the backend review. The first supported platform is
Ubuntu 24.04 x86-64 with Python 3.12+, running systemd and the reviewed disk floor.
Editing the machine/root or importing facts invalidates the authenticated binding;
expired observations require another inspection.

Review the accounts, paths, releases and manifest SHA-256. Open Prepare and tick
the explicit approval checkbox. This queues one immutable request naming that
manifest and the exact protected inspection receipt. The original pure planner
continues to return `apply_available: false`: this new, separately confirmed
operator request supplies bootstrap authority.

Before privileged host changes, the native operator verifies both offline bundles
against all six reviewed payload/manifest/signer-root hashes and Ed25519 signatures.
The installer creates dedicated service/workspace accounts, the project and
`models/` directory, a `models/` ignore entry, the protected controller directory,
and versioned virtual environments. Installation uses hashed requirements,
binary wheels and `--no-index`; it runs no source builds or model downloads.
Existing conflicting accounts, paths or bytes cause a hold.
System-directory ancestors must be root-owned and unwritable by other users.
The installer checks each parent before creating a child; it does not repair
permissions on existing host paths.

The offline release cache has
`COMPONENT/MANIFEST_SHA256/{manifest.json,signature.json,payload.zip}`. The manifest
schema is `potbot.native-bootstrap-release/1`: exact component/version/distribution
and flat file records `{name,sha256,bytes}` for wheels and `requirements.txt`.
The signature schema is `potbot.native-bootstrap-signature/1`, containing a raw
Ed25519 `publicKey` hex string and `signature` hex string. It signs the bytes
`potbot.native-bootstrap-release/1\0` followed by the exact manifest bytes.
The signer-root pin is SHA-256 of that raw public key. The payload pin hashes
the complete ZIP. Syn uses distribution `syn`; the runner uses `potbot`.

Production release owners must supply these independently trusted base-OS wheel
bundles. Existing Windows/WSL release capsules are not converted automatically.
Missing or invalid material blocks preparation; a self-declared catalogue pin
does not establish trust.

The dev24 candidate sizes this contract against the official signed Syn0.11.4
default Linux/CPython3.12 dependency lock, rather than the tiny disposable CI
packages. Its 127 published binary wheels total 156,493,722 bytes (149.24 MiB).
Bounded ZIP-directory observations total 477,653,571 expanded bytes (455.53 MiB).
The [retained material reference](../../tests/fixtures/native-bootstrap-syn-0.11.4-linux312.json)
records the exact lock hash and filenames. These are sizing observations;
complete dependency bytes were neither downloaded nor hash-verified by that
inspection. Fastecdsa2.3.2, python-baseconv1.2.2 and varint1.0.2 still require
verified Linux wheel builds in release CI. No source build runs on the target.

| Capacity contract | Fixed maximum |
| --- | --- |
| Flat files in each independently signed component | 256 |
| Wheel ZIP and file bytes in each component | 256 MiB |
| Combined decoded release files accepted by the Root installer | 256 MiB |
| Encoded SSH command packet, including Base64 and metadata | 384 MiB |
| Expanded bytes in one bootstrap dependency wheel | 256 MiB |
| Top-level wheel identity metadata | 256 KiB |
| Verified installed tree in each component | 512 MiB and 30,000 files |

The ordinary Syn capsule wheel check keeps its existing 128 MiB expansion
maximum. The separately signed bootstrap cache explicitly selects the larger
bound needed by the locked 187,185,493-byte geonamescache data wheel. All archive
path, encryption, symlink, hash, signature, primary-version and exact-lock checks
remain required. Both ends reject excess bytes before accepting prepared state.
The production bundle factory must still verify every source/payload hash,
build the three missing wheels and demonstrate the complete offline installation.
These capacity tests alone do not qualify an installed native runtime.

The bootstrap reader identifies a wheel from its single top-level
`.dist-info/METADATA` record. Nested records belonging to vendored libraries
remain in the original package and cannot supply its identity. This matters for
the signed default lock: Pydantic 2.13.4 has a 109,397-byte metadata record, while
Setuptools 84.2.1 includes twelve nested records alongside its own. The fixed
256 KiB metadata limit is checked before reading that member; missing, multiple
or ambiguous identity records and headers are refused. The
[exact metadata reference](../../tests/fixtures/native-bootstrap-wheel-metadata.json)
retains the independently verified wheel hashes and observed sizes. Wheel, licence and data bytes are
preserved. These fixes require a preview newer than the published dev24 reader.
The bare-OS installer continues to use binary-only hashed pip installation and
`importlib.metadata` for its final primary-version observation.

**Bootstrap prepared; enrollment required** means the retained resources and
installed package trees were verified. Syn enrollment, service activation,
remote transport, tools, models and application windows remain unqualified.
The [RW04 source candidate](rw04-native-connect-use.md) enables Connect after this
retained preparation and adds protected native Use controls. Native enrollment,
installed services and fresh runtime proof still gate actual remote work.

## Reconnect without replaying installation

![Actual Qt controls for reconciling an interrupted original attempt](../images/native-remote-prepare-recovery.png)

*Actual native widget with a synthetic interrupted checkpoint. The attempt,
manifest and checkpoint identities remain visible; resuming is an explicit act.*

The GUI saves the exact confirmed request under its private sibling
`remote-preparation/` journal before POST. A lost reply retains that original
request ID. **Refresh status** uses GET; **Resubmit same request** explicitly
reuses the original review and ID. Restart only loads local reviews.

**Open retained request** restores the exact original review without submitting
anything. **Reconcile original attempt** reconnects and reads its root-owned
checkpoint under the same SQL attempt UUID. If preparation already completed,
it verifies retained account ownership, directories, model ignore rule and
installed package-tree hashes. It does not install again.

If incomplete, review its checkpoint and confirm **Resume original checkpoint**.
A fresh status check must match the exact checkpoint hash before continuing.
An incomplete attempt reinstalls the exact verified offline wheels so an
interrupted package write cannot be accepted merely because metadata exists.
Retained accounts, model permissions and the ignore rule are verified before
the installer records a prepared checkpoint.
Another boot UUID, changed resource, changed bytes or active native lease holds
the operation for reconciliation. Boot changes are deliberately not silently
requalified in this increment.

## Authority and verification boundaries

`POST /v1/ui/swarm/provisioning/requests` requires the existing bearer,
workspace/principal scope, allowed Origin, setup capability and installed owner.
GET collection/status routes are owner-scoped. Requests use the existing
idempotent command ledger. A setup-token HMAC binds each exact review to its owner
and workspace; normal application SQL cannot forge a native receipt.

Migration 60 adds the RLS-protected append-only native event ledger. Migrations
1–59 in both existing lineages remain unchanged. Native progress is bound to
the original command, review hash, attempt, manifest, boot and package pins.
The HTTP service holds no administrative connection or SSH credential.

The focused Windows regression run passes 116 native/settings/planning/authority
cases; a separate 51-case SSH/security/storage run verifies exact proofs, stale observations,
bounded SSH child processes, private journal recovery and real Ed25519 bundle
verification. Required CI additionally runs genuine PostgreSQL/HTTP/Qt acceptance
and real SSH/offline pip preparation on an ephemeral Ubuntu runner. Its generated
keys, owner IDs and tiny signed packages are fixtures. Read the actual CI receipts
before treating those jobs as passed.
The disposable target's standard directory permissions are explicitly secured
before testing. A deliberately unsafe project parent must still be refused
without creating its child; explicit checkpoint resume then uses the same
attempt, and a lost completion reply is reconciled without reinstalling.

This task also authenticated the user-nominated existing LAN host using its
previously pinned key and existing native identity. Only the read-only inspection
ran; production preparation requires a concrete reviewed manifest and available
trusted release material. Private host details remain in the ignored task record.

Screenshots above show implemented widgets. The captioned
[native flow demonstration](../media/native-remote-prepare-demo.webm) shows the
actual widget journey using synthetic receipts; it is not live-host evidence.
Generated artwork would add no implementation evidence here. Manual
screen-reader review and production Prepare acceptance remain separate work.
