# Private operator sign-in window

After an explicit private sign-in approval, Approvals can open the original
agent Xpra session through a separate exact owner-confirmed decision.
This decision increments the revision and cannot be replayed. It issues
a single-use read-only Xpra ticket and an independently random input
capability, retained only in the private operator panel. Input is admitted
only after the relay connects and is fenced when that relay closes.
The ordinary view inventory, routing, public HTTPS rules, and agent tools
never receive this capability.

The private panel shows the original page and provides explicit bounded
text and navigation keys into the existing page-input pipe. It does not
operate browser chrome or native OS authenticator prompts. Text is
transient, masked, not echoed in responses, and not added to agent
observations or evidence. No automatic action retries are permitted.
The view is not placed in the ordinary workspace stream hub.

Closing the panel does not prove authentication. The original agent
remains paused until the host independently verifies the account and seals
the authenticated transport. Real provider-specific authenticated readback
and native authenticator presence remain separate deployment acceptance
requirements. The live Home workflow must create the private sign-in
request through its trusted operator path; an ordinary browser approval
does not grant private sign-in authority.

Validation for this change: 48 focused Python regressions on Windows,
one genuine Unix socket test in WSL, two rendered Chromium fixture tests
(using synthetic credentials), full frontend TypeScript check, and Ruff.
The fixtures are not a live DistroKid or Google sign-in qualification.

## Live browser preparation

Use Approvals â†’ Prepare live private sign-in with an existing enrolled
agent, opaque account reference, exact public HTTPS login URL and task.
The operator confirms a fresh public read-only navigation first. The host
creates a disposable exact-host CONNECT gateway mounted into that original
agent browser only; it never changes the shared workspace host allowlist.
The nominated POST paths and submission budget remain proposals until the
separate private sign-in approval. No credential data is accepted here.
A setup ID is consumed before launch and is not replayed after failure.

The original agent lease is paused as soon as its pending request exists.
The approval then activates the authenticated transport against the
session's own broker (not the shared host selection). An owner can open
the same original private Xpra window as described above.

This is the installed operator acceptance entry point. It is deliberately
not a general model tool or an automatic claim of successful account
login. Provider-specific independent verification and the Home workflow
continuation must still be tested on the deployed signed image. With no
known authentication POST path, leave the proposal empty; the system will
not guess or widen a site's submission authority.

Validation: 44 focused Python tests and full frontend TypeScript check,
plus Ruff. Test setup uses a controlled supervisor and fake transport;
actual installed browser and provider verification remain deployment tests.

## Managed Windows/WSL installation

The managed system-image startup now admits a bounded private agent display
pool only after the authenticated operator is healthy. Workspace identity
and name come from the already-scoped operator database; the display
root is private, owned by the operator, and outside guest storage.
If this capability cannot be admitted, ordinary operator Xpra remains
available and a separate unavailability message is emitted.

An empty agent registry is not a valid existing agent. On the live
sign-in preparation form, explicitly select **Enroll new dedicated test
agent** to create a new host-selected agent identity and canonical context
through the installed lifecycle. The enrollment is tied to the setup
request and not a broader credential or browser permission. Previously
enrolled agents remain selectable; an indeterminate preparation is not
retried. A separate private sign-in approval remains compulsory.

Live deployment evidence, 26 December 2026: merged host 114e21f,
signed system image beb2810 (digest b653a826â€¦77b7), 15 OCI blobs and the
two guest browser source SHA-256 hashes verified. The new signed image
was activated on Dragon, sandbox smoke qualification passed, and UI,
approval inbox, Xpra application and agent-inventory APIs returned 200.
Workspace identity and configuration hashes unchanged. The installed
generated policy lacked agentDisplays and the actual registry had zero
agent homes before this correction; no provider sign-in was claimed.

This correction passed 23 focused Windows tests, one POSIX-owner-only
display-root test in WSL, the full frontend TypeScript check, and Ruff.

## Host-signed preparation authorization

