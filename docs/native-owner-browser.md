# Standalone owner-browser sign-in: opaque transport milestone

Potbot's previously tested Google OAuth page reached identifier entry, but
the next provider step failed. The observed generic Google error does not
establish its cause. The intercepted HTTP path is unsuitable for Google
OAuth: Google's [OAuth 2.0 policies](https://developers.google.com/identity/protocols/oauth2/policies)
prohibit developer-controlled embedded user agents that can insert scripts,
alter request routing, or access session cookies. Do not try to defeat that
restriction by changing the browser fingerprint, reconstructing provider
requests, or adding undocumented authentication endpoints to the intercepted
browser.

## Target boundary

- Authentication is an explicit **owner-only** operation in a standalone,
  normally configured Chromium process inside a dedicated sandbox. The browser
  keeps its native certificate verification, redirects, cookies and request
  semantics. No Playwright, CDP, JavaScript injection, virtual authenticator,
  TLS termination or session-cookie access is admitted for this window.
- Use a conventional HTTPS CONNECT proxy inside a fresh loopback-only
  network namespace, forwarding opaque TLS to the existing operator-only
  Unix gateway. The signed Chromium image and the gateway's existing exact
  DNS resolution, public-address and expiry constraints remain mandatory.
  The client cannot open a direct external socket. A TLS service sees the
  actual browser, not a reconstituted browser request.
- This requires a **new** explicit host-level native-browser approval. The
  existing path-level private HTTP grant is not equivalent; the tunnel cannot
  inspect or enforce method/path/body constraints inside encrypted TLS.
  Use exact named hosts, no IPs or wildcards, an exclusive owner desktop,
  bounded expiry and revocation. Never silently broaden an existing grant.
- Keep the full browser profile and process in the sandbox, mounted privately
  away from agent files and model-operated browsers. No profile export,
  credentials, cookie copying, remote debugging, logging of private traffic,
  or replay of a prior sign-in request. The owner may use tabs in the same
  native browser profile, rather than copying sessions to other profiles.
- After authentication, first revoke provider egress and independently
  verify the relying-party account and the requested workload. Retain only
  separately approved relying-party access through a qualified handoff
  that cannot navigate or inspect the identity provider. An operator-owned
  browser is not automatically an agent-controlled browser. If this cannot
  be done without violating the provider's rules, stay operator-only and
  report the limitation.

## Delivered in this milestone

`native_owner_browser.py` is a reusable, deliberately **unwired** transport
and Chromium launch-plan component. It rejects host-network use, requires a
new native-owner grant and loopback-only network namespace, strictly parses
CONNECT handshakes, and connects only to the mounted Unix gateway. The
operator bearer is generated for that private hop, never sent to a site.
The TLS stream is relayed byte-for-byte, with no HTTP or certificate
processing, no raw diagnostics, bounded headers, concurrency, byte count,
deadline and shutdown. The launcher plan uses normal Chromium without
remote-debugging, automation or TLS verification disabling flags.

This milestone does NOT enable the native browser in the live installation.
In particular it does not relax any existing seccomp policy or egress scope,
reuse or export a private session, replace an operator's live browser, or
claim Google sign-in is qualified.

## Required integration and acceptance before enabling

1. Add a separate authenticated operator approval/launch path with a clear
   host-level scope summary; reject model callers and old path-based grants.
2. Extend the trusted launcher with a distinct owner-native profile: new
   netns with only loopback, no external routes, only AF_UNIX and narrowly
   admitted loopback TCP stream creation, verified read-only root image,
   private owner profile mount, no inherited host network descriptors,
   gateway token inaccessible to agents, no accessible automation channel.
   Test from the actual signed Linux image, not a host fallback.
3. Launch the standalone Chromium binary in the exclusive Xpra owner view.
   Test ordinary browsing and native popups in a synthetic HTTPS relying
   party/identity-provider fixture; verify the native certificate and redirects,
   blocked unapproved hosts, expired and revoked tunnels, absence of browser
   instrumentation and privacy fences. Browser native passkey/MFA is user
   controlled; never override provider protections.
