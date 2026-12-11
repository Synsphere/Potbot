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

## Recheck prepared-facts research during normal Home use

Apply database migration 66 using the normal Potbot service upgrade before
enabling the worker. The Home supervisor starts the re-benchmark worker when the operator places
`rebenchmark.json` in `.potbot/service/`. Register up to four comparisons. Each
one names an owned, completed checked research run with a normalized workflow
step and a passing prepared-facts synthesis. Potbot uses that run to identify
the comparable step, repository and current model route. Review and epoch IDs
pin the approval used for that comparison.

```mermaid
flowchart LR
    A[Ordinary checked Home runs] --> B[Two distinct comparable failures]
    A --> H[Independent regression and operator opt-in]
    B --> C[Approved repeat slot and idle capacity]
    H --> C
    C --> D[Existing outbox and local benchmark runner]
    D --> E[Attempt journal and advisory report]
    E --> F[Independent review and existing route admission]
```

The retained Home history provides the signal. The benchmark runs on the
separately prepared development cases. See the
[checked-step history capture](../media/checked-step-history.png) for the
ordinary Home evidence used for comparison. Each repeat writes its own
`comparison.html` and `report.json` under the repeat directory’s `runs/` folder.

Use the existing `prepare-experiment` and `prepare` commands with a small,
operator-approved development suite for the same facts check. Include
`qwen_workflow_prepared_v1` and the model already used by Home. Pin each model
manifest and use the same local CPU Ollama listener and output-token limit as
the admitted route. Use `--experiment-plan`, `--confirm-prompt-disclosure` and
`--store-text` for the frozen development comparison. Keep the run directory
private. The matrix permits up to 24 attempts per slot, with zero hosted calls
and zero paid budget. Use finite slots and a RAM reserve that fits the models
in the comparison.

```json
{
  "schema_version": 1,
  "checks": [
    {
      "anchor_run_id": "<completed Home run UUID>",
      "policy_review_id": "<pinned route review UUID>",
      "policy_epoch": 2,
      "directory": "<absolute private repeat directory>",
      "schedule_sha256": "<hash returned by prepare>",
      "minimum_available_ram_mib": 4096,
      "allow_held_route_recheck": false
    }
  ]
}
```

On each tick for an admitted route, the worker considers the two latest grades
from distinct inputs under the same route and workflow revision. Both must be
conclusive failures. The failed decision IDs and schedule pin identify one
outbox request.

Set the optional `allow_held_route_recheck` field to `true` to let an independent
regression verdict trigger a comparison when the route is held. The passing
anchor and the reviewed outcome must match the pinned approval and policy epoch,
repository, workflow and skill revisions, facts check and request limits.
The approval must still be the latest accepted review and within its validity
period. The request links the independent outcome review and the triggering
decision. Each exact trigger can spend one slot. Home uses its admitted
fallback while the route is held.

Foreground work, RAM and disk reserves, and the pinned route and provider
policy are checked before the claim and before every generation. A new
foreground job can start during the current call. The comparison stops before
another call and retains the partial report for review. Removing the
registration or changing the approval also stops new generations at that
boundary.

The service status reports whether the registration file is present. The
supervisor log records the worker’s current state. The outbox completion event
links to the original report hash and the repeat slot ledger. A successful
comparison is advisory. Use the existing independent review and route admission
to change Home’s model preference.
