"""Explicit operator provisioning of an exact signed native-owner runtime.

Never run this from a mutable/untrusted checkout as root. Read and verify the
signed image, exact separately tested recipe evidence and actual workspace
scope. The command is check-only unless --commit is supplied by the owner.
It cannot launch a browser or authorize any website.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import stat
import subprocess
import sys
from pathlib import Path
from uuid import UUID

from potbot.domain.errors import ScopeDeniedError
from potbot.tools.managed_native_owner_broker import managed_paths
from potbot.tools.native_owner_cgroup import _require_join_pin
from potbot.tools.native_owner_display import _require_xpra_pin
from potbot.tools.native_owner_factory import _protected_root
from potbot.tools.native_owner_runtime_plan import (
    require_native_owner_qualification,
    validate_native_owner_evidence,
)
from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime
from potbot.tools.temporary import allocate_private_posix_directory
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger

SIGNER = (
    "https://github.com/Synsphere/Potbot/.github/workflows/sandbox-system-image.yml@refs/heads/main"
)
ISSUER = "https://token.actions.githubusercontent.com"
IMAGE_REPO = "ghcr.io/synsphere/potbot-sandbox"
COSIGN_SHA = "d437b8f0d30f5dec169337607fcfa0238de1348503e175f1bb5b94330b1ee409"
SHA = re.compile("[a-f0-9]{64}")


def digest(path: Path) -> str:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or path.resolve(strict=True) != path
    ):
        raise ScopeDeniedError("Native image evidence lacks host custody")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def private_write(path: Path, data: bytes):
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600),
        "wb",
    ) as f:
        f.write(data)


def verify_stage(stage: Path, identity: dict, expected_image: str) -> tuple[Path, dict]:
    _protected_root(stage, private=True)
    rootfs = stage / "bundle/rootfs"
    _protected_root(rootfs, private=False)
    if (
        identity.get("manifest_sha256") != expected_image
        or identity.get("signer") != SIGNER
        or identity.get("oidc_issuer") != ISSUER
        or identity.get("cosign_sha256") != COSIGN_SHA
        or identity.get("all_current_oci_blobs_verified") is not True
    ):
        raise ScopeDeniedError("Native signed image identity differs")
    manifest_path = stage / "manifest.json"
    receipt_path = stage / "signature.json"
    cosign = stage / "cosign"
    if (
        digest(manifest_path) != expected_image
        or digest(receipt_path) != identity["signature_receipt_sha256"]
        or digest(cosign) != COSIGN_SHA
    ):
        raise ScopeDeniedError("Native signed image staging evidence differs")
    manifest = json.loads(manifest_path.read_bytes())
    receipt = json.loads(receipt_path.read_bytes())

    def signed_row(x):
        optional = x.get("optional", {})
        return (
            x["critical"]["image"]["docker-manifest-digest"] == "sha256:" + expected_image
            and x["critical"]["identity"]["docker-reference"] == IMAGE_REPO
            and optional.get("Subject") == SIGNER
            and optional.get("Issuer") == ISSUER
            and optional.get("githubWorkflowSha") == identity["source_commit"]
        )

    if not any(signed_row(x) for x in receipt):
        raise ScopeDeniedError("Native signed image receipt identity mismatch")
    # Independently verify the pinned release binary and exact digest against
    # the official workflow identity (normal cosign transparency verification).
    verified = subprocess.run(
        (
            str(cosign),
            "verify",
            "--certificate-identity",
            SIGNER,
            "--certificate-oidc-issuer",
            ISSUER,
            IMAGE_REPO + "@sha256:" + expected_image,
        ),
        check=True,
        capture_output=True,
        timeout=90,
        env={"PATH": "/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
    )
    if not any(signed_row(x) for x in json.loads(verified.stdout)):
        raise ScopeDeniedError("Native image signature verification differs")
    blobs = stage / "oci/blobs/sha256"
    _protected_root(blobs, private=False)
    descriptors = [manifest["config"], *manifest["layers"]]
    for item in descriptors:
        hexdigest = item["digest"].removeprefix("sha256:")
        if not SHA.fullmatch(hexdigest):
            raise ScopeDeniedError("Invalid native OCI blob identity")
        path = blobs / hexdigest
        if digest(path) != hexdigest or path.stat().st_size != item["size"]:
            raise ScopeDeniedError("Native OCI blob differs")
    # The verified staging used a media-type-normalized manifest with
    # identical config and layer bytes; reject descriptor drift.
    normalized = identity["normalized_manifest"].removeprefix("sha256:")
    if not SHA.fullmatch(normalized):
        raise ScopeDeniedError("Invalid normalized native manifest")
    normalized_path = blobs / normalized
    if digest(normalized_path) != normalized:
        raise ScopeDeniedError("Normalized manifest differs")
    normalized_doc = json.loads(normalized_path.read_bytes())
    if [
        (x["digest"], x["size"]) for x in [normalized_doc["config"], *normalized_doc["layers"]]
    ] != [(x["digest"], x["size"]) for x in descriptors]:
        raise ScopeDeniedError("Normalized OCI descriptors differ")
    packaged = identity["packaged_file_sha256"]
    required = {
        "native_owner_browser_worker.py",
        "potbot/domain/errors.py",
        "potbot/tools/connect_policy.py",
        "potbot/tools/native_owner_browser.py",
    }
    if set(packaged) != required:
        raise ScopeDeniedError("Incomplete native worker package identity")
    for name, expected in packaged.items():
        p = rootfs / "opt/potbot" / name
        if not p.is_relative_to(rootfs) or digest(p) != expected:
            raise ScopeDeniedError("Native rootfs worker differs")
    return rootfs, {
        "signature_verified": True,
        "oci_blobs_verified": len(descriptors) + 1,
        "signed_rootfs_root_owned": True,
        "worker_sha256": packaged["native_owner_browser_worker.py"],
        "source_commit": identity["source_commit"],
    }


def provision(
    workspace: UUID,
    principal: UUID,
    stage: Path,
    identity_path: Path,
    qualification_path: Path,
    expected_image: str,
    expected_qualification: str,
    *,
    commit: bool,
):
    if os.geteuid() != 0 or not sys.flags.isolated:
        raise ScopeDeniedError("Native provisioning requires isolated host root")
    for value in (expected_image, expected_qualification):
        if not SHA.fullmatch(value):
            raise ScopeDeniedError("Invalid exact image or qualification identity")
    if digest(qualification_path) != expected_qualification:
        raise ScopeDeniedError("Native fixture candidate digest differs")
    digest(identity_path)  # root custody, bounded below
    if identity_path.stat().st_size > 32768 or qualification_path.stat().st_size > 16384:
        raise ScopeDeniedError("Oversized native evidence")
    identity = json.loads(identity_path.read_bytes())
    raw = qualification_path.read_bytes()
    qualification = json.loads(raw)
    rootfs, receipt = verify_stage(stage, identity, expected_image)
    join, xpra = qualification["joinSha256"], qualification["xpraSha256"]
    validate_native_owner_evidence(
        raw,
        expected_sha256=expected_qualification,
        image_digest=expected_image,
        worker_sha256=receipt["worker_sha256"],
        join_sha256=join,
        xpra_sha256=xpra,
    )
    _require_join_pin(join)
    _require_xpra_pin(xpra)
    ident = pwd.getpwnam("synoperator")
    home = Path("/home") / ident.pw_name / ".local/share/potbot/core" / str(workspace) / "home"
    if home.resolve(strict=True) != home or not home.is_dir() or home.stat().st_uid != ident.pw_uid:
        raise ScopeDeniedError("Managed workspace home identity unavailable")
    policy, run_root, endpoint, key, cgroup = managed_paths(workspace)
    final = policy.parent
    root_parent = final.parent
    # No check-only operation writes a production policy or ledger.
    if commit:
        if final.exists() or final.is_symlink():
            raise ScopeDeniedError("Existing native host policy must be reconciled explicitly")
        for directory in (root_parent.parent, root_parent):
            if not directory.exists():
                directory.mkdir(mode=0o700)
            # /etc/potbot may be root-owned 0755; the dedicated native
            # policy subdirectory must be private. Never chmod the shared parent.
            _protected_root(directory, private=directory == root_parent)
        temp = allocate_private_posix_directory(root_parent, prefix=".staged-")
    else:
        temp = allocate_private_posix_directory(
            Path("/run"), prefix="potbot-native-provision-review-"
        )
    temp.chmod(0o700)
    moved = False
    try:
        evidence = temp / "qualification.json"
        private_write(evidence, raw)
        ledger_path = temp / "native-image-pin.sqlite"
        ledger = WorkspaceLeaseLedger(ledger_path, workspace_home=home)
        ledger.pin_image(
            workspace,
            digest=expected_image,
            image_ref=IMAGE_REPO + "@sha256:" + expected_image,
            build_commit=receipt["source_commit"],
            platform="linux/amd64",
            rootfs_path=rootfs,
            qualification_sha256=expected_qualification,
        )
        runtime = SharedWorkspaceRuntime(
            image_digest=expected_image,
            rootfs=rootfs,
            home=home,
            qualification_sha256=expected_qualification,
        )
        require_native_owner_qualification(
            ledger=ledger,
            runtime=runtime,
            workspace_id=workspace,
            qualification=evidence,
            qualification_sha256=expected_qualification,
            join_sha256=join,
            xpra_sha256=xpra,
        )
        config = {
            "workspaceId": str(workspace),
            "principalId": str(principal),
            "controllerUid": ident.pw_uid,
            "controllerGid": ident.pw_gid,
            "approvalKeyFile": str(key),
            "socket": str(endpoint),
            "ledger": str(final / "native-image-pin.sqlite"),
            "runtime": {
                "imageDigest": expected_image,
                "qualificationSha256": expected_qualification,
                "rootfs": str(rootfs),
                "home": str(home),
            },
            "displayRoot": str(run_root / "private" / "display"),
            "cgroupRoot": str(cgroup / "potbot-native-owner"),
            "qualification": str(final / "qualification.json"),
            "qualificationSha256": expected_qualification,
            "joinSha256": join,
            "xpraSha256": xpra,
        }
        private_write(
            temp / "host-policy.json", json.dumps(config, sort_keys=True).encode() + b"\n"
        )
        result = {
            **receipt,
            "workspace_id": str(workspace),
            "principal_id": str(principal),
            "qualification_sha256": expected_qualification,
            "recipe_sha256": qualification["recipeSha256"],
            "host_policy_committed": commit,
            "native_factory_qualification_valid": True,
            "browser_launches": 0,
            "website_authorizations": 0,
        }
        if commit:
            private_write(
                temp / "provisioning-receipt.json", json.dumps(result, indent=2).encode() + b"\n"
            )
            os.rename(temp, final)
            moved = True
        return result
    finally:
        if not moved:
            for name in (
                "qualification.json",
                "native-image-pin.sqlite",
                "native-image-pin.sqlite-wal",
                "native-image-pin.sqlite-shm",
                "host-policy.json",
                "provisioning-receipt.json",
            ):
                (temp / name).unlink(missing_ok=True)
            temp.rmdir()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace-id", type=UUID, required=True)
    p.add_argument("--principal-id", type=UUID, required=True)
    p.add_argument("--signed-stage", type=Path, required=True)
    p.add_argument("--identity", type=Path, required=True)
    p.add_argument("--qualification", type=Path, required=True)
    p.add_argument("--image-digest", required=True)
    p.add_argument("--qualification-sha256", required=True)
    p.add_argument("--commit", action="store_true")
    a = p.parse_args()
    try:
        result = provision(
            a.workspace_id,
            a.principal_id,
            a.signed_stage,
            a.identity,
            a.qualification,
            a.image_digest,
            a.qualification_sha256,
            commit=a.commit,
        )
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, ScopeDeniedError) as error:
        # Do not print registry credentials, signature contents or private key material.
        print("Native provisioning refused: " + type(error).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
