# Potbot notifications in VibeFlow

A model can finish its part while Potbot is still working. In a standard
three-pass request, **Pondles** shows the draft, critique and synthesis as
three separate results. **Open CUE discoveries** shows the start and the final
outcome of the entire reasoning workflow. A direct model request produces
one result without a workflow completion.

[Watch both views update over the local socket (9 seconds, silent WebM)](implementation/media/vibeflow-workflow.webm).
In this Windows Qt recording, the workflow starts on the right. Three
synthetic results arrive on the left. The completion appears on the right
after synthesis. Both views show the newest record first.

## Startup and controls

Use the usual Potbot launcher with the repository lock. It installs the pinned
VibeFlow package before startup. The desktop, API server and hosted job worker
each request their own authenticated `Potbot-<PID>` Socket.IO endpoint and
ask VibeFlow to start or reuse the account's shared tray. Startup runs in
the background. The host uses a Windows named pipe or a Unix socket.
The process and tray must share the same account and operating system.
There is no Windows-to-WSL or container bridge.

Open the VibeFlow tray menu and check **Pondle notifications** and **CUE
notifications**. The tray can group bursts and pause popups. Check both
history views when diagnosing a missing popup. A transport acknowledgement
confirms receipt by the subscriber. It cannot tell whether the OS showed a
popup or anyone saw it.

Set these environment variables before launching the relevant Potbot process.

| Setting | Effect |
| --- | --- |
| `POTBOT_PONDLE_TEXT=0` | Keep only metadata for reasoning results. |
| `VIBEFLOW_PONDLES=0` | Suppress individual reasoning results. |
| `VIBEFLOW_CUES=0` | Suppress workflow and operational notices. |
| `POTBOT_VIBEFLOW=0` | Suppress both kinds of Potbot publication while retaining endpoint startup. |
| `VIBEFLOW_AUTOSTART=0` | Leave the tray alone and keep the producer available for subscribers. |
| `VIBEFLOW_MOVES=0` | Disable the VibeFlow endpoint, supervision and publishing for this process. |

## Individual results

![VibeFlow Pondles showing a synthetic draft, critic and synthesis with result text omitted](implementation/media/vibeflow-pondles.png)

*VibeFlow 0.3.0 in an isolated Windows Qt test. Each row has its own result
identity. The selected synthesis has no stored answer text.*

- The interactive API publishes a Pondle on a normal `stop` for reasoning
  routes. Fixed and tree workflows include the role of each invocation.
- A hosted reasoning job publishes after fresh observation and accounting.
  Reading a recorded observation does not send it again.
- The controller publishes a native checked result only after validating
  ownership, source, completion and the output contract. A first read of an
  existing native result can appear. Later reads reuse the job identity so
  the tray can deduplicate them.
- Direct non-reasoning responses, hosted non-reasoning results and ordinary
  Home coding model turns use metadata-only CUEs. An incomplete reply gets
  a distinct notice. A finished inference does not imply a valid coding
  proposal, a passing check or permission to apply changes.

## Workflow and operational notices

![VibeFlow CUE history showing a workflow start and completion with three invocations](implementation/media/vibeflow-cue.png)

*The separate workflow notice includes the invocation count for interactive
requests. The screenshot uses synthetic data from the private test tray.*

| Event | When Potbot publishes |
| --- | --- |
| Reasoning workflow | A fixed or tree run starts, returns its final successful answer, fails or is interrupted. A branch or evidence-gathering step cannot finish the workflow. |
| Resumable investigation | A new plan commits, or the writer commits the final stage, a block or an interrupt. Reopening a run or losing a concurrent update produces no second workflow alert. |
| Coding | A finished job awaits review, needs an answer, pauses, runs out of budget or finds changed source. |
| Background jobs | A worker claims or finishes a job, confirms cancellation, reports an uncertain result, or loses or regains its heartbeat. |
| Models and routing | Installation starts or completes, embeddings finish, a measured route reaches a benchmark outcome, or routing settings require a restart. Passing a benchmark does not grant model access. |
| Service | The API loads its configuration, worker database access changes, a component restarts, the service stops or a recovery alert occurs. |

CUEs use fixed messages, with an optional numeric invocation count. They omit
prompts, answers, exception messages, paths and task identifiers, even with
content logging enabled. Potbot omits individual tokens, download percentages,
background benchmark probes and routine health polls.

## Privacy and reliability

Pondles include a bounded 32 KiB UTF-8 answer prefix by default. Known
credential redaction cannot remove every confidential detail a model may
repeat. The account-local SQLite archive is plaintext. Use metadata-only
monitoring or disable publication on a shared service. No answer text is
sent in a desktop popup. Unknown token counts remain unknown.

The two background queues are bounded and independent. Cross-channel arrival
order can vary. A full queue, disconnected subscriber or stopped process can
lose an event. There is no history replay for missed sends. An unavailable
tray must never change a model answer, accounting, access control or job state.

## Verification

Run `python -m pytest -q tests/unit/test_vibeflow_pondles.py tests/unit/test_vibeflow_notifications.py`
with the locked development dependencies. The socket test uses the released
receiver, an isolated registry and a temporary archive. It exercises a
synthetic three-pass request and verifies the stored messages without
starting your tray. The routed reasoning integration tests require a
disposable PostgreSQL fixture.

On 17 December 2026 a local Qwen test on Windows also exercised the checkout
against an existing VibeFlow tray. It acknowledged three metadata-only
Pondles and the workflow start and completion. The Python 3.14 run additionally
confirmed a direct coding-role notification. A separate offscreen test
started a fresh Qt tray in a private registry and supplied the demonstration
media above. These checks do not qualify other operating systems.
