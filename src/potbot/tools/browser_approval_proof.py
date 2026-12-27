"""Host-issued, short-lived proof of a confirmed exact browser approval."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError

APPROVAL_KEY_ENV = "POTBOT_XPRA_APPROVAL_KEY"


def _message(workspace: UUID, approval_id: str, revision: int, decision: str, issued: int) -> bytes:
    if (
        not isinstance(workspace, UUID)
        or not isinstance(approval_id, str)
        or not re.fullmatch(r"[a-f0-9]{32}", approval_id)
        or type(revision) is not int
        or not 0 <= revision <= 2**31 - 1
        or decision
        not in (
            "approve",
            "approve_always",
            "decline",
            "revoke",
            "signin_approve",
            "signin_decline",
            "signin_revoke",
            "signin_open",
        )
        or type(issued) is not int
        or not 0 <= issued <= 2**53 - 1
    ):
        raise ScopeDeniedError("Invalid approval proof binding")
    return f"potbot-browser-approval/v1|{workspace}|{approval_id}|{revision}|{decision}|{issued}".encode(
        "ascii"
    )


def sign_browser_approval(
    key: str | None, workspace: UUID, approval_id: str, revision: int, decision: str, issued: int
) -> str:
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key):
        raise ScopeDeniedError("Browser approval signing unavailable")
    return hmac.new(
        key.encode("ascii"),
        _message(workspace, approval_id, revision, decision, issued),
        hashlib.sha256,
    ).hexdigest()


def verify_browser_approval(
    key: str | None,
    workspace: UUID,
    approval_id: str,
    revision: int,
    decision: str,
    issued: int,
    proof: str,
    *,
    now: int | None = None,
) -> None:
    current = int(time.time()) if now is None else now
    if (
        type(issued) is not int
        or not current - 30 <= issued <= current + 3
        or not isinstance(proof, str)
        or not re.fullmatch(r"[a-f0-9]{64}", proof)
    ):
        raise ScopeDeniedError("Browser approval proof expired or malformed")
    expected = sign_browser_approval(key, workspace, approval_id, revision, decision, issued)
    if not hmac.compare_digest(expected, proof):
        raise ScopeDeniedError("Browser approval proof does not match")


def sign_private_signin_preparation(
    key: str | None, workspace: UUID, command: dict, issued: int
) -> str:
    """Bind the complete one-use preparation, not merely the request UUID."""
    from potbot.domain.serialization import canonical_json

    fields = {
        "confirm",
        "requestId",
        "agentId",
        "accountId",
        "url",
        "task",
        "postPaths",
        "maxPosts",
        "readAfterSignIn",
    }
    if (
        not isinstance(key, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key)
        or not isinstance(workspace, UUID)
        or not isinstance(command, dict)
        or not fields <= set(command) <= fields | {"createAgent", "identityProvider"}
        or command["confirm"] is not True
        or not isinstance(command["requestId"], str)
        or type(issued) is not int
        or not 0 <= issued <= 2**53 - 1
    ):
        raise ScopeDeniedError("Invalid private sign-in preparation proof binding")
    try:
        uid = UUID(command["requestId"])
        payload = canonical_json(command).encode("utf-8")
        if str(uid) != command["requestId"] or len(payload) > 4096:
            raise ValueError()
    except (ValueError, TypeError, UnicodeError):
        raise ScopeDeniedError("Invalid private sign-in preparation proof binding") from None
    digest = hashlib.sha256(payload).hexdigest()
    message = f"potbot-private-signin-prepare/v1|{workspace}|{uid}|{digest}|{issued}".encode(
        "ascii"
    )
    return hmac.new(key.encode("ascii"), message, hashlib.sha256).hexdigest()


def verify_private_signin_preparation(
    key: str | None,
    workspace: UUID,
    command: dict,
    issued: int,
    proof: str,
    *,
    now: int | None = None,
) -> None:
    current = int(time.time()) if now is None else now
    if (
        type(issued) is not int
        or not current - 30 <= issued <= current + 3
        or not isinstance(proof, str)
        or not re.fullmatch(r"[a-f0-9]{64}", proof)
    ):
        raise ScopeDeniedError("Private sign-in preparation proof expired or malformed")
    expected = sign_private_signin_preparation(key, workspace, command, issued)
    if not hmac.compare_digest(expected, proof):
        raise ScopeDeniedError("Private sign-in preparation proof does not match")


_NATIVE_OWNER_DECISIONS = frozenset(
    {"approve-opaque-host-scope", "decline-native-owner", "revoke-native-owner"}
)


def sign_native_owner_approval(
    key: str | None,
    actor: WorkspaceContext,
    approval_id: str,
    revision: int,
    scope_sha256: str,
    decision: str,
    issued: int,
) -> str:
    """Distinct domain and complete scope digest; legacy grants cannot be reused."""
    if (
        not isinstance(key, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key)
        or not isinstance(actor, WorkspaceContext)
        or not isinstance(approval_id, str)
        or not re.fullmatch(r"[a-f0-9]{32}", approval_id)
        or type(revision) is not int
        or not 0 <= revision <= 2**31 - 1
        or not isinstance(scope_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", scope_sha256)
        or not isinstance(decision, str)
        or decision not in _NATIVE_OWNER_DECISIONS
        or type(issued) is not int
        or not 0 <= issued <= 2**53 - 1
    ):
        raise ScopeDeniedError("Invalid native owner approval proof binding")
    message = (
        f"potbot-native-owner-approval/v1|{actor.workspace_id}|{actor.principal_id}|"
        f"{approval_id}|{revision}|{scope_sha256}|{decision}|{issued}"
    ).encode("ascii")
    return hmac.new(key.encode("ascii"), message, hashlib.sha256).hexdigest()


def verify_native_owner_approval(
    key: str | None,
    actor: WorkspaceContext,
    approval_id: str,
    revision: int,
    scope_sha256: str,
    decision: str,
    issued: int,
    proof: str,
    *,
    now: int | None = None,
) -> None:
    current = int(time.time()) if now is None else now
    if (
        type(issued) is not int
        or not current - 30 <= issued <= current + 3
        or not isinstance(proof, str)
        or not re.fullmatch(r"[a-f0-9]{64}", proof)
    ):
        raise ScopeDeniedError("Native owner approval proof expired or malformed")
    expected = sign_native_owner_approval(
        key, actor, approval_id, revision, scope_sha256, decision, issued
    )
    if not hmac.compare_digest(expected, proof):
        raise ScopeDeniedError("Native owner approval proof does not match")


def sign_native_owner_viewer(
    key: str | None,
    actor: WorkspaceContext,
    approval_id: str,
    revision: int,
    scope_sha256: str,
    nonce: str,
    issued: int,
) -> str:
    """Separate one-use native viewer domain; not an approval or agent ticket."""
    # Reuse exact field bounds but not the approval-domain MAC.
    sign_native_owner_approval(
        key, actor, approval_id, revision, scope_sha256, "approve-opaque-host-scope", issued
    )
    if not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{32}", nonce):
        raise ScopeDeniedError("Invalid native owner viewer nonce")
    message = (
        f"potbot-native-owner-viewer/v1|{actor.workspace_id}|{actor.principal_id}|"
        f"{approval_id}|{revision}|{scope_sha256}|{nonce}|{issued}"
    ).encode("ascii")
    assert key is not None
    return hmac.new(key.encode("ascii"), message, hashlib.sha256).hexdigest()


def verify_native_owner_viewer(
    key: str | None,
    actor: WorkspaceContext,
    approval_id: str,
    revision: int,
    scope_sha256: str,
    nonce: str,
    issued: int,
    proof: str,
    *,
    now: int | None = None,
) -> None:
    current = int(time.time()) if now is None else now
    if (
        type(issued) is not int
        or not current - 30 <= issued <= current + 3
        or not isinstance(proof, str)
        or not re.fullmatch(r"[a-f0-9]{64}", proof)
    ):
        raise ScopeDeniedError("Native owner viewer proof expired or malformed")
    expected = sign_native_owner_viewer(
        key, actor, approval_id, revision, scope_sha256, nonce, issued
    )
    if not hmac.compare_digest(expected, proof):
        raise ScopeDeniedError("Native owner viewer proof does not match")
