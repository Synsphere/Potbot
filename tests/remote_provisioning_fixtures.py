"""Public synthetic signed packages and receipts; never operator identities."""

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.remote_provisioning import SCHEMA, registration
from potbot.domain.serialization import canonical_json, content_hash
from tests.unit.test_remote_planning import planning_input


def context_for(value):
    return WorkspaceContext(
        UUID(value["node"]["workspace_id"]), UUID(value["node"]["owner_principal_id"])
    )


def inspect_review(context=None):
    value = planning_input(context)
    return {
        "requestId": str(uuid4()),
        "action": "inspect",
        "confirm": True,
        "input": {"node": value["node"], "project_root": value["project_root"]},
    }


def inspection_receipt(accepted, observation=None):
    node = registration(accepted["input"]["node"])
    now = datetime.now(UTC)
    return {
        "schema": "potbot.ssh-inspection/1",
        "registrationSha256": content_hash(node.to_dict()),
        "projectRoot": accepted["input"]["project_root"],
        "observation": observation or planning_input()["observation"],
        "nonce": "a" * 64,
        "observedAt": now.isoformat(),
        "expiresAt": (now + timedelta(minutes=5)).isoformat(),
        "sshFingerprint": node.ssh_fingerprint,
        "authenticatedSSH": True,
        "remoteRouteQualified": False,
    }


def progress(accepted, state="requested", receipt=None):
    return {
        "schema": SCHEMA,
        "workspaceId": accepted["input"]["node"]["workspace_id"],
        "principalId": accepted["input"]["node"]["owner_principal_id"],
        "requestId": accepted["requestId"],
        "review": accepted,
        "reviewSha256": content_hash(accepted),
        "state": state,
        "reason": "synthetic_fixture",
        "receipt": receipt,
        "receiptSha256": content_hash(receipt) if receipt else None,
        "recordedAt": datetime.now(UTC).isoformat(),
    }


def prepare_review(inspected, value=None):
    from potbot.tools.remote_planning import plan_from_value

    value = value or planning_input(context_for(inspected["review"]["input"]))
    value = {
        **value,
        "node": inspected["review"]["input"]["node"],
        "project_root": inspected["receipt"]["projectRoot"],
        "observation": inspected["receipt"]["observation"],
    }
    return {
        "requestId": str(uuid4()),
        "action": "prepare",
        "confirm": True,
        "input": value,
        "manifestSha256": plan_from_value(value)["manifest_sha256"],
        "inspectionRequestId": inspected["requestId"],
        "inspectionSha256": inspected["receiptSha256"],
    }


def prepared_receipt(accepted, *, attempt=None, phase="prepared"):
    return {
        "schema": "potbot.native-prepare-receipt/1",
        "attemptId": attempt or str(uuid4()),
        "manifestSha256": accepted["manifestSha256"],
        "checkpointSha256": "d" * 64,
        "phase": phase,
        "bootId": accepted["input"]["observation"]["boot_id"],
        "packages": [
            {**item, "installedTreeSha256": "e" * 64} for item in accepted["input"]["releases"]
        ]
        if phase == "prepared"
        else [],
        "runtimeQualified": False,
        "capabilityReadiness": {"tools": False, "models": False, "gui": False},
        "servicesActivated": False,
    }


def signed_bundle(directory: Path, component="syn", *, version="1.0.0", metadata_version=None):
    """Minimal real wheel for disposable pip acceptance, not a released Syn build."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    distribution = {"syn": "syn", "potbot-runner": "potbot"}[component]
    wheel_name = f"{distribution}-{version}-py3-none-any.whl"
    metadata = f"{distribution}-{version}.dist-info"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as wheel:
        wheel.writestr(
            f"{distribution}/__init__.py", "# Synthetic disposable acceptance package.\n"
        )
        wheel.writestr(
            metadata + "/WHEEL",
            "Wheel-Version: 1.0\nGenerator: potbot-test-fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        wheel.writestr(
            metadata + "/METADATA",
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {metadata_version or version}\n",
        )
        wheel.writestr(metadata + "/RECORD", "")
    wheel_bytes = buffer.getvalue()
    lock = (
        f"{distribution}=={version} \\\n"
        f"    --hash=sha256:{hashlib.sha256(wheel_bytes).hexdigest()}\n"
    ).encode()
    files = {wheel_name: wheel_bytes, "requirements.txt": lock}
    manifest = {
        "schema": "potbot.native-bootstrap-release/1",
        "component": component,
        "version": version,
        "distribution": distribution,
        "files": [
            {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in files.items()
        ],
    }
    raw = canonical_json(manifest).encode()
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    signature = {
        "schema": "potbot.native-bootstrap-signature/1",
        "publicKey": public.hex(),
        "signature": key.sign(b"potbot.native-bootstrap-release/1\0" + raw).hex(),
    }
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    pin = {
        "component": component,
        "version": version,
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "payload_sha256": hashlib.sha256(payload.getvalue()).hexdigest(),
        "signer_root_sha256": hashlib.sha256(public).hexdigest(),
    }
    selected = directory / component / pin["manifest_sha256"]
    selected.mkdir(parents=True)
    (selected / "manifest.json").write_bytes(raw)
    (selected / "signature.json").write_text(json.dumps(signature), encoding="utf-8")
    (selected / "payload.zip").write_bytes(payload.getvalue())
    return pin


class MemoryVault:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        self.values[service, username] = password

    def delete_password(self, service, username):
        self.values.pop((service, username), None)
