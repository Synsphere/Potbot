# Native Connect and Use in the Python GUI

This is a source-candidate guide for [Potbot PR 118](https://github.com/Synsphere/Potbot/pull/118)
and [Syn PR 58](https://github.com/Synsphere/syn/pull/58), following the
[authenticated SSH and Prepare increment](rw03-authenticated-ssh-prepare.md).
The complete remote-workspace feature remains in progress. Official Potbot
0.5.0.dev19 and Syn 0.11.2 do not contain this increment.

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

The five units own a private D-Bus, locked native custody, the retained Syn
leaf, measured relay and target controller. A dependency stop fences downstream
units. Runtime directories are recreated by systemd; identity and credential
storage are retained. The non-root services remain in the base host namespaces
with zero effective capabilities. The Root transport/controller services retain
only their required directory-access capability. No sandbox qualification rule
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

## Evidence and remaining acceptance

The source regression run passed 143 focused cases; actual offscreen Qt passed
15 provisioning/Connect/Use interactions, using synthetic API observations.
Strict Linux-context type checking passed across 591 source modules. New checks
require real PostgreSQL protection/activation acceptance, Windows/Linux Qt and
disposable Linux systemd activation/execution; inspect their exact-head CI
results separately.

The earlier [native execution run](https://github.com/Synsphere/Potbot/actions/runs/46280433687)
passed four real UID/cgroup/capacity/recovery cases on an ephemeral Linux host.
The [Syn native transport run](https://github.com/Synsphere/syn/actions/runs/46280735935)
passed genuine native enrollment, retained-key restart, explicit locking and a
fresh measured TCP/Noise/Yamux/GossipSub RPC between two disposable native
accounts. Both accounts shared one CI kernel. That is a narrower claim than
physical two-host acceptance or installation through the new service units.

The nominated physical host has only been inspected read-only using existing
SSH custody. Trusted production native bundles, a concrete native manifest,
private enrollment and a fresh distinct-host tool/model run remain required.
Application-window import/input/recovery through native Xpra is still pending;
model and GUI capability flags remain false until their actual qualification.
Manual accessibility review also remains required. The shared Home runtime and
existing identities must be retained through this acceptance.

The earlier captioned [Prepare recording](../media/native-remote-prepare-demo.webm)
provides context for the preceding stage. The new screenshots above are actual
widget evidence. A fresh Connect/Use operation video requires the real acceptance
flow; private enrollment prompts must stay outside its recording. Generated
artwork would add no implementation evidence to this operator guide.
