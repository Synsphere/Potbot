# Native Connect and Use in the Python GUI

This is a source-candidate guide for [Potbot PR 118](https://github.com/Synsphere/Potbot/pull/118)
and [Syn PR 58](https://github.com/Synsphere/syn/pull/58), following the
[authenticated SSH and Prepare increment](rw03-authenticated-ssh-prepare.md).
The complete remote-workspace feature remains in progress. Official Potbot
previews through 0.5.0.dev21 and Syn 0.11.3 do not contain this increment.

## Continue after Prepare

Open **Workspace swarm → Set up remote workspace** in the Python GUI. The flow
now has Machine, Workspace, Review, Prepare, Connect and Use pages. A retained,
protected **prepared** receipt enables Connect. Editing the earlier selection
clears that binding and remote readiness.

![Actual native Qt Connect controls showing a synthetic authenticated receipt](../images/native-remote-connect-fixture.png)

*Actual Windows Qt 6.12 capture, 29 November 2026, with synthetic identities and
API observations. This demonstrates the controls and expiry handling. It does
not show enrollment or a connection to a production machine.*

Approve the connection and choose **Connect workspace**. The client saves the
exact request before POST. A lost response keeps that request ID. Refresh uses
GET; resubmission explicitly reuses the saved review. Opening the application
only recovers reviews. It does not submit Connect or Run automatically.

The Home operator checks the owner, setup HMAC, protected original Prepare,
registered native deployment, exact node/environment and current direct grant.
A valid request can activate its already installed target services over the
original pinned SSH registration. An activation intent is committed before SSH.
An unconfirmed start requires reconciliation; polling never repeats that start.
A new explicit connection review can retry after native reconciliation.

Existing native identities must already be enrolled under the selected Syn
operator. Initial enrollment and private unlock use Syn's native console.
The GUI collects no Syn password or private key. Missing enrollment produces an
explicit handoff state. Missing or locked custody, an unavailable route or a
changed deployment prevents readiness.

**Reconnect existing identities** makes a new explicit connection request.
**Disconnect** detaches Home admissions and stops lease renewal. The target
cancels work when its bounded authority lease expires. A disconnect response
alone does not prove all target processes have exited.

## Install the native operator configuration

Prepare installs versioned package environments and retained accounts. The
operator must separately install independently trusted native Syn policy,
retained enrollment, relay configuration, Home/target profiles and service
configuration. This increment does not manufacture those identities or convert
a sandbox registration to a native deployment.

The Home profile is `potbot.native-remote-home/1`. It binds the Home workspace
and principal, source and target nodes, target owner, original Prepare receipt,
manifest/environment, grant, approved Agents and exact operation/type/model
pins. `target_services_sha256` selects the canonical Root-installed service
profile, or is null when services are managed independently. Its complete
canonical bytes determine the profile digest used by task checks.

The target profile is `potbot.native-remote-target/1`. It names its independent
local/remote orientation, workspace account, project, Root-owned effect spool,
resource capacity and installed operations. It contains no Home database URL,
hosted-provider credentials or Syn Root private key. Both sides must retain
actual signed enrollment/configuration/group pins and independent PeerIDs.

The optional service profile `potbot.native-remote-services/1` lives at
`/etc/potbot/native-remote/NODE_UUID.json`. It has these exact fields:

| Fields | Meaning |
| --- | --- |
| `profile`, `node_id`, `workspace_id` | Exact schema and native registration |
| `prepare_receipt_sha256`, `manifest_sha256`, `environment_sha256` | Original protected preparation and installed environment |
| `account`, `uid`, `gid`, `home` | Existing dedicated native controller account |
| `identity_root`, `credential_data_root` | Separate retained identity and native credential-data directories |
| `syn_python`, `runner_python` | Root-installed versioned interpreters |
| `relay_config`, `runner_profile` | Root-installed public relay and target-runner configuration |
| optional `gui` | Exact separately installed native GUI account and profile binding |

The profile, every configuration ancestor and installed executable parents
must be protected by Root. The native policy selects `base_os` and the exact
node/workspace/account. The credential-data directory is separate so the first
identity directory can remain empty for Syn's explicit initialization.

On the target's native Root console, review first:

```sh
potbot remote-workspace native-services \
  --profile /etc/potbot/native-remote/NODE_UUID.json \
  --profile-sha256 REVIEWED_PROFILE_SHA256 --action review
```

Replace every uppercase selection with actual retained values. Installation
requires the same explicit profile digest and `--action install --confirm`.
It creates only its deterministic service files and dedicated credential-data
directory; existing conflicting bytes are refused. It never replaces a native
identity, an existing keystore or another operator's unit.

The five core units own a private D-Bus, locked native custody, the retained Syn
leaf, measured relay and target controller. A dependency stop fences downstream
units. Runtime directories are recreated by systemd; identity and credential
storage are retained. The non-root services remain in the base host namespaces
with zero effective capabilities. The Root transport/controller services retain
only their required directory-access capability. A GUI-enabled Root controller
also requires `CAP_CHOWN` to install the read-only Xauthority copy for the workspace
group. No sandbox qualification rule
is relaxed.

`--action activate --confirm` starts the installed dependency chain. A missing
identity starts only private custody and reports enrollment required. Syn's
`native_host unlock --create-keystore` explicitly allows first collection
creation in the private terminal; ordinary unlock never creates a replacement.
Native Syn enrollment/adoption still supplies the actual identity and group.
Starting units is followed by fresh route verification before GUI readiness.

The Home native controller consumes scoped requests with its existing native
administrator credentials and setup capability:

```sh
potbot remote-workspace process-connections \
  --profile /etc/potbot/native-remote-home.json \
  --credential-profile EXISTING_NATIVE_PROFILE --schema potbot --confirm
```

The application HTTP service continues to use its restricted database role.
Administrator credentials remain in the operator. The target runner is
`potbot remote-workspace run-native --profile ROOT_INSTALLED_TARGET_PROFILE`.
Services must be installed from verified native release material before any
of these commands are suitable for a real host.

## Give the local Home API its own account

The Linux Home API and Cog worker can use a separately selected non-Root account.
Add the optional `broker_client` object with its exact positive integer `uid` and
primary `gid` to the Root-installed Home profile. This changes that profile's
canonical digest; review the matching connection and task pins again. Omitting
the field preserves the Root-only endpoint used by earlier fixtures.

The administrator installs the broker directory as Root-owned, with the selected
client group and mode `0710`. The Root route owner creates its socket as
Root-owned with that same group and mode `0660`. Other ancestors remain
Root-owned without group or other write access. The API needs read access to the
public Root-installed profile/cohort and their ancestors; custody files stay
private. Set `POTBOT_REMOTE_COG_CONFIG` to that exact cohort in the Linux API and
job-worker environments. The Root controller keeps its own native administrator
credentials and setup capability.

```mermaid
flowchart LR
    GUI[Python GUI] -->|Existing scoped HTTP API| API[Non-Root Linux Home API]
    API -->|Pinned primary UID and GID| Broker[Root native route owner]
    Broker -->|Current direct grant and authenticated Syn| Target[Native target]
```

*Deployment contract illustration. The receiver checks actual local peer UID/GID,
the exact profile digest and Home scope, then reads current target authority.
Supplementary group membership alone does not authorize a client. Windows GUI
operation against this Linux API and the current Windows Home service's local
handoff still require actual deployment acceptance; no Windows bridge is implied.*

The source tests reject malformed account pins and changed socket ownership,
group or permissions. The new disposable Linux lane exercises a real non-Root
socket client, a foreign UID in the permitted group, a wrong primary group,
changed profile pins and fresh revocation. Until that exact-head lane passes,
these account-boundary changes remain unqualified source.

## Configure the separate native display service

Application recipes additionally require a Root-installed `potbot.native-gui/1`
profile. Its exact canonical bytes determine its SHA256. The optional `gui` in
the service profile contains `profile`, `sha256`, `account`, `uid`, `gid`, `home`
and `workspace_gid`. The runner profile's optional `gui` contains only `profile`
and `sha256`; these must name the same installed configuration.

| GUI profile fields | Required binding |
| --- | --- |
| `profile`, `workspace_id`, `node_id`, `environment_sha256` | `potbot.native-gui/1` and the original native deployment |
| `account`, `uid`, `gid`, `home` | Existing `potbot-g-` plus the first 16 workspace UUID hex characters; a private home and non-root UID distinct from the workspace and native Syn controller |
| `workspace_gid` | Existing application workspace group; different from the GUI group |
| `system_python`, `guard_entrypoint` | Root-protected system Python with its installed Xpra/GTK packages, and the guard in the Root-installed Potbot package |
| `xpra_version` | Exactly `6.5.6`, the version supported by this guard adapter |
| `max_session_seconds` | Explicit application lifetime from 60 to 86,400 seconds |

Provision Xorg and its dummy driver, xauth, and the pinned system Xpra installation
separately. The service explicitly selects `--xvfb=Xdummy`, inspects the actual
owned Xorg child and loaded protected `dummy_drv.so`, and refuses Xvfb. Ubuntu's
automatic backend selection is insufficient. See the pinned upstream
[backend selector](https://github.com/Xpra-org/xpra/blob/v6.5.6/xpra/scripts/config.py)
and [Xorg lifecycle](https://github.com/Xpra-org/xpra/blob/v6.5.6/xpra/x11/vfb_util.py).

Install the service package as independent Root-owned files. For uv, select
`--link-mode=copy`: protected entrypoints refuse package-cache hard links as well
as writable parents, redirected paths and unexpected owners.

The optional sixth unit is `potbot-nr-NODE_HEX_PREFIX-gui.service`. It runs under
the separate GUI UID with no capabilities. The controller and application units
bind to its lifetime. Xpra's protocol socket stays private to the GUI account;
the Root controller copies only the X11 cookie into its protected control
directory, readable by the application workspace group. Applications do not
receive the Xpra socket, private identities or Home credentials.

The pinned guard starts view-only. It disables command execution, server
control, clipboard, printing, transfers and audio. Window-close and window-signal
packets cannot terminate an application, including while input is enabled.
Only the Root application supervisor can perform the separately approved Stop.

## Verify the live route

Connect uses a fresh challenge through native Syn over actual
TCP/Noise/Yamux/GossipSub. It verifies two distinct enrolled leaf identities,
the selected existing operator, current assignment/group, both process boots,
workspace policy and measured transport PeerID. Listening sockets and supplied
host facts cannot satisfy this check. SSH carries activation only; runtime work
uses the authenticated Syn route.

Receipts last at most 30 seconds. Expiry degrades readiness in the backend and
GUI, preventing new work. The one-owner Home broker owns the receive queue and
rechecks the actual current grant before requests. Workers cannot replace a
grant, choose an arbitrary transport or access administrative credentials.

This implementation supports a dedicated two-member native group per route.
Each additional target needs an independently installed Home native leaf and
receive queue. General shared multi-target group multiplexing remains further
work. A→B and B→C never imply permission for A→C.

## Inspect installed recipes and run a checked Home task

![Actual Python GUI native inventory and explicit task-run approval](../images/native-remote-use-inventory-fixture.png)

*Actual Qt widget with one synthetic installed tool and a synthetic checked Home
task. Installed metadata is displayed separately from runtime qualification.*

Use lists Root-installed tool, model and application recipes with their versions
and qualification. Bounded inventory pages must match the exact Home-selected
operation, installation and environment pins. A missing observation is displayed
as unavailable. It is not silently converted to an empty installed inventory.

Only retained, unconsumed Home task checks bound to this node/profile/operation
are selectable. Tick the run approval and choose **Run checked task**. Existing
Home task selection, capability checks, job leases, budgets, cancellation and
artifact storage remain authoritative. A consumed check is removed from the
current choices; refresh supplies any remaining checks.

![Actual Qt result view for a retained Home job after connection loss](../images/native-remote-use-result-fixture.png)

*Actual widget interaction with a synthetic Home result. Connection loss disables
new remote work while allowing the original Home job and verified result to be
inspected. It is not a production inference receipt.*

A lost launch reply retains the same run ID. Recovery refreshes that original
Home job before another task can run. The target commits the effect intent
before starting its fixed installed command under the workspace UID. A duplicate
or reopened journal never launches another process. Uncertain execution remains
indeterminate until its original effect is reconciled.

Native work has explicit RAM/CPU/time/slot limits. Reservation and effect intent
share one durable transaction. Completion requires the owned unit and its whole
cgroup to be gone before capacity is released. Expired authority, revocation or
route loss fences the work. Output chunks are checked against a closed terminal
commitment; slow retrieval refreshes read authority without renewing a finished
effect. Home publishes only the verified typed result through its artifact store.

The native model adapter reuses the existing typed model worker and usage
verification with Root-pinned CPU engine/GGUF/template/tokenizer inputs. Model
weights and framework caches remain below the target project's `models/`.
It does not download or qualify a model merely by finding a recipe.

## Manage native application windows

Choose **Manage application windows** on Use. The Python window lists installed
application recipes and original sessions, including state, full session ID and
PID. A recipe is installed metadata; the remote GUI must also have a fresh
verified service status before it can be used.

![Actual Python application manager with two native dock windows and synthetic bitmap events](../images/native-remote-application-windows-fixture.png)

*Actual hidden Windows Qt/WebEngine capture, 29 November 2026. The fixture uses
synthetic API records and bitmap events. It demonstrates two native docks and
readable session controls, not Xpra wire decoding, remote applications or 60 fps.*

![Actual Qt HTML5 decoder displaying two real application windows through native Syn](../images/native-remote-syn-xpra-ci.png)

*Actual Linux Qt/Xpra 6.5.6 capture from the
[successful native CI run](https://github.com/Synsphere/Potbot/actions/runs/46317595505)
at `5359f69`, 29 November 2026. Two real applications run under a workspace UID
distinct from the display UID. Both docks show read-only after input release.
The stream uses genuinely enrolled native Syn accounts over measured
TCP/Noise/Yamux/GossipSub. They share one disposable CI kernel; Home profile
admission and control-grant replication are synthetic. Physical hosts and measured
frame rate remain unqualified.*

Tick the approval and choose **Launch application**. The client saves the exact
review before POST; Home commits its original command before native dispatch,
and the target commits its intent and capacity reservation before calling PID 1.
**Inspect original command** recovers that original session. A restart, lost
reply or repeated request never silently launches a replacement.

An unacknowledged start with no observed unit stays indeterminate and retains
its capacity reservation. It needs its original unit reconciled and retired,
or a target reboot proving that old start cannot run. Stop cannot declare such
an absent, unacknowledged start successfully terminated.

**View application windows** attaches a viewer. Each remote Xpra window becomes
its own Qt dock. Closing a dock hides that view; opening the viewer again restores
hidden docks. **Detach viewer** releases viewing and input without submitting a
process Stop. To terminate a process, select its original session, tick the
approval and choose **Stop selected application**.

Viewing, input, launching and termination use distinct direct-grant permissions:
`apps.view`, `apps.input`, `apps.launch` and `apps.terminate`. Input starts disabled.
**Enable input** obtains a fresh bounded lease from the Root controller. Release,
revocation, expiry or a changed display epoch fences input and releases held
keys. An uncertain input exchange is never replayed automatically.

Viewer renewal rechecks the original Home connection and installed profile as
well as the direct target grant. Disconnect prevents renewal. A lost input
acknowledgement retires the original viewer ticket and attempts to close that
same target stream; it cannot become another input attempt in the stream pump.
If closing is unconfirmed, the target's original bounded lease still expires.

Applications share the same atomic node RAM/slot ledger as jobs. Their fixed
installed command has CPU, memory, process and descriptor limits. The recipe's
start deadline and the installed GUI profile's interactive lifetime are separate.
Detach leaves the process running only within its original grant and installed
lifetime; a GUI service stop also stops its bound application units. Capacity is
released only after the complete owned cgroup is retired.

The viewer serves a SHA256-pinned offline Xpra HTML5 bundle and the maintained
frame contracts from a private loopback origin. It uses a single-use stream
ticket, an in-memory browser profile and one current-grant native stream. Home
credentials remain in Python. No external page fetch is needed for the decoder.
The native mode targets at least 60 fps; the displayed observed rate is separate.
Neither the target value nor a static screenshot proves measured performance.

Install the Python `desktop` extra for Qt: Essentials/Addons 6.12.0 and the
separate WebEngine 6.12.0.140 package. WebEngine currently applies below Python
3.16. The server's system Xpra interpreter is a separate dependency.

## Evidence and remaining acceptance

At `5359f69`, 88 focused native contract, SQLite, socket and authority cases
passed locally; six Linux-only startup cases were skipped on Windows. Strict
Linux-context typing passed all 616 modules. Eight native decoder
input/URL/control cases passed, with those client sources unchanged since that
run. These sets overlap and must not be added together. API records, grant
admission and bitmap fixtures remain synthetic where stated.

Integration retains all 63 published migration statements, tables and checksums
in both database histories. The unshipped remote-connection migration follows
them as 64. A wider local integration selection passed 205 cases, with seven
skips; five additional upstream service fixtures cannot qualify POSIX file modes
or the service-instance lease on this Windows host. Their Linux CI remains
required. No existing service was started or stopped by those fixtures.

The [direct Xpra/Qt acceptance](https://github.com/Synsphere/Potbot/actions/runs/46309516627)
passed actual Xorg/Xdummy and Xpra 6.5.6 under a separate display UID, two real
workspace applications, view-only denial of input/close/signal/shutdown,
bounded input and expiry, detach/reconnect with original PIDs, independent
Stop and display-unit fencing. The Qt HTML5 decoder displayed both real window
surfaces and forwarded approved pointer/keyboard events. Synthetic Home route
admission means this is a direct display test rather than native Syn streaming.

Required CI also exercises real PostgreSQL protection and retained application
commands, Linux systemd UID/cgroup/capacity/recovery, and Windows/Linux Qt.
The [combined native Syn/Xpra/Qt check](https://github.com/Synsphere/Potbot/actions/runs/46317595505)
passes at `5359f69`: real enrollment, authenticated streaming, both Qt window
surfaces, pointer/keyboard input, read-only release, original-PID retention,
separate Stop and display-unit fencing. PostgreSQL and native Linux execution
also pass there. Inspect each exact-head lane for its result; this passing
fixture does not substitute for remaining CI or production acceptance. Verify
the offline bundle with `python scripts/prepare_native_viewer.py --check`.

The combined lane uses two genuinely enrolled disposable native Syn accounts
over measured TCP/Noise/Yamux/GossipSub. Both accounts share one CI kernel, and
Home profile admission/grant replication are synthetic. A pinned Xpra 6.5.6
WebSocket pong compatibility fix passes a fresh socket challenge. Before the
credential transport change, native control calls took roughly 0.4–0.6 seconds
each and the combined viewer stalled during pixel loading. The
[diagnostic CI profile](https://github.com/Synsphere/Potbot/actions/runs/46314210059)
attributed about 11.9 of 15 sampled main-thread seconds to native credential
reads, including roughly eight seconds reopening encrypted Secret Service
sessions. No local variables or private prompts were captured.

The Syn candidate now shares one encrypted D-Bus connection/session within a
single request. It retains fresh collection/item lock checks, searches and secret
reads, and closes the connection on exit. Nested calls share transport; different
threads and requests do not. This uses SecretStorage's maintained
[session parameter](https://github.com/mitya57/secretstorage/blob/3.5.0/secretstorage/collection.py).
New regressions cover changed/deleted secrets, mid-request locks, duplicate
entries, exceptions, thread separation, fork refusal and plaintext-session
refusal. Actual native acceptance passed 40 fresh updates and refused a read
after a collection lock within the same scope. Descriptor counts returned to
four under the unchanged limit of 128.

At the [integrated native run](https://github.com/Synsphere/Potbot/actions/runs/46316275112),
the combined stream loaded both real window surfaces and reached input release,
then failed an extra-key assertion. Its measured average RPC time fell from
roughly 1.85 seconds to 0.56 seconds. The viewer now coalesces adjacent queued
Xpra byte messages before each RPC, within the existing 2 KiB send bound and a
2 ms/32-message collection limit. This avoids unnecessarily separating an
already queued key press and release across slow RPCs; uncertainty still closes
the stream without replay. Six viewer regressions pass, including paired packets
and bounded empty-frame flooding. The genuine native acceptance at `5359f69`
then passed the full two-window/input-release journey. Its mean RPC time was
about 0.59 seconds across 32 calls. That is a disposable functional result;
measured acceptance of the target of at least 60 fps is still required.

The [earlier native execution run](https://github.com/Synsphere/Potbot/actions/runs/46280433687)
passed four real UID/cgroup/capacity/recovery cases on an ephemeral Linux host.
The [Syn native transport run](https://github.com/Synsphere/syn/actions/runs/46280735935)
passed genuine native enrollment, retained-key restart, explicit locking and a
fresh measured RPC. This is a narrower result than physical two-host acceptance
or production installation through the new service units.

The nominated physical host has only been inspected read-only using existing
SSH custody. Trusted production native bundles, a concrete native manifest,
private enrollment and a fresh distinct-host tool/model run remain required.
Physical two-application recovery/revocation and measured frame-rate acceptance
remain pending. The display readiness flag proves
fresh local service/backend status only. Model readiness remains false until
actual model qualification. General shared multi-target group multiplexing and
manual accessibility review also remain required. The shared Home runtime and
existing identities must be retained through this acceptance.

The earlier captioned [Prepare recording](../media/native-remote-prepare-demo.webm)
provides context for the preceding stage. The screenshots above are actual
widget or display evidence with their fixture boundaries stated. A fresh
Connect/Use operation video requires the real acceptance flow, including
measured native windows; private enrollment prompts must stay outside its
recording. Generated artwork would add no implementation evidence to this
operator guide.
