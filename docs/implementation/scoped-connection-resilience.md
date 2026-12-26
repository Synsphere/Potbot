# Scoped connection resilience under host load

The scoped worker launcher, independent kernel accounting collector and Xpra
readiness checks have separate bounded startup budgets. Retry only connection
establishment before an allocation request is sent, fresh TASKSTATS
registration before a child exists, or disposable read-only X11 probes. Each
attempt closes its failed connection, revalidates custody/peer identity, and
uses capped exponential backoff with jitter. An explicit rejection, malformed
reply, untrusted peer, incomplete trace, or lost lifetime collector remains a
failure. Never repeat a browser launch, approval decision, or guest command
after a request may have been dispatched.

The launcher allows up to 12 seconds for local socket connection, 35 seconds
for the allocation request/reply, and 55 seconds for the broker's subsequent
proxy handoff. TASKSTATS registration has a 15-second retry budget before guest
dispatch; the open exchange has a 25-second total deadline, coverage/close
exchanges 12 seconds. The monitored child must still prove cgroup membership
and nonempty owned tracing within 25 seconds. X11 setup probes have an 8-second
budget and Xpra readiness polling backs off to at most one second. Existing
outer browser admission deadlines, resource fencing, and post-exit audit
retention remain enforced.

Startup failures record their original preparation phase and sanitized
underlying errno before cleanup; a missing collector during finalization no
longer masks the initial error. A timeout during stale socket reconciliation
is not proof that a socket is inactive and cannot authorize unlinking it.
