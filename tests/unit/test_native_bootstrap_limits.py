"""Real locked material sizing and signed-cache limits, without package execution."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import runpy
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.serialization import canonical_json
from potbot.syn_release import contracts
from potbot.tools import remote_ssh
from potbot.tools.remote_preflight import ReleasePin
from potbot.tools.remote_release_material import (
    MAX_EXPANDED_WHEEL,
    MAX_PAYLOAD,
    NativeReleaseCache,
    release_records,
)


def reference():
    path = Path(__file__).parents[1] / "fixtures/native-bootstrap-syn-0.11.4-linux312.json"
    return json.loads(path.read_bytes())


def test_locked_production_metadata_fits_before_payload_io():
    selected = reference()
    rows = selected["files"] + [
        {"name": name, "sha256": "ab" * 32, "bytes": 1}
        for name in (
            "requirements.txt",
            "syn-0.11.4-py3-none-any.whl",
            "syn_client-0.11.4-py3-none-any.whl",
        )
    ]
    records = release_records(rows)
    assert len(records) == 130
    assert selected["wheel_bytes"] == 156493722 > 64 * 1024**2
    assert selected["wheel_bytes"] < MAX_PAYLOAD
    assert len(selected["source_only_dependencies"]) == 3


@pytest.mark.parametrize(
    "fault", ["oversize", "duplicate", "unknown", "bool-size", "path", "missing-lock", "too-many"]
)
def test_complete_record_limits_fail_before_archive_read(fault):
    rows = [
        {"name": "requirements.txt", "sha256": "ab" * 32, "bytes": 1},
        {"name": "syn-0.11.4-py3-none-any.whl", "sha256": "cd" * 32, "bytes": 1},
    ]
    if fault == "oversize":
        rows[1]["bytes"] = MAX_PAYLOAD
    elif fault == "duplicate":
        rows.append(dict(rows[0]))
    elif fault == "unknown":
        rows[0]["url"] = "https://example.invalid/unreviewed"
    elif fault == "bool-size":
        rows[0]["bytes"] = True
    elif fault == "path":
        rows[1]["name"] = "../foreign.whl"
    elif fault == "missing-lock":
        rows[0]["name"] = "other.whl"
    else:
        rows += [
            {"name": f"fixture{index}.whl", "sha256": "ab" * 32, "bytes": 1} for index in range(255)
        ]
    with pytest.raises(ValueError):
        release_records(rows)


def test_standalone_root_and_ssh_bounds_cover_the_same_complete_packet(monkeypatch):
    with monkeypatch.context() as context:
        context.setattr("sys.platform", "linux")
        native = runpy.run_path(
            str(Path(remote_ssh.__file__).with_name("remote_prepare_program.py"))
        )
    maximum_encoded = ((native["MAX_RELEASE_BYTES"] + 2) // 3) * 4 + 1024**2
    assert native["MAX_RELEASE_BYTES"] == MAX_PAYLOAD
    assert maximum_encoded < native["MAX_PACKET"] == remote_ssh.MAX_PACKET


@pytest.mark.parametrize("expanded", [187185493, MAX_EXPANDED_WHEEL + 1])
def test_large_locked_data_wheel_has_a_separate_bounded_bootstrap_allowance(
    monkeypatch, tmp_path, expanded
):
    class Archive:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def infolist(self):
            return [
                SimpleNamespace(
                    orig_filename="geonamescache/data/cities.json",
                    filename="geonamescache/data/cities.json",
                    file_size=expanded,
                    flag_bits=0,
                    external_attr=0,
                )
            ]

    monkeypatch.setattr(contracts.zipfile, "ZipFile", lambda _path: Archive())
    with pytest.raises(ScopeDeniedError):
        contracts.inspect_wheel(tmp_path / "fixture.whl")
    if expanded <= MAX_EXPANDED_WHEEL:
        contracts.inspect_wheel(tmp_path / "fixture.whl", maximum_expanded_bytes=MAX_EXPANDED_WHEEL)
    else:
        with pytest.raises(ScopeDeniedError):
            contracts.inspect_wheel(
                tmp_path / "fixture.whl", maximum_expanded_bytes=MAX_EXPANDED_WHEEL
            )
    with pytest.raises(InvalidInputError):
        contracts.inspect_wheel(tmp_path / "fixture.whl", maximum_expanded_bytes=True)


def test_many_wheels_still_require_actual_complete_signature_and_payload(tmp_path):
    files = {}
    for name, version in [
        ("syn", "1.2.3"),
        *[(f"fixturedep{index}", "1.0") for index in range(131)],
    ]:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as wheel:
            wheel.writestr(
                f"{name}-{version}.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
            )
        files[f"{name}-{version}-py3-none-any.whl"] = output.getvalue()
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
    seed = Ed25519PrivateKey.generate()
    public = seed.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    signature = canonical_json(
        {
            "schema": "potbot.native-bootstrap-signature/1",
            "publicKey": public.hex(),
            "signature": seed.sign(b"potbot.native-bootstrap-release/1\0" + raw).hex(),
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
    selected = tmp_path / "syn" / pin.manifest_sha256
    selected.mkdir(parents=True)
    for name, data in [
        ("manifest.json", raw),
        ("signature.json", signature),
        ("payload.zip", payload),
    ]:
        (selected / name).write_bytes(data)
    accepted = NativeReleaseCache(tmp_path).verified(pin)
    assert len(accepted["files"]) == 133
    assert (
        base64.b64decode(
            next(row["data"] for row in accepted["files"] if row["name"] == "requirements.txt")
        )
        == files["requirements.txt"]
    )
    (selected / "payload.zip").write_bytes(payload + b"changed")
    with pytest.raises(remote_ssh.RemoteFailure):
        NativeReleaseCache(tmp_path).verified(pin)
