#!/usr/bin/env python3
"""Assemble an independently reviewed fixture evidence candidate, never an operator pin."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from potbot.tools.native_owner_runtime_plan import recipe_sha256, validate_native_owner_evidence

ROOT = Path(__file__).resolve().parents[1]
E = ROOT / "benchmarks/evidence"
CURRENT = E / "2026-12-27-native-owner-signed-qt"


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def require_true(row, names):
    if any(row.get(n) is not True for n in names):
        raise ValueError("Incomplete component evidence")


def assemble():
    signed = E / "2026-12-27-signed-native-owner-worker"
    identity = load(signed / "verified-image-identity.json")
    assert (
        hashlib.sha256((signed / "manifest.json").read_bytes()).hexdigest()
        == identity["manifest_sha256"]
    )
    assert (
        hashlib.sha256((signed / "signature.json").read_bytes()).hexdigest()
        == identity["signature_receipt_sha256"]
    )
    require_true(identity, ("all_current_oci_blobs_verified",))
    backend = load(CURRENT / "signed-qt-backend-pass.json")
    client = load(CURRENT / "signed-qt-client-pass.json")
    tls = load(CURRENT / "independent-private-proxy-tls-pass.json")
    require_true(
        backend,
        (
            "gateway_closed",
            "fixture_display_retired",
            "fixture_cgroup_root_removed",
            "app_retired",
            "signed_worker_verified",
            "separate_display_browser_groups",
            "browser_cgroup_retired",
        ),
    )
    require_true(
        backend["renderer_evidence"],
        (
            "fixture_cgroup_accounting",
            "native_browser_sandbox_verified",
            "renderer_nested_user_pid_net",
            "renderer_additional_seccomp_filter",
            "renderer_zero_effective_caps",
            "no_browser_sandbox_disable_flags",
        ),
    )
    require_true(
        client,
        (
            "native_renderer_sandbox_verified",
            "qt_decoder",
            "remote_origin_rejected",
            "one_use_ticket",
            "rendered_pixels",
            "revoke_verified",
            "signed_browser",
            "synthetic_tls_client_hello_verified",
        ),
    )
    require_true(
        tls,
        (
            "loopback_only",
            "normal_tls_hostname_verification",
            "opaque_tls_response_verified",
            "private_network_namespace",
            "unapproved_host_blocked_before_gateway",
        ),
    )
    assert (
        tls["external_requests"] == backend["external_requests"] == 0
        and backend["synthetic_tls_client_hellos"] > 0
    )
    # Keyboard/pointer verified independently on the same actual Qt/Xpra relay with synthetic GTK only.
    gtk = E / "2026-12-27-native-owner-qt-relay"
    require_true(
        load(gtk / "qt-client-pass.json"),
        ("key_verified", "button_verified", "revoke_verified", "qt_decoder"),
    )
    assert load(gtk / "linux-backend-pass.json")["events"] == ["key:97", "button:1"]
    assert backend["exact_recipe_sha256"] == recipe_sha256()
    row = {
        "schema": "potbot.native-owner-runtime-qualification/v3",
        "imageDigest": identity["manifest_sha256"],
        "workerSha256": identity["packaged_file_sha256"]["native_owner_browser_worker.py"],
        "joinSha256": "3474b6812a9db4b76fcf70c02d822f2b98e792fe66defecab5ed8c2ad7e8fb19",
        "xpraSha256": "9ad9efcd5d4ea37d4a9282d2677eb6221e95ec34c87f455acdd5e3769cdbe89b",
        "recipeSha256": backend["exact_recipe_sha256"],
        "signedImageVerified": True,
        "unmodifiedRootfs": True,
        "nativeRendererSandboxVerified": True,
        "exclusiveOwnerDisplayVerified": True,
        "authenticatedOwnerViewerVerified": True,
        "separateDisplayBrowserGroupsVerified": True,
        "metadataOnlyCgroupVerified": True,
        "opaqueTlsVerified": True,
        "noBrowserInstrumentation": True,
        "retirementVerified": True,
        "externalRequests": 0,
    }
    raw = (json.dumps(row, sort_keys=True, indent=2) + "\n").encode("utf8")
    digest = hashlib.sha256(raw).hexdigest()
    validate_native_owner_evidence(
        raw,
        expected_sha256=digest,
        image_digest=row["imageDigest"],
        worker_sha256=row["workerSha256"],
        join_sha256=row["joinSha256"],
        xpra_sha256=row["xpraSha256"],
    )
    return raw, digest


if __name__ == "__main__":
    raw, digest = assemble()
    out = CURRENT / "fixture-candidate-v3.json"
    out.write_bytes(raw)
    print(digest)
