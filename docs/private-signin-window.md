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

Use Approvals → Prepare live private sign-in with an existing enrolled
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