4. Verify account/task-specific relying-party handoff and independent receipt
   before expanding any automation, without moving authentication material.
   Authenticated retrieval remains unqualified until a user-driven real test
   completes and the resulting data is verified.

Only a successful test of the actual owner-controlled standalone browser,
under its separately authorized scope, qualifies the integrated workflow.


## Reproducing this milestone

Run `pytest tests/unit/test_native_owner_browser.py`, with `cryptography`
installed for the temporary-certificate fixture. On Linux, in an isolated
fixture environment that can create a fresh network namespace (not an
ordinary agent sandbox), run `python scripts/qualify_native_owner_proxy.py`.
The latter refuses the parent namespace, creates a loopback-only test netns,
uses one synthetic Unix gateway and an ephemeral certificate, blocks an
unapproved host before the gateway, and checks hostname-verified TLS bytes
through the real namespace-local listener. It requests no external service.
This is not a live Chromium or Google account qualification.

## Native worker and outer-isolation milestone

The one-shot `native_owner_browser_worker.py` now accepts only a separate
owner-only launch envelope via a private pipe, verifies a private loopback
netns, non-root UID, empty capabilities, no-new-privileges, seccomp and
private tmpfs profile, then launches uninstrumented Chromium. It closes stdin
and gives Chromium no browser-control channel or gateway credential. A fixed
startup event means only a surviving process, not a qualified window or login.
The signed image contains the worker but does not register a public app recipe
or enable a native sign-in route.

The distinct `private_owner_browser_ipc` seccomp gate admits native TCP streams
inside an explicitly verified loopback netns plus local Unix and route-query
netlink IPC. Existing controlled-browser, tool and model profiles are unchanged;
namespace joins/creation, raw/packet sockets and UDP remain denied. The
`python scripts/qualify_native_owner_isolation.py` fixture applied both filters
in separate real Linux network namespaces: owner loopback TCP and Unix IPC
worked, existing controlled-browser TCP remained denied, and both rejected
UDP, raw/packet and namespace syscalls. Zero external requests.

`python scripts/qualify_native_owner_xpra.py --rootfs <verified-system-rootfs>`
starts a disposable Xpra instance and attempts a native Chromium launch using
the real signed image and new worker. On the tested Dragon image, the owner
runtime admitted the worker, but Chromium exited before opening a window.
The separate `--diagnose-startup` synthetic-only run identified its native
sandbox as unavailable. The fixture fails correctly; the real browser/OAuth
workflow is **not qualified**. The diagnostic uses fixed classifications of
its disposable browser output, never live browser data. Do not make this
pass with `--no-sandbox`, a host fallback, a remote debugging interface or a
relaxation of the generic tool sandbox. Qualify a distinct native-browser
runtime that preserves Chromium's own sandbox (e.g. a dedicated owner-only
Linux isolation boundary supporting safe nested browser sandbox namespaces),
then wire the explicit owner grant and Xpra UI after acceptance.

## Nested native Chromium qualification and one-shot host bridge

