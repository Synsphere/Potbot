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


@pytest.mark.parametrize("variant", ["system-v1", "pixelcue-v1"])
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