The Windows API validates the existing distinct native operator setup
token. The Linux Xpra bridge receives only a short-lived, HMAC-signed
preparation proof bound to the exact canonical command, owning workspace,
request UUID and issue time. The proof is domain-separated from ordinary
browser approvals and cannot authorize them. It binds the nominated
agent, account reference, URL, task, POST paths, submission budget and
authenticated-read choice. Expired, altered, foreign-workspace, token-only
and missing proofs cannot launch an agent. The BFF never forwards the
Windows setup credential to the WSL browser bridge.

On Dragon, merged a00458d restarted with the verified beb2810 signed
image and admitted the managed agent display pool. The first exact
read-only DistroKid preparation returned HTTP 403 before enrolling any
agent; the native registry remained empty. This correction removes the
guest setup-vault lookup from this preparation route while retaining
host-side validation. No previous request or account submission is
replayed. Actual provider sign-in is not yet verified.

Validation: 44 focused Python regressions, the patched native Linux
HTTP bridge test (token-only and modified payload refused), two BFF
tests, complete TypeScript check and Ruff.

## Windows source staging and enrollment recovery

The first signed preparation on the live Dragon installation (88fe1de)
passed host authorization and reached agent-home provisioning. The Linux
runtime rejected all nine checkout skeleton files: their CRLF-normalized
bytes matched the reviewed SHA-256 pins exactly. The failed provisioning
left only an empty unregistered home and indeterminate generation 51.

Windows source bundling now restores only the canonical bytes of the
explicitly pinned skeleton files, and computes the staged-source digest
from those same bytes. Any other content alteration still fails. The
Linux installer continues checking exact pinned bytes and now preflights
before acquiring the home write lease or creating a directory.

The host-only empty-provision recovery accepts only the exact failed
identity and generation, refuses registered, nonempty, redirected or
foreign-owned homes, uses nonrecursive rmdir and retains an independent
private evidence receipt before reconciling that exact lease. No replay
or other lease modification occurs. The live failed test-agent generation
51 was reconciled with empty-home receipt SHA-256
8bb5a7e31a8128f765cb8202e5c260548ff34dd4ff4398a7fdc0d5e13ce78b82.
The live registry and leases were rechecked afterwards; the user workspace
and existing agent files were not altered.

Validation: 27 Windows-compatible tests, an actual isolated Linux
fixture checking nine canonical hashes, rejection of nonempty recovery,
exact empty reconciliation and new agent-home provisioning. Provider
authentication is still unverified.

## Audited private agent browser launch

The live Dragon attempt on 6853d5e verified all nine installed skeleton
hashes, completed real agent-home provisioning and context registration,
and started private Xpra display :411. The private browser preparation
then returned 409 before a Chromium session was registered. The private
Xpra log recorded readiness and retirement. The installed WSL preflight
was independently exercised: with scoped_worker=False it denied Windows
shared filesystem visibility; with scoped_worker=True the same host
preflight passed. The agent display path had omitted this flag even
though the outer supervisor uses the installed audited scoped launcher.

The flag is now propagated only from that supervisor. The pool refuses
it without an audited scoped-launcher configuration and the exact
controlled-browser recipe. Existing process supervision and physical
memory cgroup requirements remain in force. The unscoped generic agent
backend retains its existing denial. Startup failure diagnostics emit
only fixed phase codes and exception class, not input, credentials, URL
parameters, raw exception details, or browser content.

Validation: 23 focused Windows regressions and an actual Linux fixture
confirming the real WSL mount preflight, the audited flag forwarding, and
denial of an unmonitored scoped launch. The registered live test agent
is retained for a new explicitly admitted attempt; no prior operation
or credential submission is replayed.

### Repeat private sign-in preparation after expiration

A completed application remains in the operator's historical inventory. Its
private display is retired once for that application, even when the same agent
later receives a new display. A reservation that is still unwinding may retry
its own cleanup but never stop a replacement display. An unresolved prior
application prevents replacement admission. Audit failures remain indeterminate;
use the existing stopped-WSL recovery with independent quiescence evidence,
never replay the original request.

### Native Potbot desktop approval dock

The native workspace now polls the existing exact approval inbox and reveals
its Approvals dock for newly pending requests. The owner can review the exact
scope, decline, approve one request, remember a read-only host, revoke a
remembered host, or review a tested tool activation. No service bearer or
setup credential enters the widget. A private sign-in uses one explicit
**Approve and open private browser** decision; after verified approval,
the native viewer requests its separate revision-bound, one-use ticket.

