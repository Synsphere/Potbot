# Windows Home API and remote Cog handoff

This is a source-candidate extension of [native Connect and Use](rw04-native-connect-use.md).
The Python GUI continues to call the existing Home HTTP APIs. A Windows Home API
and job worker can select the retained managed WSL controller for native remote
operations. Physical deployment and actual Windows-to-WSL acceptance remain required.

![Actual Windows Python Use page with synthetic inventory and task records](../images/native-remote-use-inventory-fixture.png)

*Actual Windows Qt widget capture from the Connect/Use fixture. Its API records
are synthetic. This shows the controls served by the handoff, not a live WSL
bridge, physical model invocation or measured frame rate.*

```mermaid
flowchart LR
    GUI[Python GUI] --> API[Windows Home HTTP API]
    API --> Bridge[Existing managed WSL operator account]
    Worker[Home job worker] --> Bridge
    Bridge -->|Exact local peer UID and GID| Owner[Root route owner]
    Owner -->|Current direct grant and authenticated Syn| Target[Remote workspace]
```

*Source contract illustration. Only the Root owner consumes the native receive
queue. Application commands and typed tool/model jobs share that existing owner.*

## Select the retained installation

The service option `--remote-api-bridge-config` names an absolute Windows JSON
file. It is saved as `remote_api_bridge_config` in the service configuration.
Preserve the existing workspace, principal, provider policy, frontend,
supervision and credential-profile settings when preparing an upgrade.

The bridge file has exactly these fields:

| Field | Selection |
| --- | --- |
| `profile` | `potbot.native-api-bridge/1` |
| `workspace_id`, `principal_id` | The same existing Home scope as the service |
| `installation_id` | The retained managed WSL installation identity |
| `controller_sha256` | Exact installed Potbot controller wheel digest |
| `cohort` | Canonical absolute Linux path to the Root-installed Home cohort |
| `cohort_sha256` | SHA256 of that cohort's complete installed bytes |

The public cohort contains the selected Root-installed Home profiles. Each
profile needs the existing `synoperator` account's actual primary UID/GID in
`broker_client`; see the [local account contract](rw04-native-connect-use.md#give-the-local-home-api-its-own-account).
The Root owner checks the actual local peer, exact profile digest and Home scope,
then reads fresh target authority. Additional group membership cannot replace the
selected primary credentials.

The service supplies the reviewed bridge path only to its API and job worker.
An inherited bridge setting is removed. Selecting a direct Linux cohort and a
managed Windows bridge together is refused. The API and worker retain their
existing database roles, job leases, checks, budgets and artifact publication.

## Runtime and recovery

Before dispatch, the bridge verifies the retained installation and exact selected
controller. Pending setup, a storage-migration fence, a pending controller or a
required restart blocks dispatch. It observes the running distro list first;
an ordinary profile refresh cannot start a stopped WSL host.

Controller acquisition stages the original wheel basename inside a private
directory named for its selected SHA256. This preserves the standard package
filename required by pip while retaining bounded stdin transfer, content-hash
verification and operator-owned paths. A bare digest with a `.whl` suffix is
not an installable wheel filename.

The fixed managed-host command runs the installed controller as the existing WSL
operator account. Its environment uses the maintained Windows host allowlist.
API tokens, database credentials and custody-bridge variables are not forwarded.
The helper exposes bounded profile observation and existing broker operations.
It does not install software, create identities, unlock custody or manage services.

Each local call binds a fresh nonce, Home workspace/principal, node and profile
digest. The Linux helper reopens the Root-protected cohort and profile, validates
their pins and uses the existing broker. Remote execution continues through Syn.
Requests are bounded to 64 KiB; replies, including the twelve-profile cohort, are
bounded to 1 MiB. The Windows call has a 25-second deadline.

A lost or malformed action acknowledgement is indeterminate. It is never
automatically retried. The existing original Home command/job and target effect
receipts remain the recovery path. Viewer uncertainty releases the original
attachment or lets its bounded target lease expire.

The native service package, compatible signed Syn client, protected Home/target
profiles and current database schema must already be installed. A working
settings catalogue alone does not establish those prerequisites.

## Evidence boundary

The integrated preview passes 160 focused cases locally, with 15 POSIX-only
cases skipped on Windows. These include bridge, broker, dispatch,
viewer-authority and the current enrollment/recovery contracts. Changed
installation/profile pins, foreign scope, lost replies, stopped WSL, explicit
service selection and environment separation are covered. The WSL manager and
route in the portable cases are synthetic. Strict Linux-context typing covers
620 source modules.

The [disposable Linux job at d5660e0](https://github.com/Synsphere/Potbot/actions/runs/46326194400/job/141545444580)
passes 111 portable cases and nine actual Root/systemd/socket cases. Its
independent-account socket test accepts the selected UID/GID and refuses a
foreign UID, wrong primary GID, changed profile and fresh revocation. Target
authority in that test is synthetic. The base-OS interpreter reads a Root-owned
copy of the exact public Python packages outside the runner home; shared-user
home, cache and environment permissions are preserved. The integrated dev24
preview and its merged Syn0.11.4 source pin still require fresh CI.

The existing genuine native Syn/Xpra/Qt lane passes two real application windows,
input release, original-PID recovery and separate Stop on one disposable kernel.
Home profile admission and grant replication in that lane remain synthetic.
Physical hosts, an installed Windows handoff, actual model qualification and the
target of at least 60 fps remain unqualified. The earlier captioned
[Prepare recording](../media/native-remote-prepare-demo.webm) covers the preceding
stage. A new bridge/operator recording requires actual deployed acceptance;
generated artwork would add no evidence to this configuration contract.
