# Remote workspace planning in the Python GUI

This guide records the pure planning flow delivered in PR 108. The
[RW03 SSH inspection and Prepare guide](rw03-authenticated-ssh-prepare.md)
adds authenticated facts, separately confirmed bootstrap preparation and
checkpoint recovery. The planner's non-mutating contract remains unchanged.

Open **Workspace swarm → Set up remote workspace…** in the Python desktop.
The native workbench implements Machine, Workspace and Review using the existing
remote-workspace planning service. Home remains the active workspace.

![Native remote-machine form with a public host key and expected fingerprint](../images/native-remote-machine.png)

*Actual Qt 6.12 capture on Windows, 29 November 2026. All addresses, identities,
keys and releases are synthetic test records. No remote machine was contacted.*

Enter the SSH address, port and login user, a canonical public Ed25519 server key
and its expected SHA-256 fingerprint obtained through an independent channel.
The planner checks the key/pin match. This comparison does not authenticate or
contact the host. The node-bound credential reference is read-only; the planner
does not select or resolve a credential and accepts no private-key field.

Continue to Workspace. Its generated workspace UUID is a draft identity, not an
admitted workspace or membership. Choose a normalized absolute Linux project root
and a minimum installation-storage allowance. Model weights and framework caches
belong beneath that project's `models/`; the allowance excludes model downloads.

![Native workspace planning with imported facts and immutable release pins](../images/native-remote-workspace.png)

*Actual native form with temporary public probe JSON and synthetic release pins.
The form scrolls to the remaining runner fields. It installs no software.*

Run `potbot remote-workspace probe` on the intended machine and transfer its public
JSON output. **Import host probe JSON…** accepts either that CLI receipt or the
strict observation object, up to 64 KiB. Imported facts always remain supplied
planning inputs. They do not establish the selected machine's identity, freshness
or remote-route qualification. The desktop never substitutes its own host probe.

Select one exact Syn release and one minimal Potbot runner release. Each needs a
version, payload SHA-256, manifest SHA-256 and signer-root SHA-256. These are
reviewed selections; signature and installed-byte verification remain later work.

**Generate backend review** submits the public selections through the existing
workspace API connection. The review lists the proposed native accounts,
controller directory, workspace and model roots, versioned environments and
services. It includes the exact release pins and canonical manifest fingerprint.
Incompatible supplied facts produce explicit requirements to address.

![Native backend review of proposed resources and remaining preparation gates](../images/native-remote-review.png)

*Actual backend-derived Qt review using a fixture HTTP transport. “Planned” and
“Not applied” are deliberate states. The tree and requirements pane scroll; the
full public selections are retained in the reviewed input.*

**Save reviewed plan locally** retains an immutable public review under the
project's private `.potbot/desktop/remote-planning/` journal. Resume restores the
original node/workspace identities, facts, paths and release pins for the same
workspace and principal. It sends nothing automatically. Generate another backend
review explicitly before saving or exporting the resumed selections. Editing a
selection invalidates the previous review. Different revisions retain different
manifest fingerprints; the bounded journal retains up to 100 reviews.

**Export planning input…** atomically writes the exact public input accepted by
`potbot remote-workspace plan --input PATH`. The export contains no API bearer,
setup token, database DSN or private SSH/Syn material. Exporting and local saving
do not register a node or create a server-owned provisioning attempt.

Prepare, Connect and Use remain disabled. The existing planner returns
`apply_available: false` and separate false tools/model/GUI readiness. It requires
authenticated fresh SSH inspection, release verification, the reviewed privileged
installer, native Syn custody and remote-transport qualification. The workbench
does not infer any of these from a compatible platform or a saved file.

## API and ownership

`POST /v1/ui/swarm/provisioning/preview` is a thin, non-mutating adapter over the
same `plan_from_value` and `provisioning_manifest` functions used by the CLI. It
uses the established workspace bearer/origin boundary and a normal database
transaction for membership/RLS checks. The authenticated workspace and principal
must match the draft node's scope; the target must be another workspace. Unknown,
duplicate, nonfinite and oversized JSON is rejected. No setup capability or
administrative database connection is used, because no protected state changes.

The native client validates the entire returned manifest, hash, scope and evidence
states against the exact submitted public selections before displaying it. Extra
diagnostics, changed paths, substituted facts and elevated readiness are rejected.
The private journal reuses the existing immutable review storage and refuses
symlinks/reparse points, changed file identities, corrupt hashes and oversized
records. API work runs off the GUI thread. Lost responses retain the selections
without retrying, and a scope change discards a late response.

## Verification and continuation

The focused local Windows run executes 98 tests without skips: 43 foundation,
21 planning/HTTP/recovery, five new Qt journeys and 29 existing native settings
checks. The native CI lane additionally requires the new journeys on Windows and
Linux and a genuine PostgreSQL → HTTP → Qt planning journey. Its database receipt
checks that node, deployment and provisioning-attempt counts do not change.
Inspect the actual run and artifacts before claiming the SQL lane passed.

The tests capture the actual widgets with synthetic records; they do not qualify
an installed host or manual accessibility. A bounded operator-window video and
screen-reader review remain separate acceptance work. Static captures explain
this planning increment; no video or generated artwork is presented as runtime
evidence. The [foundation guide](rw01-native-remote-workspace-foundation.md)
retains the native authority and installer boundaries.
