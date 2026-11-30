"""Verify operator-selected offline native bootstrap bundles before SSH apply.

This release envelope stages independently pinned software. It does not qualify
Syn custody, remote transport, a model, or an application runtime.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import stat
import zipfile
from dataclasses import asdict
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from potbot.domain.remote_provisioning import document
from potbot.syn_release.contracts import inspect_requirements, inspect_wheel
from potbot.tools.remote_preflight import ReleasePin
from potbot.tools.remote_ssh import RemoteFailure
from potbot.tools.temporary import TemporaryDirectory

MAX_PAYLOAD = 256 * 1024 * 1024
MAX_FILES = 256
MAX_EXPANDED_WHEEL = 256 * 1024 * 1024
MAX_WHEEL_METADATA = 256 * 1024


def wheel_identity(path: Path) -> tuple[str, str]:
    """Read the wheel's own bounded identity, preserving nested vendor records."""
    with zipfile.ZipFile(path) as wheel:
        metadata = [
            entry
            for entry in wheel.infolist()
            if entry.filename.endswith(".dist-info/METADATA")
            and len(entry.filename.split("/")) == 2
        ]
        if len(metadata) != 1 or not 0 < metadata[0].file_size <= MAX_WHEEL_METADATA:
            raise ValueError("Missing, ambiguous or oversized wheel identity")
        details = BytesParser().parsebytes(wheel.read(metadata[0]))
    names, versions = details.get_all("Name", []), details.get_all("Version", [])
    if len(names) != 1 or len(versions) != 1 or not names[0] or not versions[0]:
        raise ValueError("Missing or ambiguous wheel identity headers")
    return str(names[0]), str(versions[0])


def read_regular(path: Path, maximum: int) -> bytes:
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISREG(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & 0x400
        or not 0 < info.st_size <= maximum
    ):
        raise ValueError
    descriptor = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    )
    with os.fdopen(descriptor, "rb") as source:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError
        value = source.read(maximum + 1)
    if (
        len(value) != info.st_size
        or len(value) > maximum
        or path.stat().st_mtime_ns != info.st_mtime_ns
    ):
        raise ValueError
    return value


def release_records(rows: Any) -> dict[str, dict[str, Any]]:
    """Validate the complete signed flat wheel set before reading its archive."""
    if type(rows) is not list or not 2 <= len(rows) <= MAX_FILES:
        raise ValueError("Invalid native release file count")
    records: dict[str, dict[str, Any]] = {}
    for row in rows:
        if (
            type(row) is not dict
            or set(row) != {"name", "sha256", "bytes"}
            or not isinstance(row["name"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+\-]{0,180}", row["name"])
            or row["name"] in records
            or not (row["name"].endswith(".whl") or row["name"] == "requirements.txt")
            or not isinstance(row["sha256"], str)
            or not re.fullmatch("[0-9a-f]{64}", row["sha256"])
            or type(row["bytes"]) is not int
            or not 0 < row["bytes"] <= MAX_PAYLOAD
        ):
            raise ValueError("Invalid native release file record")
        records[row["name"]] = row
    if (
        "requirements.txt" not in records
        or sum(row["bytes"] for row in records.values()) > MAX_PAYLOAD
    ):
        raise ValueError("Native release exceeds its complete file bound")
    return records


class NativeReleaseCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory.absolute()

    def verified(self, pin: ReleasePin) -> dict[str, Any]:
        try:
            folder = self.directory / pin.component / pin.manifest_sha256
            if folder.resolve(strict=True) != folder:
                raise ValueError
            raw = read_regular(folder / "manifest.json", 65_536)
            if hashlib.sha256(raw).hexdigest() != pin.manifest_sha256:
                raise ValueError
            manifest = document(raw, 65_536)
            signature = document(read_regular(folder / "signature.json", 4096), 4096)
            if (
                set(signature) != {"schema", "publicKey", "signature"}
                or signature["schema"] != "potbot.native-bootstrap-signature/1"
            ):
                raise ValueError
            public = bytes.fromhex(signature["publicKey"])
            if len(public) != 32 or hashlib.sha256(public).hexdigest() != pin.signer_root_sha256:
                raise ValueError
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

            Ed25519PublicKey.from_public_bytes(public).verify(
                bytes.fromhex(signature["signature"]), b"potbot.native-bootstrap-release/1\0" + raw
            )
            if (
                set(manifest) != {"schema", "component", "version", "distribution", "files"}
                or manifest["schema"] != "potbot.native-bootstrap-release/1"
                or manifest["component"] != pin.component
                or manifest["version"] != pin.version
                or manifest["distribution"]
                != {"syn": "syn", "potbot-runner": "potbot"}[pin.component]
            ):
                raise ValueError
            records = release_records(manifest["files"])
            payload = read_regular(folder / "payload.zip", MAX_PAYLOAD)
            if hashlib.sha256(payload).hexdigest() != pin.payload_sha256:
                raise ValueError
            files = []
            primary = 0
            with (
                zipfile.ZipFile(io.BytesIO(payload)) as archive,
                TemporaryDirectory(prefix="verified-", dir=self.directory) as temporary,
            ):
                entries = archive.infolist()
                if len(entries) != len(records) or {
                    entry.orig_filename for entry in entries
                } != set(records):
                    raise ValueError
                for entry in entries:
                    record = records[entry.orig_filename]
                    if (
                        entry.file_size != record["bytes"]
                        or entry.flag_bits & 1
                        or stat.S_ISLNK(entry.external_attr >> 16)
                    ):
                        raise ValueError
                    content = archive.read(entry)
                    if (
                        len(content) != record["bytes"]
                        or hashlib.sha256(content).hexdigest() != record["sha256"]
                    ):
                        raise ValueError
                    target = Path(temporary) / entry.orig_filename
                    target.write_bytes(content)
                    if target.suffix == ".whl":
                        inspect_wheel(target, maximum_expanded_bytes=MAX_EXPANDED_WHEEL)
                        name, version = wheel_identity(target)
                        if re.sub(r"[-_.]+", "-", name).lower() == manifest["distribution"]:
                            if version != pin.version:
                                raise ValueError
                            primary += 1
                    else:
                        inspect_requirements(target)
                    files.append({**record, "data": base64.b64encode(content).decode("ascii")})
            if primary != 1:
                raise ValueError
            return {"pin": asdict(pin), "distribution": manifest["distribution"], "files": files}
        except FileNotFoundError:
            raise RemoteFailure("pinned_release_bundle_unavailable") from None
        except ImportError:
            raise RemoteFailure("release_signature_verifier_unavailable") from None
        except Exception:
            raise RemoteFailure("pinned_release_bundle_invalid") from None
