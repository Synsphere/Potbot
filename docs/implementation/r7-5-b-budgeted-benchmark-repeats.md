# R7.5-B budgeted benchmark repeats

Freeze a finite repeat plan on the host that will run the benchmark. An existing
host timer can invoke the repeat command on that host. Each tick considers the
current time slot and uses the existing benchmark runner, disclosure checks,
provider gate and receipt formats.

```mermaid
flowchart LR
    P[Approved inputs, time slots and caps] --> T[Host timer tick]
    T --> L[Exclusive lock and durable slot claim]
    L --> B[Existing benchmark runner]
    B --> E[Original attempt journal and report]
    E --> D[Completed slot or schedule hold]
```

The diagram shows the headless command flow. The commands and receipts below
are the inspectable interface. They can be exercised with the pure reference
suite and no provider credentials.

## Prepare a zero-paid-call repeat

Run these commands from the Potbot source checkout. Choose an existing private
parent directory with access permissions that restrict the frozen benchmark
inputs to the owner. The schedule directory must be new.

```sh
uv run --locked python -m scripts.benchmark_agentic_models pin-reference \
  --output "$private/reference-models.json"
uv run --locked python -m scripts.benchmark_agentic_repeats prepare \
  --directory "$private/repeat" --start "$first_utc_slot" \
  --interval-minutes 1440 --slots 4 \
  --suite examples/agentic-benchmark/atomic-reference-suite.json \
  --models "$private/reference-models.json" --variants generic
```

Use an ISO 8601 start with a UTC offset. Record the returned
`schedule_sha256` in the timer configuration. Use the same directory and hash
on every tick. The plan also pins the host name and the runner's main source
files. Code updates, moved plans, or altered frozen input bytes require a new
review and plan.

```sh
uv run --locked python -m scripts.benchmark_agentic_repeats tick \
  --directory "$private/repeat" --expected-pin "$approved_sha256"
```

The timer may poll more often than the interval. Potbot processes one current
slot at most. Missed slots expire without backfill. Reports are compatible
with the existing benchmark monitor using `--history-dir "$private/repeat/runs"`.

## Fund hosted attempts explicitly

Hosted schedules also need the existing provider policy, explicit prompt
disclosure and paid opt-in. Supply `--calls-per-run`, `--cost-per-run`,
`--calls-total` and `--cost-total`. The cost values are policy-estimated
monetary microunits. The complete slot count multiplied by each per-run
ceiling must fit its total ceiling. The ordinary runner also validates the
whole matrix and applies the approved provider rates and caps before dispatch.
Credentials continue to resolve from the host vault.

Every claim consumes the slot and reserves its full ceiling. An interrupted
claim, lost reply, invalid report or identity mismatch holds the plan for
operator review. Retain the original ledger and runner receipts when checking
what happened. A separately approved plan is required to resume. Benchmark
reports and estimates remain distinct from provider billing and model
qualification.
