"""Exercise PixelCue-guided controls in real chrooted Chromium on a private Xpra display.

Supports a Linux owner or a named WSL distro without enabling Windows interop
or drive mounts. Only original fixtures and selected source files are transferred.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

CASES = (
    "button",
    "field",
    "icon",
    "canvas",
    "scaled",
    "menu",
    "checkbox",
    "duplicate",
    "disabled",
    "stale",
    "live",
    "native",
)


def transfer(distro: str | None) -> dict:
    from PIL import Image, ImageDraw, ImageFont

    paths = [
        "scripts/app_benchmark_bridge.py",
        "tests/fixtures/app-understanding/controls.html",
        "tests/fixtures/app-understanding/native_window.py",
        "src/potbot/__init__.py",
        "src/potbot/domain/errors.py",
        *[
            "src/potbot/tools/" + p + ".py"
            for p in (
                "xpra_browser_worker",
                "browser_https_routes",
                "xpra_browser_control",
                "xpra_seamless",
            )
        ],
    ]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in paths:
            bundle.writestr(path, (ROOT / path).read_bytes())
        for state, label in (("ready", "Ready"), ("saved", "Native action verified")):
            image = Image.new("RGB", (640, 360), "#f4f6fa")
            draw = ImageDraw.Draw(image)
            font = ImageFont.load_default(size=30)
            draw.text((40, 40), "Native app benchmark", fill="#17354b", font=font)
            draw.rectangle((180, 125, 460, 215), fill="#145c8c")
            draw.text((247, 152), "Activate", fill="white", font=font)
            draw.text((40, 280), label, fill="#17354b", font=font)
            converted = image.convert("RGBA")
            bundle.writestr("native-" + state + ".bgra", converted.tobytes("raw", "BGRA"))
            converted.close()
            image.close()
    receiver = """import hashlib,io,json,pathlib,sys,uuid,zipfile
raw=sys.stdin.buffer.read(8*1024*1024+1)
assert len(raw)<=8*1024*1024
root=pathlib.Path.home()/('potbot-app-benchmark-'+uuid.uuid4().hex[:12])
root.mkdir(mode=0o700)
with zipfile.ZipFile(io.BytesIO(raw)) as z:
 for f in z.infolist():
  p=pathlib.PurePosixPath(f.filename)
  assert not p.is_absolute() and '..' not in p.parts and not f.is_dir()
  target=root/p; target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(z.read(f))
home=root/'workspace'; home.mkdir(mode=0o700)
(home/'native_window.py').write_bytes((root/'tests/fixtures/app-understanding/native_window.py').read_bytes())
for n in ['ready','saved']: (home/('native-'+n+'.bgra')).write_bytes((root/('native-'+n+'.bgra')).read_bytes())
t=(root/'tests/fixtures/app-understanding/controls.html').read_text()
for n in ['button','field','icon','canvas','scaled','menu','checkbox','duplicate','disabled','stale','live']:
 (home/(n+'.html')).write_text(t.replace("new URLSearchParams(location.search).get('case')||'button'",repr(n)))
