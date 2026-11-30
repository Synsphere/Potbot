"""Genuine-size metadata and vendor layouts through the authenticated cache."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from potbot.domain.serialization import canonical_json
from potbot.tools.remote_preflight import ReleasePin
from potbot.tools.remote_release_material import MAX_WHEEL_METADATA, NativeReleaseCache
from potbot.tools.remote_ssh import RemoteFailure


def reference():
    return json.loads(
        (Path(__file__).parents[1] / "fixtures/native-bootstrap-wheel-metadata.json").read_bytes()
    )


def wheel(
    name: str,
    version: str,
    *,
    size: int = 0,
    vendors: int = 0,
    root: bool = True,
    second_root: bool = False,
    duplicate_header: bool = False,
) -> bytes:
    metadata = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        + ("Name: foreign\n" if duplicate_header else "")
        + "\n"
    ).encode()
    if size:
        assert size >= len(metadata)
        metadata += b"x" * (size - len(metadata))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if root:
            archive.writestr(f"{name}-{version}.dist-info/METADATA", metadata)
        if second_root:
            archive.writestr("foreign-1.0.dist-info/METADATA", b"Name: foreign\nVersion: 1.0\n")
        for index in range(vendors):
            archive.writestr(
                f"{name}/_vendor/library{index}-1.0.dist-info/METADATA",
                b"Name: syn\nVersion: 1.2.3\n",
            )
    return output.getvalue()


def cache(tmp_path: Path, selected: dict[str, bytes]) -> tuple[NativeReleaseCache, ReleasePin]:
    files = dict(selected)
    files["requirements.txt"] = (
        "syn==1.2.3 \\\n    --hash=sha256:"
        + hashlib.sha256(files["syn-1.2.3-py3-none-any.whl"]).hexdigest()
        + "\n"
    ).encode()
    raw = canonical_json(
        {
            "schema": "potbot.native-bootstrap-release/1",
            "component": "syn",
            "version": "1.2.3",
            "distribution": "syn",
            "files": [
                {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
                for name, data in sorted(files.items())
            ],
        }
    ).encode()
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))  # Public fixture only.
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    signature = canonical_json(
        {
            "schema": "potbot.native-bootstrap-signature/1",
            "publicKey": public.hex(),
            "signature": key.sign(b"potbot.native-bootstrap-release/1\0" + raw).hex(),
        }
    ).encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            archive.writestr(name, data)
    payload = output.getvalue()
    pin = ReleasePin(
        component="syn",
        version="1.2.3",
        payload_sha256=hashlib.sha256(payload).hexdigest(),
        manifest_sha256=hashlib.sha256(raw).hexdigest(),
        signer_root_sha256=hashlib.sha256(public).hexdigest(),
    )
    directory = tmp_path / "syn" / pin.manifest_sha256
    directory.mkdir(parents=True)
    for leaf, data in [
        ("manifest.json", raw),
        ("signature.json", signature),
        ("payload.zip", payload),
    ]:
        (directory / leaf).write_bytes(data)
    return NativeReleaseCache(tmp_path), pin


@pytest.mark.parametrize("shape", ["pydantic", "setuptools"])
def test_locked_dependency_metadata_is_accepted_without_rewriting_wheels(tmp_path, shape):
    selected = reference()["dependencies"][shape]
    dependency = wheel(
        selected["distribution"],
        selected["version"],
        size=selected["top_level_metadata_bytes"],
        vendors=selected["nested_records"],
    )
    name = selected["filename"]
    store, pin = cache(
        tmp_path, {"syn-1.2.3-py3-none-any.whl": wheel("syn", "1.2.3"), name: dependency}
    )
    accepted = store.verified(pin)
    assert len(accepted["files"]) == 3
    assert (
        base64.b64decode(next(row["data"] for row in accepted["files"] if row["name"] == name))
        == dependency
    )


@pytest.mark.parametrize(
    "fault", ["nested-only", "multiple-roots", "duplicate-header", "oversized"]
)
def test_signed_material_cannot_supply_an_ambiguous_or_unbounded_identity(tmp_path, fault):
    arguments = (
        {"root": False, "vendors": 1}
        if fault == "nested-only"
        else {"second_root": True}
        if fault == "multiple-roots"
        else {"duplicate_header": True}
        if fault == "duplicate-header"
        else {"size": MAX_WHEEL_METADATA + 1}
    )
    store, pin = cache(tmp_path, {"syn-1.2.3-py3-none-any.whl": wheel("syn", "1.2.3", **arguments)})
    with pytest.raises(RemoteFailure, match="pinned_release_bundle_invalid"):
        store.verified(pin)


def test_excess_metadata_is_rejected_before_member_read(tmp_path, monkeypatch):
    store, pin = cache(
        tmp_path, {"syn-1.2.3-py3-none-any.whl": wheel("syn", "1.2.3", size=MAX_WHEEL_METADATA + 1)}
    )
    original = zipfile.ZipFile.read
    oversized_read = []

    def read(archive, name, *args, **kwargs):
        entry = archive.getinfo(name) if isinstance(name, str) else name
        if entry.filename.endswith(".dist-info/METADATA") and entry.file_size > MAX_WHEEL_METADATA:
            oversized_read.append(entry.filename)
        return original(archive, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "read", read)
    with pytest.raises(RemoteFailure):
        store.verified(pin)
    assert not oversized_read
