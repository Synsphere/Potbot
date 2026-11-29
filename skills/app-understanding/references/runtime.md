# Runtime composition and benchmarks

`potbot.tools.app_understanding` provides `WindowFrame`, `AppObserver` and
`AppInteractionWorkflow`. `potbot.tools.app_window_stream.WindowAnalysisStream`
provides continuous observation. Import this skill with Potbot's existing
portable-skill acquisition path; loading it does not activate a tool or add
an operator grant.

The operator supplies a capture callback returning encoded window pixels,
window-local logical viewport dimensions, a strictly increasing sequence and
monotonic timestamp. Supply semantic boxes in the same logical coordinates
when the app owner exposes them. On a cross-OS bridge use a documented common
clock or identify the ingestion clock; do not compare unrelated monotonic
origins. The shipped WSL benchmark labels its controller ingestion clock.

Wire the existing controlled-browser `sample`, `interactive` and input Cogs
through their admitted session and retained evidence owner. Native apps may
provide the same frame/input contract through their admitted Xpra owner;
this library does not create a universal native-app control channel.

```python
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
    receipt = workflow.perform(
        view,
        view.find("Save", role="button"),
        verify=lambda after: "saved successfully" in after.visible_text.casefold(),
    )
finally:
    observer.close()
```

Fresh semantic targets must retain name, role, enabled state and geometry.
For visual pointer targets the pixels must also remain identical. Semantic
input still passes the existing app owner's unique-role and actionability
checks. OCR errors, hidden controls, animation, layout variation and icons
can require a different observation; this is not general app comprehension.

The opt-in WSL harness starts an actual Xpra/Xorg dummy display and a
Bubblewrap-confined Chromium from a selected installed rootfs. It transfers
only selected public source and original fixture pages through stdin. It
does not enable Windows interop, mount host drives, change image activation,
install identities or alter router/network policy.

```powershell
python scripts/benchmark_app_understanding.py `
  --wsl-distro Potbot-SynOperator --rootfs /operator/selected/bundle/rootfs `
  --out /task/new-evidence --display :689
```

Run with a Python 3.13 environment containing the reviewed PixelCue live API,
Pillow and Tesseract on PATH. Retain the exact rootfs/source/runtime and result
records. Cases cover semantic buttons, input fields, icon accessibility,
OCR-only canvas, scaled pixels, menus, checkbox, ambiguity, disabled controls,
stale geometry and continuous live updates. Successful actions require changed
render evidence and an independent fixture state assertion. Rejection cases
must dispatch zero target actions. This is a real confined fixture, not an
installed production task, native Syn grant or universal application benchmark.

The live case retains a JPEG video stream and its ingestion clocks. PixelCue's
POSIX `python -m pixelcue.stream_harness --mjpeg-stdin --stream-id <owned-window>`
accepts such a producer directly. Use `--seconds`, `--frames` and `--fps` to
bound the run. Its decoded-frame Python API is also available on Windows.
