"""Persistent image selection binds known publishers, exact bytes and model custody."""

from __future__ import annotations

import sys
from uuid import UUID

import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.sandbox_image_selection import ImageSelection
from potbot.syn_release.contracts import canonical

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Native WSL sandbox image policy")
WORKSPACE = UUID("88888888-8888-4888-8888-888888888888")


def selection():
    return {
        "profile": "potbot.sandbox-image-selection/1",
        "workspace_id": str(WORKSPACE),
        "variant": "pixelcue-v1",
        "source_commit": "12" * 20,
        "image_digest": "34" * 32,
        "pixelcue_models_root": "/home/service/PixelCue/models",
    }


def test_pixelcue_selection_retains_its_exact_signer_digest_and_owning_models():
    value = ImageSelection.parse(canonical(selection()), WORKSPACE)
    assert value.signer.endswith("/pixelcue-worker-image.yml@refs/heads/main")
    assert value.image_digest == "34" * 32
    assert str(value.pixelcue_models_root) == "/home/service/PixelCue/models"
    assert ImageSelection("system-v1", "56" * 20).signer.endswith(
        "/sandbox-system-image.yml@refs/heads/main"
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("variant", "custom-unverified"),
        ("source_commit", "main"),
        ("image_digest", None),
        ("image_digest", "sha256:" + "34" * 32),
        ("pixelcue_models_root", "/tmp/cache"),
        ("pixelcue_models_root", "/home/service/../private/models"),
        ("pixelcue_models_root", None),
    ],
)
def test_partial_or_unreviewed_selections_are_rejected(field, value):
    packet = selection()
    packet[field] = value
    with pytest.raises(InvalidInputError):
        ImageSelection.parse(canonical(packet), WORKSPACE)


def test_selection_cannot_cross_workspace_or_supply_an_arbitrary_signer():
    with pytest.raises(ScopeDeniedError):
        ImageSelection.parse(canonical(selection()), UUID(int=1))
    packet = {**selection(), "signer": "https://attacker.invalid"}
    with pytest.raises(InvalidInputError):
        ImageSelection.parse(canonical(packet), WORKSPACE)


@pytest.mark.parametrize("variant", ["system-v1", "pixelcue-v1", "media-v1"])
def test_registry_tag_is_fixed_by_variant_and_full_source(monkeypatch, variant):
    import json
    from types import SimpleNamespace

    from potbot import wsl_core_runtime as runtime

    calls = []

    def inspect(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"Digest": "sha256:" + "34" * 32}))

    monkeypatch.setattr(runtime.subprocess, "run", inspect)
    assert runtime._resolve_image_digest("12" * 20, variant=variant) == "34" * 32
    assert calls == [
        [
            "/usr/bin/skopeo",
            "inspect",
            f"docker://ghcr.io/synsphere/potbot-sandbox:{variant}-" + "12" * 20 + "-amd64",
        ]
    ]
    with pytest.raises(InvalidInputError):
        runtime._resolve_image_digest("12" * 20, variant="other")
    assert len(calls) == 1


def test_changed_image_digest_is_rejected_before_any_host_qualification(monkeypatch):
    from pathlib import Path

    from potbot import wsl_core_runtime as runtime

    monkeypatch.setattr(runtime, "_resolve_image_digest", lambda *args, **kwargs: "56" * 32)
    monkeypatch.setattr(
        runtime, "_run", lambda *args, **kwargs: pytest.fail("Changed image reached a host command")
    )
    with pytest.raises(runtime.CapabilityUnavailableError, match="administrator selection"):
        runtime._verify_image(
            Path("/unused"),
            "78" * 32,
            "12" * 20,
            None,
            consumer_commit="90" * 20,
            variant="pixelcue-v1",
            expected_digest="34" * 32,
        )


def test_pixelcue_requires_its_fixed_publisher_identity(monkeypatch):
    from pathlib import Path

    from potbot import wsl_core_runtime as runtime

    monkeypatch.setattr(runtime, "_resolve_image_digest", lambda *args, **kwargs: "34" * 32)
    calls = []

    class PublisherProbe(Exception):
        pass

    def verify(argv, **kwargs):
        calls.append(argv)
        raise PublisherProbe

    monkeypatch.setattr(runtime, "_run", verify)
    with pytest.raises(PublisherProbe):
        runtime._verify_image(
            Path("/unused"),
            "78" * 32,
            "12" * 20,
            None,
            consumer_commit="90" * 20,
            variant="pixelcue-v1",
            expected_digest="34" * 32,
        )
    assert (
        calls[0][calls[0].index("--certificate-identity") + 1]
        == ImageSelection.parse(canonical(selection()), WORKSPACE).signer
    )
    assert calls[0][-1] == "ghcr.io/synsphere/potbot-sandbox@sha256:" + "34" * 32


