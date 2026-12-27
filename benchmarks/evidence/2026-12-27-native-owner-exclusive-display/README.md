# Exclusive native owner display: Linux synthetic acceptance

On Dragon, the first fixture exposed two defects: Xpra's root-owned protocol
socket can have a non-root group while still being mode 0600, and its child
Xvfb can outlive the Xpra process. The specific abandoned synthetic Xvfb child
was gracefully reaped, and only its verified inactive socket and ephemeral
authority were removed. Later fixtures used the existing pinned cgroup join
helper and successfully retired every dedicated leaf.

Further startup diagnostics found Xpra reusing a stale global session
record and launching Xvfb with an earlier fixture's Xauthority path. The
fixed recipe explicitly sets a unique root-owned session directory, socket
directory, Xvfb command and fresh authority. It disables HTML/HTTP, sharing,
client takeover, D-Bus control and launch, clipboard, file transfer, printing,
notifications, tray and media forwarding. It uses a separate network namespace,
one private Unix protocol socket and a direct authenticated X11 setup check.

The 01:45 fixture and both consecutive 01:47 fixtures passed with the actual
installed Xpra and join helper, zero external requests, no browser or account
data. The final two runs additionally asserted viewer closure immediately
on fencing, before display/cgroup retirement. All verified:

- Root-owned private display starts; the scoped cgroup is populated.
- An unauthenticated X11 setup is rejected.
- Wrong owner scope and a duplicate viewer claim are rejected.
- The exact owner scope can claim one connected private protocol socket.
- Revocation makes the lease unhealthy and fences the viewer.
- The viewer socket closes, the authority is removed, and the resource leaf
  and fixture cgroup root are removed. Zero fixture cgroups remained.

The preceding negative fixed-field receipts are included, not discarded.
This is **not** a completed native viewer handshake, visual/input acceptance,
signed-image qualification, authenticated browser session, or production
route. The connected socket is the host-only stream primitive. The next
stage must bind the real runtime factory and exact authenticated owner relay
to the qualified immutable image; no agent stream or live API is registered
here.
