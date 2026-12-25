# Native qualification journal liveness

A new read-only audit, `potbot.evaluation.native_benchmark_liveness`, checks exactly recorded native requests against the pinned manifest and pairs each committed dispatch with a unique terminal receipt. It distinguishes an in-flight request, resource admission wait, stopped/unconfirmed worker, completed screen or run, and an unresolved request requiring reconciliation. A partially written last line is never counted. Report files may lag committed journal rows but may not claim extra results. For the exact single-enum decision/role response contract, it also regrades the recorded raw response and terminal finish; other response contracts need their independent scorer. Neither the helper nor its worker-active input establishes deployment identity or qualification.

Example (after independently verifying the owned process and endpoint):

```sh
python -m potbot.evaluation.native_benchmark_liveness /path/to/run --deadline-s 180 --worker active
```

A caller supplies the actual owned worker observation and the exact timeout for that run. A stale PID, process name, loaded model or growing log does not prove output. The helper displays the last committed scored case, timestamp, exact wire-verified dispatch count, unmatched dispatch and age, and never authorizes retry. It does not read any source media, dispatch inference, stop a process, or alter routing.

The attached public-safe observation captures two active native benchmark controllers (Nemotron technical audio-report qualification and a Qwen medium benchmark waiting for the resource gate) and two previously reconciled timeout journals. The first has actual scored results; the second has not dispatched a request. The two timeouts retain unresolved dispatches, not fabricated failures or successes, and do not authorize replays. The results are evidence of liveness and exact simple enum response regrade, not a new qualification.
