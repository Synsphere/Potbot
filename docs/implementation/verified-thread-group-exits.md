# Verified normal thread-group syscall interruptions

A stopped Chromium worker on Dragon returned exit code 0 and accounted for
all 386 traced PIDs through independent kernel TASKSTATS. Its audit remained
indeterminate because six pending syscalls had no continuation: two poll
waits, three epoll_wait calls, and one decoded pipe read. Two threads were
created by another member of their kernel TGID rather than the leader;
one group issued its normal exit_group(0) from a nonleader member.

The independent sealed-tail proof now accepts those exact cases only with
complete same-TGID traced CLONE_THREAD ancestry, a unique verified normal
exit_group witness, valid leader and member terminal timestamps, and an
unfinished readiness wait or exact decoded pipe-only read. A completed
syscall or file operation is never fabricated. Missing ancestry, ambiguous
witnesses, path/socket/unknown reads, abnormal exit or mismatched timing
remain indeterminate. The independent audit verifier recomputes the same
proof and verifies the recorded unknown outcome totals.

Historical fault receipts are not rewritten; future browser stops must
still pass every existing hard limit, process and trace integrity check.
