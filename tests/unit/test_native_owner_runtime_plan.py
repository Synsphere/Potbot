"""Pure native owner recipe acceptance tests; never dispatch a real browser."""

import hashlib
import json
from pathlib import PurePosixPath

import pytest

from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError
from potbot.tools.native_owner_runtime_plan import (
    NATIVE_OWNER_COMMAND,
    PHYSICAL_BYTES,
    VIRTUAL_BYTES,
    native_owner_argv,
    recipe_sha256,
    validate_native_owner_evidence,
)

IMAGE = "a" * 64
WORKER = "b" * 64
JOIN = "d" * 64
XPRA = "f" * 64


def evidence():
    return {
        "schema": "potbot.native-owner-runtime-qualification/v3",
        "imageDigest": IMAGE,
        "workerSha256": WORKER,
        "joinSha256": JOIN,
        "xpraSha256": XPRA,
        "recipeSha256": recipe_sha256(),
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


def verify(data, *, expected=None, image=IMAGE, worker=WORKER):
    raw = json.dumps(data).encode()
    validate_native_owner_evidence(
        raw,
        expected_sha256=expected or hashlib.sha256(raw).hexdigest(),
        image_digest=image,
        worker_sha256=worker,
        join_sha256=JOIN,
        xpra_sha256=XPRA,
    )


def test_exact_recipe_exposes_only_three_private_capabilities_and_readonly_signed_root():
    args = native_owner_argv(
        PurePosixPath("/signed/rootfs"),
        321,
        PurePosixPath("/private/display/Xauthority"),
        PurePosixPath("/private/gateway/connect.sock"),
        3,
        4,
    )
    assert args[:7] == (
        "/usr/bin/prlimit",
        f"--as={VIRTUAL_BYTES}",
        "--cpu=600",
        "--fsize=134217728",
        "--nofile=512",
        "--",
        "/usr/bin/bwrap",
    )
    assert args[-7:] == ("--seccomp", "3", "--json-status-fd", "4", "--", *NATIVE_OWNER_COMMAND)
    mounts = [(args[i + 1], args[i + 2]) for i, x in enumerate(args) if x == "--ro-bind"]
    assert mounts == [
        ("/signed/rootfs", "/"),
        ("/tmp/.X11-unix/X321", "/home/.tmp/.X11-unix/X321"),
        ("/private/display/Xauthority", "/home/.tmp/potbot-agent-Xauthority"),
        ("/private/gateway/connect.sock", "/home/.tmp/.potbot-connect/egress.sock"),
    ]
    assert "--bind" not in args and "--share-net" not in args
    assert args[args.index("--tmpfs") + 1] == "/home"
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert args.count("--clearenv") == 1
    assert PHYSICAL_BYTES == 2 * 1024**3 and VIRTUAL_BYTES > PHYSICAL_BYTES
    assert not any("remote-debug" in a or "strace" in a for a in args)


@pytest.mark.parametrize(
    "display,sec,status", [(99, 3, 4), (1000, 3, 4), (321, 3, 3), (321, 0, 4), (True, 3, 4)]
)
def test_invalid_display_or_descriptors(display, sec, status):
    with pytest.raises(ScopeDeniedError):
        native_owner_argv(
            PurePosixPath("/r"), display, PurePosixPath("/a"), PurePosixPath("/g"), sec, status
        )


def test_qualification_requires_pinned_exact_recipe_and_signed_image():
    verify(evidence())
    with pytest.raises(CapabilityUnavailableError):
        verify(evidence(), expected="0" * 64)
    with pytest.raises(CapabilityUnavailableError):
        verify(evidence(), image="c" * 64)
    with pytest.raises(CapabilityUnavailableError):
        verify(evidence(), worker="c" * 64)
    with pytest.raises(CapabilityUnavailableError):
        verify({**evidence(), "recipeSha256": "c" * 64})


@pytest.mark.parametrize(
    "change",
    [
        {"joinSha256": "e" * 64},
        {"xpraSha256": "e" * 64},
        {"authenticatedOwnerViewerVerified": False},
        {"separateDisplayBrowserGroupsVerified": False},
        {"schema": "potbot.native-owner-runtime-qualification/v2"},
        {"nativeRendererSandboxVerified": False},
        {"unmodifiedRootfs": False},
        {"metadataOnlyCgroupVerified": False},
        {"exclusiveOwnerDisplayVerified": False},
        {"retirementVerified": False},
        {"externalRequests": 1},
        {"externalRequests": False},
        {"nativeRendererSandboxVerified": 1},
        {"noBrowserInstrumentation": False},
        {"unexpected": True},
    ],
)
def test_incomplete_or_overlay_evidence_is_rejected(change):
    with pytest.raises(CapabilityUnavailableError):
        verify({**evidence(), **change})


def test_duplicate_key_proof_is_rejected_even_with_matching_hash():
    raw = json.dumps(evidence()).encode()[:-1] + b', "externalRequests":0}'
    with pytest.raises(CapabilityUnavailableError):
        validate_native_owner_evidence(
            raw,
            expected_sha256=hashlib.sha256(raw).hexdigest(),
            image_digest=IMAGE,
            worker_sha256=WORKER,
            join_sha256=JOIN,
            xpra_sha256=XPRA,
        )
