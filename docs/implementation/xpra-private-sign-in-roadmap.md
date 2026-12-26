# Same-window private sign-in

An authentication challenge must pause the original agent and open its actual
Xpra browser window for the owner to sign in, never a different browser or
profile. The public GET/HEAD approval remains separate and never authorizes
authentication.

## Sequence and acceptance criteria

1. Request explicit, expiring operator permission bound to workspace, agent,
   session, RP origin, account and task. This is not a remembered public host
   rule. Check registered passkey availability; absent or locked goes to handoff.
2. Reserve the current agent browser without transferring the lease or profile.
   Pause all ordinary RPCs (including DOM, screenshots, typing and evidence)
   at the supervisor coordinator; cancel/timeout fences until retirement.
3. Open that exact Xpra window for the owner. A protected per-window input
   grant must admit only that operator, browser generation and approved origin.
   During private input, disable all model capture, other viewers, logs,
   clipboard and keystroke recording. Do not use a workspace-wide input toggle.
   The operator may complete native login, MFA and consent.
4. A distinct authenticated HTTPS session capability is required for real
   cookies, form submission and identity-provider redirects. Keep the current
   public read-only gateway unchanged; independently approve exact additional
   origins. Do not open arbitrary direct networking or copy credentials/cookies
   from another profile. Deploy a signed image implementing the scoped
   authenticated transport and test with a disposable identity provider first.
5. Revoke the human input stream, independently verify identity/account and
   task on the same session, check the original grant again and resume only
   the original agent with its unchanged generation. New side-effecting
   operations still require their normal approvals.
6. Offer an explicit passkey enrollment only after successful account sign-in
   and operator consent. Use the actual website WebAuthn ceremony and an
   OS/native authenticator or appropriately isolated agent-owned authenticator.
   The agent's keystore binds a protected credential reference to RP ID,
   workspace, agent and account; private signing key remains in authenticator
   custody, never export existing passkeys or expose credentials to the model.
   Native presence/verification and provider policy remain authoritative.
   Verify enrollment with an independent subsequent assertion; support
   revocation, expiry and recovery.

## This milestone

Host-side session coordinator now has a private sign-in pause/admission
contract and original-agent-only verified completion. This is necessary
but not sufficient: it does not start an Xpra stream or supply authenticated
egress, an authenticator backend, or live account verification. Keep the UI
read-only until those trusted components are wired; no external-tab fallback
pretends to be the same session. Tests exercise cross-principal and origin
denial, blocked ordinary operations, revocation/expiry, failed verification,
closed input requirement, cancellation and preservation of original lease.


### Supervisor admission wired

For reserved agent sessions the host login controller now pauses the actual
Xpra supervisor coordinator before performing state readback or passkey
initiation. Only the trusted private login RPC with the exact handoff ID may
use the original lease while paused; ordinary observation, capture and action
RPCs are denied without dispatch. Grant revocation and expiry are rechecked
around private dispatch and independent verification. A verified adapter result
cannot release the agent fence by itself: authentication reconciliation
requires a trusted private-input closure callback. The verification callbacks
run outside the coordinator lock to avoid lock inversion with Xpra.

The per-window human input stream and authenticated egress are still separate
implementation and deployment milestones. No website login has been tested
by this change.


### View privacy barrier

Ordinary agent-window streams register with the same session coordinator
before connecting their Unix socket. A private sign-in pause prevents new
tickets/relays, hides that session from ordinary view inventory, terminates
existing frame relays, and waits for trusted closure acknowledgement of
both transports before any private login RPC may start. No acknowledgement
from a remote client can release the barrier. Timeouts preserve the fence.
Unrelated agent windows remain available. The display itself is still
read-only; a dedicated authenticated operator-only input stream with
per-window origin checks remains required before collecting credentials.


### Dedicated owner-only Xpra ticket

The trusted host can now issue a distinct, one-use private sign-in window
ticket after the original agent's viewer drain. It binds the original
session, agent lease, operator principal and handoff, rechecks a fresh
browser origin, and admits just one private viewer. Its socket is the same
private display, not another browser or regular desktop profile. Ordinary
tickets cannot gain this permission; existing token, path and full login URL
never appear in the ticket response. Revocation/origin drift stops liveness,
and verified resumption additionally requires that the actual private relay
has acknowledged closure.

