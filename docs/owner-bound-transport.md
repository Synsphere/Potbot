# Owner-bound Windows loopback placement transport

`models.owner_bound_transport.WindowsOwnerTransport` is the concrete
read-only-inventory and zero-content load/unload transport for the placement
coordinator. It takes a trusted, current manager pin resolver. It is deliberately
not configured in the existing live service yet.

An owner pin binds the exact IPv4 loopback runner endpoint/device, process ID,
Windows creation FILETIME, canonical binary path and SHA-256, opaque manager
incarnation nonce, startup/store profile SHA-256, and exact model source and
generation profiles. A pin is supplied by the operator-owned supervisor, not
deduced from an HTTP response, neighboring process, or occupied port. The
transport independently opens the pinned process with limited query/synchronize
rights, confirms it is alive, reads creation time and image path, and checks the
bounded on-disk executable digest. The manager must also pin the binary/store at
startup; reading a file hash later is not a substitute for trustworthy process
launch provenance.

Before sending any HTTP bytes, the transport establishes one IPv4 TCP connection
to loopback. Windows `GetExtendedTcpTable` is used to check precisely the
server-side **established** local/remote address and port tuple against the
pinned live PID, not only the listening port. Duplicate, absent, unverified,
changing or malformed tuples are refused. The process handle remains open.
HTTP is sent on that already checked socket, with no reconnect, redirect, proxy,
DNS resolution or retry. The owner pin and process liveness are checked again
before any accepted response. The HTTP reader enforces a single monotonic
absolute deadline on every socket receive, maximum response and header/framing
bounds. Duplicate/conflicting length/framing, incomplete, non-200, compressed
and oversized responses are rejected.

Only `GET /api/tags`, `GET /api/ps`, and a strict `POST /api/chat` with an exact
pinned model, empty messages, `stream:false`, and either exact approved loading
options with `keep_alive:"60s"` or `keep_alive:0` for unloading are accepted.
Arbitrary URLs, methods, prompts, nonempty messages, unknown tags, different
placement options and indefinite keepalive never reach the socket. Manifest,
residency, qualification and durable lease checks remain the coordinator's
responsibility. A transport error after durable intent is unknown, not a reason
to resend or unload somebody else's model.

## Production integration still required

The verified same-socket transport resolves the port replacement race but does
not itself identify which running server the operator owns. The supervisor must
publish and revoke its exact startup/incarnation pins through its private,
operator-controlled resolver, prove old process-tree teardown, and prevent an
untracked workload from changing its runner. A live `Authority` still needs
fresh resource and all-participant occupancy measurements, exact role/difficulty
receipt and profile/floor validation, authenticated owner/current idle
observations, and shared worker cooperation. The user-content generation path
must enforce an active scoped lease at actual dispatch; this transport rejects
inference requests and does not share credentials. GPU and CPU qualification
workers and live service must share one placement ledger and reservation before
activation. Existing residency checks and no-CPU-fallback behavior are unchanged.

Tests use a harmless separate Python child process on an OS-assigned ephemeral
loopback port, plus injected TCP rows. They verify actual process/socket binding,
correctly bounded reads and synthetic zero-content load/unload, wrong alive PID,
wrong birth and binary pin, invalid bodies, duplicate tuples, malformed HTTP
framing, and an end-to-end coordinator lease/load/unload through the transport
against a synthetic inventory. No actual model endpoint, VRAM allocation,
production process, credential or live service is touched.