print(json.dumps({'root':str(root),'workspace':str(home),'transfer_sha256':hashlib.sha256(raw).hexdigest()}))
"""
    receiver_command = (
        ["wsl.exe", "-d", distro, "--", "python3", "-c", receiver]
        if distro
        else [sys.executable, "-c", receiver]
    )
    result = subprocess.run(
        receiver_command,
        input=archive.getvalue(),
        capture_output=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


class Bridge:
    def __init__(self, argv: list[str], log: Path):
        self.log = log.open("wb")
        self.process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log
        )
        self.lines: queue.Queue = queue.Queue(maxsize=2)
        self.lock = threading.Lock()

        def reader():
            for line in self.process.stdout:
                self.lines.put(line)
            self.lines.put(None)

        self.reader = threading.Thread(target=reader, name="app-benchmark-bridge", daemon=True)
        self.reader.start()
        try:
            self.ready = self._read(40)
        except BaseException:
            self.close()
            raise
        if self.ready.get("ready") is not True:
            self.close()
            raise RuntimeError("Xpra/chroot bridge failed readiness")

    def _read(self, timeout=25):
        line = self.lines.get(timeout=timeout)
        if line is None:
            raise RuntimeError("Benchmark bridge exited; inspect its retained log")
        if len(line) > 1_500_000:
            raise ValueError("Benchmark response exceeds bound")
        return json.loads(line)

    def call(self, command):
        with self.lock:
            self.process.stdin.write(json.dumps(command).encode() + b"\n")
            self.process.stdin.flush()
            result = self._read()
            if result.get("ok") is not True:
                raise RuntimeError("Admitted fixture command failed: " + str(result.get("error")))
            return result["result"]

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.write(b'{"op":"close"}\n')
                self.process.stdin.flush()
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=10)
        self.log.close()
        self.reader.join(timeout=1)


def oracle(bridge):
    document = bridge.call({"op": "cdp", "method": "DOM.getDocument", "params": {"depth": -1}})[
        "result"
    ]
    found = []

    def walk(node):
        attrs = node.get("attributes", [])
        fields = dict(zip(attrs[::2], attrs[1::2], strict=True))
        if fields.get("id") == "oracle-state":
            found.append(fields["data-result"])
        for child in node.get("children", []):
            walk(child)

    walk(document["root"])
    if len(found) != 1:
        raise AssertionError("Independent fixture state is missing or ambiguous")
    return found[0]


def main(argv=None):
    from PIL import Image

    from potbot.domain.errors import ScopeDeniedError, StateMismatchError
    from potbot.tools.app_understanding import AppInteractionWorkflow, AppObserver, WindowFrame

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wsl-distro")
    parser.add_argument("--rootfs", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--display", default=":688")
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    args = parser.parse_args(argv)
    if args.wsl_distro is None and os.name != "posix":
        parser.error("Select the admitted WSL distro on Windows")
    if args.out.exists():
        raise ValueError("Use a fresh evidence output directory")
    args.out.mkdir(parents=True)
    source = transfer(args.wsl_distro)
    (args.out / "transfer.json").write_text(json.dumps(source, indent=2))
    command = (["wsl.exe", "-d", args.wsl_distro, "--"] if args.wsl_distro else []) + [
        "env",
        "POTBOT_RUN_APP_BENCHMARK=1",
        "python3",
        source["root"] + "/scripts/app_benchmark_bridge.py",
        "--workspace",
        source["workspace"],
        "--rootfs",
        args.rootfs,
        "--display",
        args.display,
    ]
    bridge = Bridge(command, args.out / "bridge.log")
    records, session, sequence = [], uuid4().hex, 0
    try:
        for case in args.cases:
            started = time.monotonic()
            if case == "native":
                bridge.call({"op": "native.start"})
            else:
                bridge.call({"op": "navigate", "url": "file:///home/" + case + ".html"})
            time.sleep(0.15)
            window_id = "native-0" if case == "native" else "page-0"
            observer = AppObserver(session, window_id, max_seconds=180)

            def capture(case=case):
                nonlocal sequence
                elements = bridge.call({"op": "interactive"})["elements"]
                sample = bridge.call({"op": "sample", "image": True})
                image = base64.b64decode(sample["frame"]["base64"], validate=True)
                assert hashlib.sha256(image).hexdigest() == sample["frame"]["sha256"]
                if case == "live":
                    with (args.out / "live-window.mjpeg").open("ab") as movie:
                        movie.write(image)
                    with (args.out / "live-captures.jsonl").open("a") as clocks:
                        clocks.write(
                            json.dumps(
                                {
                                    "sequence": sequence + 1,
                                    "ingested_monotonic": time.monotonic(),
                                    "sha256": sample["frame"]["sha256"],
                                }
                            )
                            + "\n"
                        )
                if case == "scaled":
                    with Image.open(io.BytesIO(image)) as decoded:
                        resized = decoded.resize((640, 400))
                        output = io.BytesIO()
                        resized.save(output, format="PNG")
                        resized.close()
                        image = output.getvalue()
                sequence += 1
                return WindowFrame(
                    session,
                    "native-0" if case == "native" else "page-0",
                    sequence,
                    time.monotonic(),
                    image,
                    (640, 360) if case == "native" else (1280, 800),
                    tuple(elements) if case not in {"canvas", "scaled"} else (),
                )

            approved = []
            workflow = AppInteractionWorkflow(
                observer,
                capture=capture,
                act=bridge.call,
                approve=lambda c, approved=approved: approved.append(c),
                allow_visual_pointer=True,
            )
            record = {
                "case": case,
                "actions": [],
                "qualification": "real chrooted Xpra app fixture; not production native Syn acceptance",
            }
            try:
                frame = capture()
                suffix = ".png" if frame.image.startswith(b"\x89PNG") else ".jpg"
                (args.out / (case + "-before" + suffix)).write_bytes(frame.image)
                before = observer.observe(frame)
                (args.out / (case + "-analysis.json")).write_text(
                    json.dumps(before.analysis, indent=2)
                )
                if case in {"duplicate", "disabled"}:
                    try:
                        before.find("Save" if case == "duplicate" else "Delete")
                    except (ScopeDeniedError, StateMismatchError):
                        assert not approved and oracle(bridge) == "ready"
                        record.update(status="passed", outcome="rejected_without_action")
                    else:
                        raise AssertionError("Unsafe control was selected")
                elif case == "stale":
                    target = before.find("Target")
                    bridge.call({"op": "role.click", "role": "button", "name": "Move"})
                    try:
                        workflow.perform(before, target, verify=lambda _: False)
                    except StateMismatchError:
                        assert not approved and oracle(bridge) == "Moved"
                        record.update(status="passed", outcome="stale_target_rejected")
                    else:
                        raise AssertionError("Stale target reached input dispatch")
                elif case == "live":
                    from potbot.tools.app_window_stream import WindowAnalysisStream

                    updates = []
                    with WindowAnalysisStream(
                        observer, capture=capture, seconds=6, max_frames=8, fps=8
                    ) as stream:
                        for view in stream:
                            updates.append(
                                {
                                    "sequence": view.sequence,
                                    "sha256": view.pixels_sha256,
                                    "text": view.visible_text,
                                }
                            )
                    assert len(updates) >= 3 and len({u["sha256"] for u in updates}) >= 2
                    record.update(
                        status="passed",
                        outcome="live_changes_observed",
                        updates=updates,
                        dropped_frames=stream.dropped,
                    )
                else:
                    steps = {
                        "button": [("Save", "Saved successfully", None)],
                        "field": [
                            ("Message", "", "hello pixelcue"),
                            ("Submit", "Saved 14 characters", None),
                        ],
                        "icon": [("Show details", "Details visible", None)],
                        "canvas": [("Launch", "Launch complete", None)],
                        "scaled": [("Launch", "Launch complete", None)],
                        "menu": [("Options", "Menu open", None), ("Blue", "Blue selected", None)],
                        "checkbox": [("Subscribe", "Subscribed", None)],
                        "native": [("Activate", "Native action verified", None)],
                    }[case]
                    for label, expected, text in steps:
                        target = before.find(label)
                        phrase = "hello pixelcue" if text is not None else expected

                        def verification(after, phrase=phrase):
                            return phrase.casefold() in after.visible_text.casefold()

                        receipt = workflow.perform(before, target, text=text, verify=verification)
                        assert receipt["status"] == "verified", (
                            label,
                            receipt["after"].visible_text,
                        )
                        before = receipt.pop("after")
                        record["actions"].append(receipt)
                    actual_state = (
                        bridge.call({"op": "state"})["result"]
                        if case == "native"
                        else oracle(bridge)
                    )
                    assert actual_state == steps[-1][1]
                    record.update(status="passed", outcome="render_and_independent_state_verified")
                record["approved_actions"] = approved
                record["seconds"] = time.monotonic() - started
            except Exception as error:
                record.update(status="failed", error=type(error).__name__ + ": " + str(error))
            finally:
                try:
                    after_frame = capture()
                    suffix = ".png" if after_frame.image.startswith(b"\x89PNG") else ".jpg"
                    (args.out / (case + "-after" + suffix)).write_bytes(after_frame.image)
                except Exception as capture_error:
                    record["after_capture_error"] = (
                        type(capture_error).__name__ + ": " + str(capture_error)
                    )
                finally:
                    observer.close()
            records.append(record)
            (args.out / "results.json").write_text(
                json.dumps(
                    {"schema": "potbot.app-benchmark/1", "runtime": bridge.ready, "cases": records},
                    indent=2,
                    default=str,
                )
            )
            print(
                json.dumps(
                    {"case": case, "status": record["status"], "error": record.get("error")}
                ),
                flush=True,
            )
    finally:
        bridge.close()
        (args.out / "cleanup.json").write_text(
            json.dumps(
                {
                    "bridge_exit_code": bridge.process.returncode,
                    "reader_stopped": not bridge.reader.is_alive(),
                    "scope": "only this benchmark's Xpra/browser processes",
                }
            )
        )
    return 0 if all(r["status"] == "passed" for r in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())