This ticket remains host-only until the operator approval/request UI is
wired. It is explicitly view-only because the pinned agent Xpra server
still enforces readonly. The next step is a trusted per-window input gate;
the current patch does not authorize credentials input or authenticated
network requests. It does not claim a successful website login.


### Private operator page-input capability

The private owner window now has a host-only direct input capability for
bounded page text, navigation keys and left-clicks. The original active
viewer, agent lease, handoff, owning principal and fresh HTTPS origin must
all match. The worker checks the actual document origin again immediately
before dispatch and denies embedded frames; there is no untrusted CSS,
arbitrary CDP or script entry. Input receipts contain only sent status.
Raw operator events use the existing private process pipe, not Syn/model
browser commands, evidence previews or journals; uncertain dispatch fences
the session. The separate validator is inaccessible through ordinary
browser and host passkey RPC validation.

This is intentionally page input, not an OS authenticator or browser chrome
control. The protected approval/UI entrypoint and authenticated egress still
need wiring; native Xpra remains read-only. No actual account login or
secret-bearing transport was exercised by tests.


### Rendered whole-journey fixture acceptance

An opt-in Chromium test exercises the real private worker event path and
host supervisor/controller/coordinator: the original agent pauses, the
private viewer enters disposable account credentials, a test-only authenticated
route handler accepts the actual form POST, the browser receives a Secure
HttpOnly session cookie, and a fresh account request checks that cookie.
Verification and private viewer closure are both necessary before the original
agent can resume and observe the authenticated page. No fixture secrets appear
in the receipt. Two separate real Chromium WebAuthn tests also pass with a
test-only virtual authenticator.

The negative arm uses the production GET/HEAD route installation and proves
that form POST is blocked before any broker request. The positive arm uses
an explicitly test-owned route handler, not production network authority.
Headless browser launch and Xpra stream construction are fixtures here, not
proof of deployed native GUI or authenticated transport. The published receipt
is synthetic rendered acceptance only; no live account or native credential
store is qualified. Require a distinct operator-authorized authenticated
HTTPS capability, approval/UI binding, signed guest deployment and independent
same-session live account readback before promoting the real workflow.


### Scoped authenticated HTTPS transport

A separate private HTTPS handler now supports cookie-bearing GET/HEAD and
explicitly bounded same-origin form POSTs, using the existing AF_UNIX CONNECT
broker with independently verified TLS. POST paths and a finite attempt
budget are explicit; uncertain requests are never replayed. Cookies remain
in Chromium's cookie jar, with exact-host Domain enforcement and preserved
multiple Set-Cookie values. Top-level same-origin 301/302/303 responses become
an inert cookie-setting document followed by a fresh intercepted GET;
307/308 and cross-origin redirects are denied. Embedded frames and direct
networking remain denied.

The current public GET/HEAD handler is unchanged. The private handler is not
registered by the production browser worker yet: an explicit owner-approved,
session/account/task-bound activation and revocation gate must be wired before
deployment. Account cookies scoped to parent domains or cross-origin identity
provider exchanges require separate explicit admission, not automatic widening.


### Private transport activation and sealing

A separate closed host-only worker command family now activates the private
authenticated route. The AuthenticatedTransportGrant binds the original
login scope, account, task, exact form paths, expiry, POST budget and explicit
permission for read-after-sign-in. Activation requires an already admitted
exact CONNECT host and the original private handoff. The public host rules
cannot create this permission. The private route never falls back to public
routing on expiry or denial. Verified reconciliation seals all POSTs before
agent resumption, and cookie-bearing reads remain only when expressly
approved within the bounded expiry. A signed compatible worker and operator
approval/UI issuance remain necessary before a live test.


### Private account sign-in approval inbox

The trusted reserved-agent controller can register an exact proposed sign-in
with no initial credential or network permission. Its owner-only approval
card displays the origin, account reference, task digest, exact form paths,
attempt budget, expiry and requested read-after permission. A distinct
one-time HMAC-bound decision mints the original login and network grants and
activates the same private browser. Public host/always-approve decisions
cannot authorize this action. Revocation invalidates the callback and fences
the original browser. The tray notices pending sign-in requests.

This milestone supplies approval admission, not an authenticated website
receipt. The private-window ticket and input panel must still be connected
to the owner-facing approval flow, and a trusted host workflow must invoke
the request method when it detects an actual login gate.
