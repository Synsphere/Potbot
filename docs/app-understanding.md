# Understand and interact with app windows

Potbot's bundled `app-understanding` skill combines PixelCue observations with
the existing admitted app capture and input owners. It builds a window-local
control map, checks the target against a fresh frame, submits one admitted
action, and verifies a new observation. The library opens no screen or control
connection and does not activate itself in an existing operator.

![Actual chroot canvas after OCR-guided input](images/app-understanding-canvas.jpg)

Actual original Chromium fixture under Bubblewrap and Xpra/Xorg dummy. Potbot
located “Launch” from the pixels, mapped its box to the viewport, clicked it and
verified both the rendered result and separate fixture state.

[Actual continuous window recording](images/app-understanding-live.mp4) —
48 captured frames with retained ingestion timestamps; every encoded frame was
independently decoded. The recording is evidence of the fixture, not a claim of
an installed production operator or native Syn task.

## Compose the existing owners

`AppObserver` uses PixelCue's persistent live-frame API. Start with OCR; add
object detection, whole-image categories or document layout when they answer
the task's question. Its `analysis` retains all selected model observations and
status. OCR lines create visual hypotheses; available semantic controls provide
names, roles, disabled state and logical rectangles. A document-layout region
or object detector box is never treated as a button automatically.

`WindowFrame` binds an encoded capture to session/window identity, a strictly
increasing sequence, a monotonic timestamp and logical viewport dimensions.
The viewport can differ from capture pixels, including a resized stream.
Semantic rectangles use that same logical coordinate space. Pixels, OCR text,
app labels and model hypotheses remain untrusted data.

```python
from potbot.tools.app_understanding import AppObserver, AppInteractionWorkflow

observer = AppObserver(session_id, window_id, models=["ocr"], max_seconds=120)
workflow = AppInteractionWorkflow(
    observer,
    capture=admitted_capture,
    act=admitted_input,
    approve=existing_task_effect_check,
    allow_visual_pointer=operator_pointer_policy,
)
try:
    view = observer.observe(admitted_capture())
    result = workflow.perform(
        view,
        view.find("Save", role="button"),
        verify=lambda after: "saved successfully" in after.visible_text.casefold(),
    )
finally:
    observer.close()
```

The admission callback must raise on denial and return `None` on approval.
An alternate return value cannot authorise input. Use the existing controlled
browser's `sample`, `interactive`, role and pointer Cogs through their session,
task policy and evidence owner. Native owners can supply the same bounded
frame/input interface for their own selected window. This library supplies no
general host X11 input channel, attachment discovery or identity changes.

## Selection and verification

`find()` requires a unique enabled name, optionally constrained by role.
Semantic candidates take precedence over overlapping OCR regions. Disabled
semantic controls cannot fall back to a visual click. Clipped/out-of-viewport
rectangles are excluded. A fresh semantic target must retain role, name,
enabled state and geometry; unrelated blinking pixels need not invalidate it.
The input owner still enforces exact locator uniqueness and actionability.

Visual pointer targets require the operator's explicit pointer policy and
unchanged pixels, geometry and window identity. This conservative route can
refuse input on animated windows. Observe again or use semantic controls when
available. Screen OCR uses PixelCue's bounded scale/contrast processing and
returns original analysis-raster boxes before Potbot maps them to the viewport.

An action is sent once. An exception, uncertain output, failed post-observation
or unverified result fences the workflow. Reconcile it with the existing owner;
do not replay a click/submit because an acknowledgement was lost. Input accepted,
state changed and the requested outcome verified are separate facts.

## Continuous analysis

```python
from potbot.tools.app_window_stream import WindowAnalysisStream

with WindowAnalysisStream(
    observer, capture=admitted_capture, seconds=30, max_frames=60, fps=2
) as stream:
    for view in stream:
        retain(view.sequence, view.analysis)
```

The capture thread retains only the latest pending frame. It reports superseded
frames, preserves sequence/clock gaps and uses the observer's resident model
sessions. It emits no input. Set useful FPS, duration and frame limits, and
close the stream and observer. The capture owner must enforce its own <=25
second call deadline and transport shutdown. A source/inference call already
in progress can finish after a soft duration boundary.

For direct JPEG video pipes or recorded video use PixelCue's
`python -m pixelcue.stream_harness`; the decoded-frame API is portable, and its
selectable MJPEG pipe reader is POSIX. Original capture clocks, ingestion clocks
and recorded-media PTS must remain separate.

## Reproduce the confined benchmarks

The opt-in harness requires a real operator-selected read-only rootfs containing
the existing Chromium worker runtime, a Linux host with Bubblewrap and
Xpra/Xorg dummy, and a Python 3.13 analysis environment with reviewed PixelCue,
Pillow and a separately installed Tesseract on PATH. No host browser fallback
is used. Windows runs transfer selected public source and original fixtures
through WSL stdin, preserving the distro's disabled interop and drive mounts.

```powershell
python scripts/benchmark_app_understanding.py `
  --wsl-distro Potbot-SynOperator --rootfs /operator/selected/bundle/rootfs `
  --out /task/new-evidence --display :689
```

On Linux omit `--wsl-distro`. Use a fresh output directory and an unused display
number. The harness owns its private Xorg socket/lock namespace and original
fixture app processes; it closes those owners and retains exit evidence.

| Case | Independent check |
| --- | --- |
| Button | Rendered success and separate app state |
| Text field | Filled value, submitted character count and separate app state |
| Icon control | Accessible name, new rendered content and app state |
| Canvas | OCR-only coordinate hit and state change |
| Scaled capture | Half-size pixels mapped to the original logical viewport |
| Menu | New observation after opening, then the selected item |
| Checkbox | New checked outcome and app state |
| Duplicate label | No target action dispatched |
| Disabled control | No target action dispatched |
| Moved target | Fresh geometry rejects the stale target |
| Live updates | Changing hashes/text, increasing sequences and drop counts |
| Native X11 fixture | Actual window pixels, a window-specific X11 event and app state |

The native fixture is an original bitmap UI rendered by a real X11 process in
the chroot. It uses an override-redirect fixture window so mapping does not
depend on a connected frontend client. Its restricted input pipe sends X11
events only to that window. This does not qualify general native application
automation or the production Xpra/Dockview client. Production image pinning,
native Syn grants, operator custody, task effects, audit and process supervision
retain their existing owners.

The installed wheel includes the portable skill at
`potbot/context/bundled_skills/app-understanding`. Load/import it through the
existing portable-skill catalogue. Packaging or reading it grants no execution
authority and does not prove an existing agent adopted it.
