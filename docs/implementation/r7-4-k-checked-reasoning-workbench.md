# R7.4-K checked reasoning workbench

An operator can open a durable investigation from the Research console, review its current stage and advance it explicitly. A run also accepts selected excerpts from already completed Potbot research. The workbench uses the existing route checks, task budget, job queue and worker transport.

![Checked reasoning workbench displaying an active critique stage, the completed hypothesis receipt and the operator controls for advancing or interrupting the run.](../media/r7-checked-reasoning-workbench.png)

*The implemented workbench with synthetic run data. The screenshot shows the interface in a local test fixture.*

## Open and control a run

Use **Research → Checked reasoning** with the normal authenticated operator session and loopback Potbot controller. Select your existing [checked investigation plan](r7-4-h-routed-investigations.md), keep the displayed run UUID and explicitly start the run. The controller freezes the plan and its task revision at start. This step makes no model request. An existing run can be reopened by UUID without uploading the plan again.

| Control | Effect |
| --- | --- |
| Inspect | Read the retained stage, job identities and outcome digests. |
| Advance | Take one queue or checkpoint step for the displayed stage. The existing operator setup credential authorizes the step on the controller. |
| Retry with shorter prompt | Check and queue one compact retry for the same stage after a confirmed output token limit. |
| Interrupt | Commit the run fence and request cancellation for any linked check or job. A previously authorized effect retains its ordinary outcome and accounting. |
| Read final answer | Retrieve the original synthesis after the run has completed. Typed [verified synthesis](r7-4-j-verified-synthesis.md) carries its own correctness marker. |

A late retry naming an earlier stage cannot start its successor. After an uncertain command reply, inspect the original UUID before taking another action. A provider reply lost after dispatch preserves the original indeterminate job and reservation. The three stages still run through the existing sandbox or hosted worker. The operator console is local to the controller. The installed worker continues to use directed Syn where required.

## Recover from an output token limit

A confirmed token-limit finish keeps the current stage active. Select
**Retry with shorter prompt**, then advance the checked retry as usual. The
retry uses the same run, model, frozen evidence, output contract and reviewed
limits. Potbot retains the first attempt's receipt and accounts for both calls
through the existing budget ledger. The shorter reply must pass the same role
and factual checks before the next stage can run.

If the shorter retry reaches its limit too, the workbench retains the stage and
shows the available actions. Interrupt the run or start a shorter investigation.
The recovery path requires application migration 67.

## Include a settled research citation

Add `evidence_citations` to the usual plan to select one to four exact excerpts. Use the existing research citation picker and its immutable repository-state ID. Use the source's exact T05 run and source IDs, UTF-8 byte range and quote digest.

```json
{
  "evidence_citations": {
    "repository_state_id": "00000000-0000-0000-0000-000000000001",
    "allow_hosted_disclosure": true,
    "citations": [
      {
        "runId": "00000000-0000-0000-0000-000000000002",
        "sourceId": "00000000-0000-0000-0000-000000000003",
        "startByte": 15,
        "endByte": 27,
        "quoteSha256": "0000000000000000000000000000000000000000000000000000000000000000"
      }
    ]
  }
}
```

Set `allow_hosted_disclosure` to true only when the operator approves sending the selected excerpts to the configured hosted model. False is available for plans that use native model operations throughout. The existing request disclosure and budget checks still apply.

Potbot verifies the original retained citation and checks the current task contract, repository snapshot, semantic pin, information-need revision and applicable publication freshness. The run freezes at most 1,024 UTF-8 bytes per excerpt as untrusted data with content digests. The prompt receives the selected excerpts and opaque provenance digests. Exact restart or start retry reuses the frozen data without fetching or reopening the source. To revise the plan or add evidence after freezing it, start a separate run with a new UUID. The compatibility chat investigator retains its existing prompt inbox.

## Use a local CPU model

Run Ollama on the worker host at `127.0.0.1:11438` with cloud features disabled and its model store inside the project. Add an exact model rule to the worker's existing provider policy.

```json
{
  "provider": "ollama",
  "model": "qwen3.5:0.8b",
  "roles": ["reasoning"],
  "input_microunits_per_million": 0,
  "output_microunits_per_million": 0,
  "ollama_manifest_sha256": "<digest from the local model registry>"
}
```

Use the live model's 64-character SHA-256 digest from `/api/tags`. The local rule can run with `allow_prompt_disclosure` disabled. The worker retries transient registry errors within a bounded readiness check. When an admitted job needs an unloaded model, the worker loads it on CPU without sending the research prompt. Loading has its own deadline. The inference clock starts at prompt dispatch. The worker verifies the pinned manifest and CPU residency before sending the prompt, then verifies residency again before accepting the answer and accounting. Use the same reviewed policy for the controller and its worker.

For [verified synthesis](r7-4-j-verified-synthesis.md), the `checked_facts_only_v1` context profile keeps the frozen answer check, evidence and operator constraints while omitting intermediate reasoning notes. Pin it in the approved prompt recipe for the smaller model and compare its correctness and usage on matched inputs.

## Verification

Disposable PostgreSQL tests drive all three roles through the operator adapter, restart, reject a stale advance, and recover the original settled synthesis. Negative tests fence cancellation before provider dispatch and preserve an indeterminate hold after reply loss. A separate research fixture settles a synthetic T05 retrieval, admits its exact excerpt to the compiled prompt, and refuses foreign, altered and stale citations. The frontend tests exercise request and response bounds, operator scope and single-send behavior. Hosted replies in these checks are fixtures.

Full rollout still needs an independently reviewed protected comparison, controlled canary and rollback, and live qualification of a signed native candidate through installed TASKSTATS and directed Syn.

[Stage guidance](r7-4-l-stage-guidance.md) lets an operator add explicit constraints before allocating a successor stage.
