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
