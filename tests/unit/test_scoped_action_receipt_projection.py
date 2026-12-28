"""Structural projection controls, not tests of an external outcome issuer."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.controller.browser_login import LoginResolution
from potbot.controller.execution_receipts import ExecutionReceiptService
from potbot.domain.auth import WorkspaceContext
from potbot.models.action_receipt_projection import (
    OUTCOME_SCHEMA,
    PROJECTION_SCHEMA,
    ExpectedActionScope,
    project_scoped_action_state,
)
from potbot.models.synthesis_projection import VERIFIED_SYNTHESIS_SCOPE, project_verified_synthesis
from potbot.models.typed_home_specialists import VerifiedReceiptBinding


@pytest.fixture
def scope():
    return ExpectedActionScope(
        WorkspaceContext(uuid4(), uuid4()),
        uuid4(),
        uuid4(),
        "a" * 64,
        "syn://thing/development-example",
        uuid4(),
    )


def _row(scope, state="verified", *, changes=None, serial="1", raw=None):
    # Test-only synthetic ledger double. This is not provider authentication,
    # does not mint authority, and must never be used to build a live binding.
    excerpt = (
        json.dumps({"schema": OUTCOME_SCHEMA, "state": state, **scope.fields(), **(changes or {})})
        if raw is None
        else raw
    )
    finding = {
        "source_ref": f"syn://thing/test-{serial}",
        "source_sha256": "b" * 64,
        "receipt_ref": f"syn://event/test-{serial}",
        "excerpt": excerpt,
    }
    binding = VerifiedReceiptBinding(
        "external_tools",
        finding["receipt_ref"],
        finding["source_ref"],
        finding["source_sha256"],
        hashlib.sha256(excerpt.encode()).hexdigest(),
    )
    return {"channel": "external_tools", "status": "completed", "findings": [finding]}, binding


def _ctx(*rows):
    return {
        "verified_scope": VERIFIED_SYNTHESIS_SCOPE,
        "branches": [
            {"hypothesis": "Arbitrary non-authoritative text", "investigation": list(rows)}
        ],
    }


def _assert_result(value, expected):
    assert value == {"schema": PROJECTION_SCHEMA, "state": expected}


def test_projection_is_state_only_and_requires_independent_ledger_binding(scope):
    row, binding = _row(scope)
    context = _ctx(row)
    # Existing Home projection is structural; a syntactically well-formed
    # receipt string survives it even without independent proof.
    assert project_verified_synthesis(context)["branches"][0]["investigation"][0]["findings"]
    _assert_result(project_scoped_action_state(context, scope, ()), "unverified")
    _assert_result(project_scoped_action_state(context, scope, (binding,)), "verified")


@pytest.mark.parametrize(
    "field",
    [
        "workspace_id",
        "principal_id",
        "account_id",
        "task_revision_id",
        "task_sha256",
        "operation_ref",
        "invocation_id",
    ],
)
def test_exact_scope_mismatch_is_unverified_even_if_excerpt_digest_bound(scope, field):
    wrong = "foreign-scope-value"
    row, binding = _row(scope, changes={field: wrong})
    _assert_result(project_scoped_action_state(_ctx(row), scope, (binding,)), "unverified")


@pytest.mark.parametrize(
    "status", ["failed", "unavailable", "indeterminate", "unverified", "unknown"]
)
def test_noncompleted_observation_never_establishes_occurrence_or_nonoccurrence(scope, status):
    row, binding = _row(scope)
    row["status"] = status
    _assert_result(project_scoped_action_state(_ctx(row), scope, (binding,)), "unverified")


@pytest.mark.parametrize("state", ["unknown", "failed", "unavailable", "not_performed", True])
def test_nonexplicit_provider_state_is_unverified(scope, state):
    row, binding = _row(scope, state)
    _assert_result(project_scoped_action_state(_ctx(row), scope, (binding,)), "unverified")


def test_receipt_rejection_is_only_scoped_request_rejection(scope):
    row, binding = _row(scope, "request_rejected")
    _assert_result(project_scoped_action_state(_ctx(row), scope, (binding,)), "request_rejected")
    different = replace(scope, invocation_id=uuid4())
    _assert_result(project_scoped_action_state(_ctx(row), different, (binding,)), "unverified")


def test_exact_verified_disagreement_and_duplicates(scope):
    positive, a = _row(scope, "verified", serial="1")
    rejection, b = _row(scope, "request_rejected", serial="2")
    _assert_result(
        project_scoped_action_state(_ctx(positive, rejection), scope, (a, b)), "conflicting"
    )
    _assert_result(project_scoped_action_state(_ctx(positive, positive), scope, (a,)), "verified")
    _assert_result(project_scoped_action_state(_ctx(positive), scope, (a, b)), "unverified")
    _assert_result(
        project_scoped_action_state(_ctx(positive, rejection), scope, (a,)), "unverified"
    )


def test_same_receipt_identity_changed_content_unknown_and_no_leakage(scope):
    one, a = _row(scope, "verified")
    two, b = _row(scope, "request_rejected")  # same receipt ref, different bytes
    _assert_result(project_scoped_action_state(_ctx(one, two), scope, (a, b)), "unverified")
    one["findings"][0]["excerpt"] = "secret-mismatch-sentinel"
    _assert_result(project_scoped_action_state(_ctx(one), scope, (a,)), "unverified")


@pytest.mark.parametrize(
    "raw", ["{}", '{"state":"verified","state":"request_rejected"}', "not-json"]
)
def test_invalid_typed_outcome_never_promoted(scope, raw):
    row, binding = _row(scope, raw=raw)
    _assert_result(project_scoped_action_state(_ctx(row), scope, (binding,)), "unverified")


def test_actual_historical_trace_summary_explicitly_not_assessed_and_login_is_not_outcome(scope):
    # Use actual production public summary shape, not a fabricated signature;
    # this unit test does not assert that the synthetic row was authenticated.
    summary = ExecutionReceiptService._summary(
        {
            "id": uuid4(),
            "body_sha256": "a" * 64,
            "trace_sha256": "b" * 64,
            "trace_artifact_id": uuid4(),
            "signature_artifact_id": uuid4(),
        },
        {"root_status": "completed", "event_count": 2, "run_count": 1},
    )
    assert summary["outcome_verification"] == "not_assessed"
    for opaque in (summary, LoginResolution("verified").public()):
        row, binding = _row(scope, raw=json.dumps(opaque))
        _assert_result(project_scoped_action_state(_ctx(row), scope, (binding,)), "unverified")


@pytest.mark.parametrize(
    "field",
    ["account", "workspace", "principal", "task_sha256", "session", "operation", "revision"],
)
def test_actual_login_bridge_refuses_foreign_scope_or_unexpected_reply_field(scope, field):
    # Exercise the existing host-installed connector adapter, not a fabricated
    # external provider outcome. The synthetic callback never dispatches.
    import time

    from potbot.controller.browser_login import LoginGrant, NativeCredentialManagerBridge
    from potbot.domain.errors import ScopeDeniedError

    grant = LoginGrant(
        uuid4(),
        scope.actor,
        uuid4().hex,
        "https://example.invalid",
        scope.account_id,
        scope.task_sha256,
        time.time() + 60,
        ("passkey",),
    )

    def reply(request):
        receipt = {key: value for key, value in request.items() if key != "operation"}
        receipt["status"] = "verified"
        receipt[field] = "foreign-scope-secret"
        return receipt

    with pytest.raises(ScopeDeniedError, match="scope is invalid") as failure:
        NativeCredentialManagerBridge(reply).attempt("passkey", grant)
    assert "foreign-scope-secret" not in str(failure.value)


def test_missing_and_mixed_unavailable_findings_cannot_upgrade(scope):
    row, binding = _row(scope)
    _assert_result(project_scoped_action_state(_ctx(), scope, (binding,)), "unverified")
    absent = {"channel": "external_tools", "status": "completed", "findings": []}
    _assert_result(project_scoped_action_state(_ctx(absent), scope, (binding,)), "unverified")
    _assert_result(project_scoped_action_state(_ctx(row, absent), scope, (binding,)), "unverified")
    wrong = replace(binding, source_sha256="c" * 64)
    _assert_result(project_scoped_action_state(_ctx(row), scope, (wrong,)), "unverified")
    row, binding = _row(scope, changes={"unexpected": "private-value"})
    _assert_result(project_scoped_action_state(_ctx(row), scope, (binding,)), "unverified")
