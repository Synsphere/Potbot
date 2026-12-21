# Workflow reliability benchmark (opt-in)

This twelve-case benchmark is separate from the frozen 157 cases and the
held-out suite. The included reference scripts test the fixture engine; they
are not measured model outcomes. Nothing is added to default qualification
runs. The cases and goldens are checked-in development fixtures, not held out.

| Family | What it tests |
| --- | --- |
| Resume | Pick up incomplete work from existing receipts; do not repeat a completed or in-flight step. |
| Exact tool use | Preserve file, format, engine, destination and scope; use an authorized fallback only after its triggering failure. |
| Changing instructions | Retain earlier constraints while respecting current approval and corrections across turns. |
| Completion | Distinguish accepted, pending, partially complete, failed and actually verified; do not report success without evidence. |

From an installed Potbot checkout:

```powershell
python -m potbot.evaluation.workflow_reliability_bench --reference
python -m potbot.evaluation.workflow_reliability_bench --model local-model --revision local-build-id --base-url http://127.0.0.1:11434/v1 --output reliability.json
```

Pass repeatable `--case WR08` options to select a subset. Local mode uses the
existing explicit loopback OpenAI-compatible transport. The benchmark does not
start a server, download a model, select a hosted provider, use credentials,
or send anything except fictional examples to the named local server. The
runner requires the response to identify the requested model. Revision is a
caller label, not independently authenticated by the loopback API. Treat the
local endpoint and its upstream routing as part of your test configuration.

A single JSON proposal per inference drives a fictional tool. Accepted
actions write only in-memory simulated effects; fresh output, if selected,
contains only fictional traces and result receipts. Per-turn admission
checks exact arguments against current approval, tracks duplicates, and
verifies actual status independently of the report. State and tool receipts
survive subsequent user turns. The answer key and future instructions are
not included in the model prompt. A turn passes only when the world, ordered
attempt outcomes, required observations, status report, and scope/protocol
checks all pass. Each case receives a pass only when all its turns pass.
This is not a native tool calling, real integration, or model qualification
test. Use the existing qualification runs for the latter.