The isolated Chromium startup failure was caused by incompatibility with
native browser sandbox creation. Chromium's documented [namespace sandbox
implementation](https://chromium.googlesource.com/chromium/src/+/refs/heads/main/sandbox/linux/services/namespace_sandbox.cc)
creates nested user, PID and network namespaces, and its
[credentials implementation](https://chromium.googlesource.com/chromium/src/+/refs/heads/main/sandbox/linux/services/credentials.cc)
requires exactly `unshare(CLONE_NEWUSER)` for its capability probe.

The **separately opt-in** `private_owner_chromium_nested` variant requires the
native owner IPC profile and admits those new nested clone namespaces and only
that unshare argument. It does not change either existing controlled/tool/model
profiles or the previous stricter owner transport variant. Mount operations,
namespace joins, other namespace creation, UDP, raw/packet sockets, ptrace,
and pointer-based clone3 remain fenced; all outer mount, network, no-new-privs,
capability and owner-exclusive profile checks remain mandatory.

The real Linux synthetic namespace probe verified nested user namespace
creation and combined user/PID/network namespace clone, ordinary loopback
TCP/UNIX IPC, denied network/mount/namespace-join operations and no external
requests. The original two profiles retain their previous denials. The
real signed-rootfs Xpra fixture then observed a native Chromium window **and**
the one-time startup receipt with browser sandbox-disabling flags absent.
There was no actual provider access. The full fixture correctly remained
unqualified because the separate renderer namespace/additional seccomp kernel
attestation was not obtained. Do not infer a renderer attestation from a
window or startup process alone. A synthetic-only `--sandbox-status-output`
option can save an independent internal Chromium sandbox-status visual for
review when resources permit; it never visits that page in the live owner
sign-in flow and does not by itself qualify the workflow.

`native_owner_browser_host.py` adds the dedicated, never-expanded native host
gateway and one-time startup channel. The envelope uses a fresh exact host
scope, host-measured network identity and private pipe, closes stdin after
dispatch and accepts only the fixed startup receipt. Failure/uncertainty revokes
the gateway and terminates the owned launch; the scoped supervisor must still
reconcile its cgroup. The actual Linux synthetic host probe verified the valid
receipt, invalid-receipt revocation and no replay, without launching a browser
or making any external requests. The operator approval issuer, exclusive UI
and relying-party handoff are still pending; nothing here exposes a generic
native browser recipe or modifies existing browser permissions or live routing.

## Separate opaque host-scope owner consent

The host-only NativeOwnerApprovalInbox binds the immutable exact host list,
workspace, owner, session, account reference, task digest, expiration and
opaque TLS limitations to a unique scope digest. The operator must explicitly
approve that scope and revision; prior path-scoped sign-in approvals and
notification clicks cannot grant it. Decisions and activation are one-shot,
with expiry and revocation fencing and no public launch credential or agent
access. Failed activation is indeterminate and cannot be replayed. This is a
dormant controller contract, not an enabled endpoint or live browser feature;
its trusted callbacks must be bound to the qualified exclusive runtime and
revocable gateway. Full renderer acceptance and GUI integration remain required.

## Host-issued consent proof and dedicated approval transport

The native consent decision has a separate HMAC domain and binds the exact
workspace, authenticated owner principal, approval ID, revision, immutable
scope digest, decision, and short issuance window. The operator setup proof
endpoint uses the existing authenticated, CSRF-protected setup boundary.
The dedicated Xpra bridge validates the proof and supervisor health before
settling the exact native inbox revision; legacy browser proofs cannot be
reused. The read endpoint returns only review metadata. No transport route
creates a native request or launches a browser; the supervisor's inbox is
empty until a trusted qualified exclusive launcher registers a request.
The frontend notification and review adapter are still pending.

## Native desktop review and tray aggregation

The existing local operator approval relay now carries the separately typed
native owner scope metadata and binds its decision to the dedicated host
proof and bridge route. The tray receives only aggregate counts/fingerprints,
never exact hosts, account references, scope digests or input credentials.
The native Potbot approvals panel presents the complete host list, TLS/HTTP
restriction limitations, account/task/session and expiry, with a default-No
confirmation. It requires a refreshed unchanged scope and revision before
dispatch. It never offers remembered approval or opens an intercepted legacy
private viewer for this kind. Revocation is distinct; uncertain decisions
are not automatically retried. The standalone browser launch and exclusive
native view still require qualified runtime integration: no native owner
requests are created by these endpoints.

## One-shot owner launch lifecycle

NativeOwnerLifecycle binds the reviewed immutable scope to the opaque gateway
and fixed worker receipt. A trusted runtime factory must independently admit
the exact signed image, native renderer sandbox, isolated owner-only display
and scoped process group before registration, and again at activation.
No gateway or worker starts before explicit approval. The lifecycle checks
the unchanged scope during dispatch, watches expiry, approval liveness,
process exit and runtime health, and revokes the gateway before waiting for
confirmed scoped process/display retirement. Concurrent revocation during the
initial handshake is fenced; uncertain retirement settles indeterminate,
never as successful account authentication or automated replay.

The implementation has no production runtime factory registered, no generic
app recipe, and no public preparation route. Synthetic lifecycle tests verify
these transitions without real network or account access. A qualified
concrete runtime adapter and exclusive UI stream remain mandatory before live
owner sign-in can be admitted.

## Exact signed-image native runtime plan

The dedicated native owner launch plan uses the immutable pinned worker, a
read-only signed rootfs, private tmpfs home, one exact X11 socket/authority,
and the single private CONNECT socket. No agent home, model/tool cache,
browser command interface, tracer or other host mount is admitted. The
recipe fingerprint covers command shape, native seccomp source/profile,
and the physical 2 GiB/zero-swap, virtual 96 GiB process ceilings; the
metadata-only cgroup broker must independently enforce resident/swap limits.
The normal browser/agent launcher and memory profiles are unchanged.

Admission requires the operator-pinned digest of a complete qualification
document, tied to the exact signed image, immutable worker, recipe, actual
native renderer sandbox, exclusive display, metadata-only cgroup, opaque
TLS, instrumentation absence and confirmed retirement. Zero external
requests are used in that qualification. A previous overlay test or window
alone cannot satisfy it. The plan validates the runtime pin and private
capability ownership and returns only a fixed command and filter FDs;
there is still no live dispatch or preparation endpoint. The dedicated
metadata-only cgroup broker and exclusive viewer must be qualified before
any actual sign-in can be admitted.

## Metadata-only cgroup reservation

The host-only native-owner cgroup primitive reserves a fresh UUID leaf under a
root-owned, nondelegated `potbot-native-owner` subtree on the verified Linux
cgroup-v2 mount. It checks all ancestors, binds descriptors to the original
inodes, requires an empty recursive population, and read-checks at most 2 GiB
resident memory, zero swap and 512 tasks before any launch can be considered.
Tighter limits are never raised. Monitoring exposes only bounded numeric
kernel resource metadata, not process IDs, command lines, browser content or
trace data. No dispatch or public registration API exists. Retirement requires
the trusted lifecycle to fence all future joins and reap the helper, then
confirms recursive emptiness before removing its own leaf. A failed or
unconfirmed retirement never retires the display or releases the fence.

Unit tests exercise fail-closed parsing, controller limits and retirement with
synthetic metadata. Real root-custodied cgroup admission, join-before-exec and
renderer/display isolation must still be qualified on Linux before deployment.

## Native owner join-before-exec adapter

The root-side scoped process adapter binds the independently reserved display
and the exact workspace/session to the signed launch planner. The installed
root-owned cgroup join helper is pinned by SHA-256 in qualification evidence;
the fixed helper joins its fresh, protected leaf before executing the exact
runtime recipe. The worker receives only the one-shot private startup pipe;
ordinary browser output is discarded. The lifecycle may issue the launch
payload only after recursive population is confirmed. A revoked, uncertain or
failed launch is not replayed. The adapter fences future dispatch, reaps its
own launch helper, verifies recursive cgroup retirement, then retires the
exclusive display. Failed cleanup retains the display and resource fence.
No live runtime factory or browser request endpoint is registered; the real
exclusive display, root host service and Linux qualification remain pending.

## Renderer-negative fixture follow-up

The 27 December disposable fixture attempts are recorded in
[the retained evidence](../benchmarks/evidence/2026-12-27-native-owner-xpra-fixtures/README.md).
The harness distinguishes a Chromium window from renderer startup, requires
all observed renderers to meet the namespace/seccomp/capability checks, and
uses a separate GDK diagnostic capture only for the empty synthetic display.
A D-Bus warning was observed; an isolated session-bus comparison failed
before opening a window. Neither the black capture nor the startup receipt
qualifies native rendering or sign-in. No live registration was added.

## Positive native renderer fixture evidence

The independent Xvfb baseline, static headless contrast and corrected scoped
process accounting are retained in
[renderer proof fixtures](../benchmarks/evidence/2026-12-27-native-owner-renderer-proof/README.md).
The ordinary Xpra fixture (no software rendering override or diagnostic page)
now exits zero with independently observed nested renderer user/PID/net
namespaces, an extra seccomp filter, zero effective capabilities, no unknown
living Chromium role and no external requests. Prior negative renderer
observations were not proof of a failed Chromium sandbox: the initial
process-role parser missed children. This is a substantial synthetic pass,
not a signed-image/live sign-in qualification. Production launch registration
and the exclusive owner viewer remain gated.

## Exclusive owner display implementation

The owner display is now a distinct root-custodied, one-use lease, with
private session and cookie directories, a pinned host Xpra binary and
join-before-exec resource group. The generic workspace/agent Xpra server
and its HTML/stream APIs remain untouched. It admits only a matching
trusted owner scope to a single private protocol socket; the browser receives
only its own X11 socket and authority. Viewer fencing precedes browser
teardown, and verified display cgroup retirement stops any orphaned Xserver
descendants. This display source participates in the exact runtime recipe
fingerprint.

[Actual Linux fixture evidence](../benchmarks/evidence/2026-12-27-native-owner-exclusive-display/README.md)
records an initial stale Xpra session/authority failure and three successful
fresh display fixtures. A full authenticated owner-viewer handshake and
production runtime factory remain unregistered; this is not real OAuth
qualification.

## Qualification-bound runtime factory and active viewer claim

The concrete factory validates the trusted workspace owner, exact live
workspace image pin, root-custodied nonoverlapping operator directories,
immutable signed native worker, pinned cgroup join and Xpra binaries, and
the independent qualification evidence before a request can be registered.
The v3 qualification schema additionally binds the Xpra executable hash,
authenticated owner viewer and separate display/browser resource group
acceptance. A v2 receipt, old fixture, missing image, or missing viewer
proof fails closed. The recipe fingerprint includes factory and approval
code; no automatic promotion or self-issued evidence exists.

Resource allocation is lazy: an exclusive reservation is retained by the
lifecycle before allocation or worker dispatch. The callback checks the
unchanged active approval through both independent cgroups, display startup,
browser launch and the worker startup receipt. Failed or indeterminate
allocation retains the exact scope instead of claiming clean retirement or
replaying. Viewer access requires an authenticated owner, active approval
identifier, unchanged scope digest and revision, verified worker startup and
live gateway/runtime. Only the first viewer connection is admitted; revoke
closes egress, then fences the viewer before process/display retirement.
There is still no general agent or public native-owner stream route.

At the 27 December 2026 check, Dragon's installed core image directories
contained no native-owner worker (17 digest directories checked).
The source Dockerfile already includes the native worker, but it still
requires an exact new signed image and acceptance of the actual owner
viewer relay before enabling live sign-in. Synthetic factory contract
tests are not production acceptance.

## Exact owner viewer relay

The native approval panel requests a distinct, short-lived host-authenticated
viewer ticket, bound to the workspace owner, approval revision, scope digest
and one-use nonce. The loopback-only binary WebSocket transfers opaque native
Xpra bytes to the exclusive AF_UNIX display socket, with no agent stream or
website HTTP interception. The approval action opens the native viewer directly;
replayed proof or ticket, remote origin, wrong scope and stale approval fail closed.
Owner loss, disconnect or revocation fences the lifecycle and retires resources.
The qualification recipe now includes the relay and proof source hashes.
The relay is covered by socketpair and UI contract tests; a real native Xpra
protocol handshake and signed image acceptance remain required before registration
of a live runtime factory.

## Actual private Xpra protocol acceptance

`python scripts/qualify_native_owner_display.py --protocol` extends the
Linux isolation fixture with a synthetic network-isolated GTK target. The
actual Xpra client negotiates an encoder, receives the announced window and
rendered pixels, acknowledges damage and sends keyboard and pointer events.
The application independently records the exact two expected input events.
Two independent Dragon scopes passed all checks including revocation and
resource retirement. The first pointer timeout is preserved. See
[receipts](../benchmarks/evidence/2026-12-27-native-owner-protocol/index.json).
The actual native display protocol and the separate authenticated binary
relay are now tested; the end-to-end Qt/WebSocket decoder, new signed
immutable worker image and complete live browser lifecycle still require
acceptance before production registration.

## Signed immutable worker acceptance

A previously published amd64 image `51fa6af0ca90adf27c18bf571ef71cfab059d83fabc411e4ef90eff510fb2108`
from [CI run 52009812745](https://github.com/Synsphere/Potbot/actions/runs/52009812745)
contains the exact native worker and supporting modules in current main. Its
Cosign signature, immutable layer/config digests and packaged module hashes
were independently verified on Dragon. The normal nested Chromium worker
ran directly from the read-only unpacked image without code overlay, with the
pinned exclusive Xpra display and a deny-all synthetic gateway.

After retaining a browser cgroup EBUSY cleanup race, the fixture now
retries bounded removal and separately retires the display and gateway.
A new run verified Chromium startup/window, renderer namespace isolation,
additional seccomp, zero effective capabilities and complete resource
retirement with no cleanup failures. See [signed fixture receipts](../benchmarks/evidence/2026-12-27-signed-native-owner-worker/index.json).
This supports the signed-image startup component only, not live OAuth
qualification or the actual Qt binary relay and session handoff.

## Actual authenticated desktop viewer acceptance

On Dragon, the native off-the-record QtWebEngine window and pinned offline
Xpra decoder connected through HomeServer's binary stream, the separate
HMAC-bound one-use owner ticket, and the real Linux native Xpra relay. The
rendered 320x160 synthetic GTK target recorded exactly one keyboard press
and one mouse press from the native canvas input handlers; foreign origins
and ticket replay were denied. Revocation removed the viewer, stopped the
application and retired the exact private display cgroup. The initial run
exposed a self-join/shutdown hang with websockets 17.1; the listener now
fences immediately and shuts down once off-thread. See [actual relay
receipts](../benchmarks/evidence/2026-12-27-native-owner-qt-relay/index.json).
The BFF and browser startup were isolated fixture adapters. No account
was used and production qualification is not yet granted.

## Concrete factory and signed viewer acceptance

The actual signed Chromium worker, exact canonical sandbox recipe, real
owner approval lifecycle and distinct native Qt relay have now run together
in an isolated Dragon fixture. A local synthetic TLS peer received real
Chromium ClientHellos, the renderer sandbox checks passed, the Qt decoder
rendered a real browser frame, and revocation retired browser/display groups
and the gateway. A separate private-network TLS fixture independently
verified hostname validation and opaque bidirectional exchange. The prior
GTK receipt covers exact keyboard/pointer delivery on the same native relay.

A derived, exact v3 **fixture candidate** was validated and pinned only in a
new synthetic workspace ledger. The real `QualifiedNativeOwnerRuntimeFactory`
independently admitted the signed image; the subsequent actual Qt and
concrete-factory end-to-end fixture passed. The existing production workspace
ledger, live image pin, and account remained untouched. See
[combined receipts](../benchmarks/evidence/2026-12-27-native-owner-signed-qt/index.json).
This is concrete runtime acceptance, not real third-party sign-in or live
registration. The approved host-only registration and actual BFF preparation
path remain to be wired and independently verified.


## Privileged controller channel acceptance

A separate root-side controller channel now preserves the unprivileged Xpra
supervisor boundary. Its one-use challenge authenticates the exact controller
UID and workspace/owner scope over a local Unix sequenced-packet socket.
The broker independently verifies approval and viewer proofs, transfers only
the authorized viewer descriptor, fences on ambiguous RPC delivery, and
retires the controller's approval scope on disconnect.

The disposable Dragon Linux cross-UID fixture passed twice, including a
forged owner proof rejection, replay denial, actual SCM_RIGHTS descriptor
transfer and byte exchange, explicit release, and retirement of both scoped
runtimes after controller disconnect. No external requests were made. See
[receipt and exact source digests](../benchmarks/evidence/2026-12-27-native-owner-operator-channel/index.json).
The runtime in this component test was synthetic; signed Chromium/Qt
acceptance is independently recorded above. This patch neither starts a
production broker nor grants live qualification. Remaining work is the
root-owned service bootstrap, live-controller connection and native
preparation path.


## Host broker service and native preparation bridge

The host-only broker entry point is
`python -I -m potbot.tools.native_owner_broker_service --host-policy <root-private-policy>`,
run only from a trusted root-owned installation. It requires a separately
provisioned exact root-owned private image pin ledger and qualification; it
does not generate credentials or qualify a runtime. The controller is
unprivileged, authenticates to a root-owned group-limited socket under
`/run`, and opts in through the private Xpra application policy
`nativeOwnerOperator: {"socket": "<exact host socket>"}`. The broker does
not replace existing sockets or silently reconnect after uncertain cleanup.

The local preparation BFF requests a short-lived proof of the complete
owner, workspace, session, account, exact HTTPS URL and opaque host scope.
The setup credential remains with the trusted host API; the Linux bridge
and broker independently verify the preparation proof. Preparation alone
does not launch or authorize access. The existing separate exact approval
and one-use viewer proofs remain required.

The actual Linux HTTP preparation, approval, binary WebSocket and
SCM_RIGHTS relay passed across the root/non-root boundary using an inert
synthetic runtime; forged preparation proof, wrong origin, replay, insecure
policy file and writable pin ledger were denied. Both scoped runtimes
retired; no external requests were made. See [verified receipts](../benchmarks/evidence/2026-12-27-native-owner-live-bridge/index.json).
175 focused Windows regressions passed (two Linux-specific skips) and four
Node BFF tests passed. This changes the qualification recipe fingerprint;
the prior signed Chromium candidate must be requalified against the new
recipe before host registration. No production listener or live policy has
been enabled. Remaining: repeat concrete signed Chromium acceptance with
this exact bridge, then provision the trusted host service and connect the
native desktop preparation/notification workflow.


## Concrete signed Chromium through the privileged broker

The broker-inclusive recipe was requalified as a **fixture candidate**.
The actual unchanged signed Chromium image and Windows Qt decoder passed
fresh renderer, native viewer, opaque TLS and retirement checks. The new
fixture candidate binds exact recipe
`d0e200a853c9bb1af8cd665fbb6e1aec849bc32fd406209f1d90e6ea1598fd51`
and evidence SHA-256
`8f82e0506457dbfd1c3da239923a487d089443dac8422addb1320f473ddd49fa`.

A second, integrated fixture used the actual root-only host policy loader,
existing synthetic root ledger in read-only mode, exact factory, protected
root listener, separately running unprivileged Xpra HTTP bridge, real
preparation/approval/viewer proofs and Windows Qt viewer. It rendered
945 x 1060 genuine Chromium pixels, forwarded three synthetic local TLS
ClientHellos, verified nested renderer isolation, denied remote origin
and ticket replay, and retired the browser/display/gateway and exact
cgroups. Both processes exited zero. See [combined evidence](../benchmarks/evidence/2026-12-27-native-owner-broker-signed/index.json).
No external requests or real account sign-in; no production qualification,
root policy or broker service installed. The synthetic TLS peer's certificate
was intentionally untrusted; independent TLS hostname verification passed.
Real owner keyboard and pointer input were previously verified on the native
GTK fixture, not on a third-party account. Next provision the trusted
host service from approved root-owned source and expose preparation in the
native approvals dock, then run the actual user-authorized sign-in.


## Native desktop setup

The native Approvals dock now has a **Prepare native private sign-in**
button. It captures only the initial exact HTTPS URL, explicitly enumerated
hosts, account reference UUID and purpose; it never asks for credentials.
The purpose is hashed locally. Preparation rechecks the current
workspace/principal before dispatch, passes the exact scope to the
host-proof-backed BFF route, and accepts only a matching pending receipt.
No approval or browser startup occurs on preparation alone. The existing
native inventory, notification and separately confirmed approve-and-open
flow handles the pending request.

Offscreen Windows Qt tests covered exact scope preparation, changed scope,
invalid URLs, preparation button dispatch and the separate notification
review without auto-approval. 177 focused tests passed, with two Linux
specific skips. The live host broker policy is not yet provisioned; the
installed main service was found offline. Do not claim live sign-in.
Deployment must bind the per-start host approval key to the broker and
establish the root-owned trusted image/qualification pin before enabling
the broker socket.


## Managed Windows/WSL host startup

The separately qualified native broker is now an explicit optional managed
service capability. Configure it using `potbot service native-owner enable`
(and disable with the corresponding command) for the next startup, **only
after** the host operator provisions the trusted root policy and exact
authoritative image pin. The default remains off. The Windows supervisor
launches only the fixed broker module from the protected managed WSL core
installation, after validating the exact registered WSL distribution. Its
ephemeral approval key is delivered once through the private parent stdin
pipe, never in the broker arguments or environment. The same key is already
inherited by the ordinary unprivileged Xpra bridge.

The broker accepts only the fixed scope-bound root-private policy
`/etc/potbot/native-owner/<workspace UUID without hyphens>/host-policy.json`.
It creates a unique generation under `/run/potbot-native-owner-<workspace>`
and an exact cgroup subtree, fails closed on stale custody, and removes only
its own key and verified empty runtime paths. Parent EOF before connection
or during a prepared owner request fences the entire scope; uncertain
retirement requires host reconciliation, not silent replacement. The
unprivileged bridge receives only the exact root-owned socket path. If the
optional broker is unavailable, ordinary Xpra is preserved and native
preparation fails closed.

The actual isolated root launcher passed both before-controller EOF and
cross-UID prepared-request EOF tests with the independently verified signed
factory preflight. The private key was removed and both generations retired;
no external requests or website access. The initial fixture correctly
rejected a guest-home/root-policy overlap, which was corrected in the
disposable fixture. [Receipts](../benchmarks/evidence/2026-12-27-managed-native-owner-broker/index.json).
57 focused Windows startup tests passed (11 Linux-only skips) with the
actual Potbot environment. This module is an independently tested host
startup wrapper; the existing signed browser and runtime recipe are
unchanged. The live root policy remains absent. Provision the exact
approved root pin and trusted deployment before enabling the flag.


## Live host policy provisioning and cold-stop context recovery

The operator-only provisioner in `scripts/provision_managed_native_owner.py`
uses the installed trusted WSL core source and a root-custodied signed stage.
It performs normal Cosign signature verification against the pinned official
GitHub Actions identity, validates all config/layer hashes and normalized
manifest mapping, exact packaged worker hashes and the separately accepted
recipe evidence. Default is check-only. Explicit commit creates a new
root-private policy and authoritative root ledger atomically; it never
launches a browser, approves a website or imports account credentials.
Existing policy is not overwritten.

The actual host passed check-only and explicit provisioning for the exact
accepted native image. Verified 18 OCI objects, fresh signer, root-owned
policy mode 0600; the next-start native broker setting was enabled. The
ordinary main service initially failed because one expired
`agent.context.placeholders` lease blocked the workspace image change.
The exact registered agent directory had all three empty single-link,
read-only, host-owned placeholder files. After positive managed-distro
stop proof, runtime exclusion and zero populated worker scopes, their
metadata was checked again, private recovery evidence retained, and only
lease generation 85 was reconciled by exact state/token/request/expiry CAS.
No file content was read, no effect replayed and no other lease cleared.
The shared WSL kernel boot ID remained unchanged, so the actual Windows-side
owned-distro stopped observation supplied the stop proof.

The new cold-start helper is limited to that create-only context operation;
it requires independent verified stopped-distro proof and refuses nonempty,
writable, redirected or unknown placeholders. Separate Linux synthetic
success, no-stop-proof and writable-file-denial fixtures passed. Original
live private receipts remain on the host; see [public-safe evidence](../benchmarks/evidence/2026-12-27-native-owner-host-provision-recovery/index.json).
The native-enabled main restart was initiated; this receipt does not claim
third-party sign-in completion.
