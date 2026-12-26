# Browser approval expiry and audit headroom

On Dragon, an independently approved DistroKid browser remained on an external
site security check while its 10-minute network approval expired. Its complete
syscall trace exceeded the existing per-worker 256 MiB quota, and the shared
workspace supervisor correctly failed closed for the entire active group.
Another approved Google Accounts browser had started by then, but never reached
a navigation acceptance test.

Treat an expired temporary browser gateway as the end of that browser's
authorized lifetime. Stop the exact browser gracefully and finish its audit,
rather than leaving an expired site repeatedly making denied requests. Also
retire controlled browsers at two thirds of the existing trace limit, leaving
one third for in-flight work and complete shutdown accounting. Do not increase
the hard quota, truncate trace records, reconnect lost accounting or weaken
the shared-workspace failure fence. A failed retirement or actual lost audit
still stops the entire affected active group; already-finalized historical
sessions are not rewritten. A retired browser requires a new explicit
authorization and session, never an automatic replay.

This change does not turn a read-only site approval into permission to submit
credentials or bypass a third-party verification challenge.