@pytest.mark.parametrize("outcome", ["success", "process_failure", "timeout"])
def test_qualification_retains_evidence_until_the_launcher_and_report_agree(
    tmp_path, monkeypatch, capsys, outcome
):
    import hashlib
    import json
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace

    from potbot import wsl_core_runtime as runtime

    image_digest = "34" * 32
    image_source = "12" * 20
    consumer = "90" * 20
    rootfs = tmp_path / "core-images" / image_digest / "bundle/rootfs"
    rootfs.mkdir(parents=True)
    roots = {
        "/var/lib/potbot/core-images": tmp_path / "core-images",
        "/var/lib/potbot/core-qualification": tmp_path / "core-qualification",
    }
    monkeypatch.setattr(runtime, "Path", lambda path: roots.get(str(path), Path(path)))
    monkeypatch.setattr(runtime, "_resolve_image_digest", lambda source: image_digest)
    monkeypatch.setattr(runtime, "_prepare_image_cache_access", lambda *_: None)
    monkeypatch.setattr(runtime, "_monitor_environment", lambda: {})
    monkeypatch.setattr(runtime.os, "chown", lambda *_: None)
    monkeypatch.setattr(
        runtime,
        "_run",
        lambda *_args, **_kwargs: SimpleNamespace(
            stdout=json.dumps(
                {
                    "os": "linux",
                    "architecture": "amd64",
                    "config": {"Labels": {"org.opencontainers.image.revision": image_source}},
                }
            )
        ),
    )
    scratch_dirs = []

    def qualify(command, **_kwargs):
        scratch = Path(command[command.index("--scratch") + 1])
        scratch_dirs.append(scratch)
        assert (scratch / ".qualification-in-progress").is_file()
        (scratch / "audit/trace-receipt").write_text("retained", encoding="utf-8")
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command, 900)
        workspace = {"qualified_smoke": True, "image_digest": image_digest}
        receipt = hashlib.sha256(
            json.dumps(workspace, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        document = {
            "schema": "potbot.published-image-hosted-smoke/1",
            "qualified_smoke": True,
            "image_digest": image_digest,
            "image_source_commit": image_source,
            "consumer_commit": consumer,
            "kernel_release": runtime.os.uname().release,
            "workspace_smoke": workspace | {"receipt_sha256": receipt},
        }
        (scratch / "summary.json").write_text(json.dumps(document), encoding="utf-8")
        return SimpleNamespace(returncode=int(outcome != "success"))

    monkeypatch.setattr(
        runtime,
        "subprocess",
        SimpleNamespace(run=qualify, TimeoutExpired=subprocess.TimeoutExpired),
    )
    account = SimpleNamespace(pw_uid=1001, pw_gid=69, pw_dir=str(tmp_path))

    def verify():
        return runtime._verify_image(
            tmp_path, "78" * 32, image_source, account, consumer_commit=consumer
        )

    if outcome == "success":
        actual, proof = verify()
        assert actual == rootfs
        assert verify() == (actual, proof)
        assert not (Path(proof["report"]).parent / ".qualification-in-progress").exists()
    else:
        with pytest.raises(runtime.CapabilityUnavailableError, match="Evidence retained"):
            verify()
        (scratch,) = scratch_dirs
        assert (scratch / "audit/trace-receipt").read_text(encoding="utf-8") == "retained"
        assert (scratch / ".qualification-in-progress").is_file()
        with pytest.raises(runtime.CapabilityUnavailableError, match="needs reconciliation"):
            verify()
        if outcome == "process_failure":
            assert (scratch / "summary.json").is_file()
            log = capsys.readouterr().err
            assert '"scratch_retained":true' in log and scratch.name in log
    assert len(scratch_dirs) == 1


def test_scoped_image_qualification_allows_monitor_to_flush_audit(tmp_path, monkeypatch):
    import hashlib

    from scripts.qualify_published_sandbox_image import _monitor_scope

    installed_audit = tmp_path / "installed-audit"
    qualification_audit = tmp_path / "qualification-audit"
    cgroup = tmp_path / "cgroup"
    for directory in (installed_audit, qualification_audit, cgroup):
        directory.mkdir(mode=0o700)
    (cgroup / "cgroup.controllers").touch()
    tool = tmp_path / "pinned-tool"
    payload = b"qualified fixture tool"
    tool.write_bytes(payload)
    tool.chmod(0o700)
    digest = hashlib.sha256(payload).hexdigest()
    environment = {
        "POTBOT_OPERATOR_AUDIT_ROOT": str(installed_audit),
        "POTBOT_OPERATOR_CGROUP_ROOT": str(cgroup),
        "POTBOT_OPERATOR_STRACE": str(tool),
        "POTBOT_OPERATOR_CGROUP_JOIN": str(tool),
        "POTBOT_OPERATOR_STRACE_SHA256": digest,
        "POTBOT_OPERATOR_CGROUP_JOIN_SHA256": digest,
        "POTBOT_OPERATOR_SCOPED_LAUNCHER": "/run/potbot-scoped-worker.sock",
    }
    for key, value in environment.items():
        monkeypatch.setenv(key, value)

    with _monitor_scope(tmp_path, qualification_audit) as monitor:
        assert monitor.monitor_shutdown_seconds == 60.0
        assert monitor.audit_root == qualification_audit
        assert monitor.cgroup_root == cgroup
        assert monitor.strace_sha256 == digest
