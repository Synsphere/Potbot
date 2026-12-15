# VibeFlow Pondles

A Pondle is a completed reasoning-model result. It is independent of PixelCue
CUEs, bitmap moves and generated assets. This increment emits only
`reasoning.result`; model start, loading, failure, coding, tool and progress
events are not Pondles and are not published by this integration.

## Install and startup

1. Apply and publish VibeFlow 0.3.0 from its corresponding patch and confirm
   the tagged release succeeds. Do not overwrite the published 0.2.0 tag.
2. Apply this Potbot patch, run `uv lock` in the repository (also resolves the
   existing FlowProviders pin), inspect and commit `uv.lock`. Use normal locked
   startup thereafter. No dependency installation occurs at inference time.
3. Quit older VibeFlow trays and launch Potbot. Its native desktop, host API
   server and hosted job worker request a `Potbot-<PID>` local IPC service
   and the shared tray supervisor. They do not reuse RasterMoves' endpoint.
   Independent instances use their own service and the same account tray.
4. Open **Pondles** in the VibeFlow menu. Normal completions display a provider,
   model, role, completion time, available token counts and the result. This is
   a monitoring view, not an authority/qualification signal.

The named-pipe/Unix-socket transport is same-account, same-OS session only.
It does not cross the Windows/WSL or container boundary. No sandbox mounts,
network allowances, worker privileges or control interfaces are changed. For
headless service accounts, remote/shared installations and isolated workers,
set `VIBEFLOW_AUTOSTART=0` to leave the tray alone while keeping the
producer socket. `POTBOT_VIBEFLOW=0` separately suppresses Pondle
publication, without changing producer discovery.

## Coverage

- A fresh completed hosted job with role `reasoning` and normal `stop` is
  published once, after existing observation and accounting. Its result text
  comes from the existing credential-redacted output stream. Retries that read
  an existing observation, incomplete replies and coding jobs are excluded.
- The interactive API publishes normal reasoning replies from Potbot's tree or
  fixed reasoning path, and direct reasoning-capable routes. A `potbot-coding`
  route is excluded. Each distinct invocation gets its own UUID. The selected
  provider credential is redacted from the returned text before export.
- A native checked result is published when first consumed successfully by the
  owner-checked controller reader; this does not claim new execution or native
  backend qualification. The job UUID deduplicates later reads in the tray.
  A first read of an existing native result can therefore appear in the history.
- No fixture gateway, prompts, provider private reasoning traces, credentials,
  task/workspace IDs, or operational events are published intentionally.

Results are limited to a 32 KiB UTF-8 prefix, explicitly marked if truncated.
Unknown usage is null, not a made-up count. Existing accounting and returned
responses are untouched. The bounded background queue is best effort, with no
historical replay or delivery guarantee. If the tray is not subscribed or the
queue is full, events may be lost without disrupting model work.

## Privacy

Pondles may contain confidential generated answer text, including user/project
data repeated by a model. Known credential redaction is not a guarantee that
all secrets are removed. The account-local SQLite archive persists in plaintext
under the private VibeFlow history root. No response text is put in OS popups.
Set `POTBOT_PONDLE_TEXT=0` for metadata-only monitoring, or
`POTBOT_VIBEFLOW=0` to suppress all Pondles while leaving the socket registered. Do not use default text
monitoring in a multi-tenant service. No model output is interpreted as an
instruction or executed by VibeFlow.