The original agent's window uses the existing offline Qt Xpra decoder and
local-only binary relay. The ticket and private input token stay in the Python
process; only the owner may send explicit masked text or named keys. The UI
does not accept input for zero-POST demonstrations. The native viewer is
retired when the approval expires, connection is lost or the owner closes it.
No automatic replay or claim of authentication. A native browser/OS passkey
dialog and independent account verification remain separate work. The web
approval inbox remains a fallback, not the primary native workflow.

The VibeFlow tray can request the native review dock over a same-user local
Qt socket. The fixed request carries no authorization. Potbot refreshes the
inbox and, when exactly one request is pending, shows that decision's native
confirmation. Multiple requests require selection. Closing or refusing the
confirmation never mints an approval or view ticket.

The tray first delivers a focus-only native review request as soon as a new
notice is observed. This makes the actual Potbot confirmation the notification,
rather than relying on a Windows toast activation. The tray's separate review
button is only a fallback when native delivery is unavailable. The native
confirmation stays foreground while awaiting an explicit owner decision.

### Exclusive full native operator control

A preparation requesting nonzero, exact login POST authority creates a
dedicated owner-only interactive Xpra display. It is never listed or admitted
through ordinary agent view tickets, even after a private stream closes.
The one-use private ticket is issued only after the exact owner decision and
excludes ordinary viewers and Cog calls. Its different mode is bound to the
same display inode, agent, workspace, reservation and private handoff.

The native Qt decoder enables normal mouse and keyboard input only after the
owner stream connects. It provides actual Chromium window and dialog control;
clipboard, file transfer, printing and unrelated application launch remain
disabled. The host checks the active grant and stream identity on each relay
packet. It does not query the document through CDP while human control is
active, so native dialogs do not themselves block the liveness check. No
page-input RPC is admitted for a raw-input owner stream. Closing or expiring
the grant fences the stream; model use still requires independent account
verification and authenticated transport sealing before resumption.

Zero-POST preparation demonstrations retain the read-only display. DistroKid
public login handler uses the exact path /api/loginCheck/ (with a query) and
a separately hosted CAPTCHA; full operator input does not itself grant
cross-origin network or verification authority.

### Sandbox-wide browser context (Wyndlet migration)

The operator approves a sandbox browser sign-in, not a particular visible
window. All top-level pages of its current Chromium context (original tab,
secondary popup and new tabs) share the normal browser cookie store and
the single approved transport budget. No credential state is exported or
copied, and other contexts remain isolated. The root-page fence has been
replaced by exact context membership; child frames and worker requests
are still denied. POST sealing and revocation cover every page together.
For a popup's initial GET issued before Chromium exposes a frame, the
context route returns an inert local document and performs a new GET only
after the top-level frame is observable. It never forwards the frame-less
request or its cookies. This bootstrap is limited to eight attempts and
cannot authorize a new origin or retry a POST.

This is **same-context, same-origin** session sharing. Cross-origin identity
provider and challenge resources still require a declared transaction scope,
authorized together by the operator's single sign-in decision, not one
click per popup. A later milestone must reuse the same sandbox-owned browser
context across independently requested windows, retaining session state
according to the sandbox lifecycle. The current patch neither shares
credentials between independent browser contexts nor extends the login
grant to arbitrary hosts, and does not change the signed image in place.

### Single operator approval for Google identity-provider popup

The optional, versioned `identityProvider: "google-v1"` preparation
includes Google sign-in and reCAPTCHA in the same owner-reviewed transaction.
Preparation remains exact-host read-only. After approval only, an exclusive
operator-controlled broker temporarily adds the five named provider hosts;
the browser route limits identity and challenge URL paths, denies unrelated
origins, has a separate 24 POST provider budget, and never replays a form.
The primary site's explicit POST paths and budget remain independent.
The native and web reviews expose the scope. Google OAuth and GIS guidance:
https://developers.google.com/identity/protocols/oauth2/web-server and
https://developers.google.com/identity/oauth2/web/guides/get-google-api-clientid;
reCAPTCHA resource hosts:
https://developers.google.com/recaptcha/docs/faq/.

