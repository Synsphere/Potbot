# Native owner Xpra fixture attempts on 27 December 2026

All five attempts used the older signed rootfs
`f0348c40030bfb0d8f97d349b5bd3ee1ded0810f05cd615851bc5c8d63814b08`
with staged, hash-checked synthetic diagnostic code, a disposable private Xpra
display, a fresh tmpfs profile, and a deny-all fixture gateway. No external
requests or user account material were involved. These are not signed-image
acceptance or OAuth evidence.

| UTC fixture | Observed |
| --- | --- |
| 01:05 | Browser process and window; no renderer, zygote or GPU process observed despite longer wait. |
| 01:09 | Sanitized D-Bus connection error; native process and window; no renderer. |
| 01:10 | Direct fixture-only GDK X11 window capture succeeded, but the pixels were black; no renderer. |
| 01:12 | Private `dbus-run-session` comparison exited before startup/window. |
| 01:13 | Repeated only with expanded fixed error classification: private session-bus startup error, still no process/window. |

No browser sandbox-disable flags were seen. Native sandbox and OAuth
qualification remain false. The D-Bus error is a diagnostic observation, not
proof of the renderer failure's root cause. The private bus experiment did not
resolve it; the production browser command, transport, sandbox and permissions
are unchanged. Raw Chromium diagnostic text was never exported.

The captured PNG was uniformly black; a PNG file or an X11 window title is
not evidence of successful rendering. It is retained outside the repository
as diagnostic evidence only. The JSON files here are the exact fixed-field
receipts from the disposable experiments. The fixture now checks every
observed renderer against one unambiguous browser baseline and rejects
incomplete kernel metadata. It has tests for unsafe sibling renderers.

Capture: 4,081 × 4,076 RGB pixels, all channel extrema (0, 0);
48,651 bytes, SHA-256
`532d1b660000a5a44c1337e4f6123c8ed98462e0f21642a7d72f67aa8df3ab16`.
