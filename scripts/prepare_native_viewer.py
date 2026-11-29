"""Build/check an offline native viewer from the existing pinned Xpra adapter.

No model/runtime download occurs here. Building requires the separately obtained
exact upstream checkout and the locked frontend TypeScript compiler. The ZIP is
public client code/assets only; source pins and the upstream licence travel with it.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
REVISION = "ac907bc82f439080fa136c2acb05faf303f7b2af"
SOURCES = (
    "scripts/prepare_native_viewer.py",
    "scripts/compile_native_viewer.mjs",
    "frontend/scripts/prepare-xpra-html5.py",
    "frontend/vendor/xpra-html5/potbot-window-bridge.js",
    "frontend/src/lib/xpra-contract.ts",
    "frontend/src/lib/xpra-frames.ts",
    *(
        "src/potbot/desktop_assets/" + name
        for name in ("hub.html", "hub.js", "window.html", "window.js")
    ),
)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def check(selected):
    raw = selected.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        metadata = json.loads(archive.read("manifest.json"))
        assert (
            metadata["profile"] == "potbot.native-viewer-assets/1"
            and metadata["upstream_revision"] == REVISION
        )
        assert metadata["sources"] == {name: digest((ROOT / name).read_bytes()) for name in SOURCES}
        assert set(archive.namelist()) == set(metadata["files"]) | {"manifest.json"}
        assert all(
            digest(archive.read(name)) == expected for name, expected in metadata["files"].items()
        )
    return {
        "profile": "potbot.native-viewer-bundle/1",
        "sha256": digest(raw),
        "upstreamRevision": REVISION,
        "files": len(metadata["files"]),
        "bytes": len(raw),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "src/potbot/desktop_assets/xpra-html5.zip"
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        print(json.dumps(check(args.output), sort_keys=True))
        return
    if args.upstream is None or args.output.exists():
        parser.error("Building needs --upstream and a new explicit output path")
    build = ROOT / ".potbot/native-viewer-build" / uuid4().hex
    build.mkdir(parents=True)
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "frontend/scripts/prepare-xpra-html5.py"),
            "--upstream",
            str(args.upstream.resolve(strict=True)),
            "--output",
            str(build / "xpra-html5"),
        ],
        check=True,
    )
    compiled = build / "native"
    compiler = json.loads(
        subprocess.check_output(
            ["node", str(ROOT / "scripts/compile_native_viewer.mjs"), str(compiled)]
        )
    )
    for name in ("hub.html", "hub.js", "window.html", "window.js"):
        (compiled / name).write_bytes((ROOT / "src/potbot/desktop_assets" / name).read_bytes())
    files = {
        p.relative_to(build).as_posix(): p.read_bytes()
        for p in sorted(build.rglob("*"))
        if p.is_file()
    }
    if len(files) > 200 or sum(map(len, files.values())) > 16 * 1024**2:
        parser.error("The native client exceeds its bounded public asset allowance")
    files["manifest.json"] = canonical(
        {
            "profile": "potbot.native-viewer-assets/1",
            "upstream_revision": REVISION,
            "compiler": compiler,
            "sources": {name: digest((ROOT / name).read_bytes()) for name in SOURCES},
            "files": {name: digest(raw) for name, raw in files.items()},
        }
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, raw in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(2026, 11, 29, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, raw)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("xb") as stream:
        stream.write(output.getvalue())
    print(json.dumps(check(args.output), sort_keys=True))


if __name__ == "__main__":
    main()