All pages share the sandbox's one browser context. Identity popups may
navigate between approved provider and primary origins; only declared
GIS/challenge subframes are admitted, with static resources read-only.
Cookie scope remains constrained; Google account cookies may use their
normal google.com parent domain, static hosts receive no cookies.
The existing native operator handles sign-in, consent and challenge UI.
No automated challenge solving, external account authentication, or
unrestricted browser egress is introduced. On verification or revocation
the host removes provider CONNECT routes (including active relays) and
the worker seals submissions and denies provider traffic before returning
the original authenticated primary-site context to the sandbox.
This is a candidate profile, not proven compatibility with Google's live
login endpoints. Reload the original page after approval if its public
read-only preparation blocked scripts. Any additional provider route
requires a reviewed versioned scope, never silent expansion.


### DistroKid Google sign-in intermediary

The DistroKid sign-in screen was observed navigating to
`https://auth.distrokid.com/oauth2/authorize` when the owner clicked Google.
The separate `identityProvider: "distrokid-google-v1"` profile is valid only
for `https://distrokid.com`. The owner sees both the Google hosts and the
additional exact intermediary endpoints before approving. The existing
`google-v1` and remembered read-only approvals are unchanged.

The intermediary allows only top-level GET/HEAD navigation to
`/oauth2/authorize` (Google identity provider, one HTTPS DistroKid `/signin/`
return URL) and `/oauth2/idpresponse` (the documented OAuth callback for
Cognito custom domains). See the AWS authorization and federation endpoint
documentation:
https://docs.aws.amazon.com/cognito/latest/developerguide/authorization-endpoint.html
and https://docs.aws.amazon.com/cognito/latest/developerguide/federation-endpoints.html.
No extra POST routes, token API, parent-domain cookies for the intermediary,
background requests, other subdomains, or persistent permission are admitted.
Sealing or revocation removes the intermediary together with the Google scope.
The rendered Chromium journey uses synthetic responses and confirms the popup,
callback, cookie isolation, shared primary-site session and route denials;
it does not establish live account authentication. A new separately approved
transaction on the updated signed browser image is required for a live retest.


### Bounded pre-approval navigation

Private sign-in preparation uses a host-only, commit-completion navigation
on the original reserved agent browser. A confirmed HTTP document can be
shown and the owner asked for an approval without waiting for every parser-
blocking script to finish. The read-only broker still intercepts requests,
the navigation still follows only bounded same-origin redirects, and the
preparation checks a committed final exact origin and non-redirect response.
The commit receipt is not authentication evidence or a claim about fully
loaded content. Ordinary navigation still waits for DOM content and returns
the title. Only the host constructs the commit-only command, and the
transport must still be inactive; public Cogs cannot request it. No old
navigation or form submission is replayed. A failed attempt is fenced as
before. Broker failures emit only aggregate fixed diagnostic labels, not
hostnames, URLs, cookies, proxy tokens or raw exceptions.



### Multiple content security policies

A credential-free public probe of Google's OAuth authorization endpoint
returned HTTP 302 with two Content-Security-Policy header fields. The
broker formerly rejected this valid response as an ambiguous duplicate.
Both HTTPS transports now serialize every CSP header into the bounded,
comma-delimited CSP policy list defined by
https://www.w3.org/TR/CSP/#serialized-policy-list .
Chromium must enforce each policy; no policy is dropped or relaxed.
Other ambiguous private response headers are still rejected and cookies
remain separately validated. Inert redirect placeholders still use the
existing strict local policy. Navigation rejections log only a fixed phase
and reason category, never the URL, OAuth state, cookies or exception text.
This is verified with synthetic TLS and rendered Chromium, not a live
account authentication claim.

## Standalone owner-browser transport

Provider authentication must respect the provider's browser requirements; see
[the standalone owner-browser design and first opaque transport milestone](native-owner-browser.md).
The intercepted profile is not a qualification of Google OAuth. The new
native-owner transport requires a distinct explicit grant and remains unwired
until the isolated browser launcher and user-controlled handoff are qualified.
