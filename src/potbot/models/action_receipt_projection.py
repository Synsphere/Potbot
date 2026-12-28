"""Opt-in, state-only development projection of independently verified action receipts.

This is not an issuer or an authenticator. In particular neither a signed
execution trace nor an approved/login-resolved session proves that a requested
external action succeeded. No production provider currently supplies this
exact outcome contract. Do not construct trusted bindings from prompt data.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Literal, TypedDict
from uuid import UUID

from potbot.controller.reasoning_investigation import EvidenceFinding
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.models.native_results import strict_object
from potbot.models.synthesis_projection import VERIFIED_SYNTHESIS_SCOPE
from potbot.models.typed_home_specialists import VerifiedReceiptBinding

OUTCOME_SCHEMA = "potbot.scoped-action-observation/1"
PROJECTION_SCHEMA = "potbot.scoped-action-state-development/1"
ActionState = Literal["verified", "request_rejected", "unverified", "conflicting"]


@dataclass(frozen=True, slots=True)
class ExpectedActionScope:
    """Exact host-selected scope, not an authorization token or input-derived authority."""

    actor: WorkspaceContext
    account_id: UUID
    task_revision_id: UUID
    task_sha256: str
    operation_ref: str
    invocation_id: UUID

    def fields(self) -> dict[str, str]:
        if (
            not isinstance(self.actor, WorkspaceContext)
            or not all(
                isinstance(value, UUID)
                for value in (self.account_id, self.task_revision_id, self.invocation_id)
            )
            or not isinstance(self.task_sha256, str)
            or re.fullmatch(r"[a-f0-9]{64}", self.task_sha256) is None
            or not isinstance(self.operation_ref, str)
            or re.fullmatch(r"syn://thing/[a-zA-Z0-9_.:/-]{1,200}", self.operation_ref) is None
        ):
            raise InvalidInputError("Typed action scope is not canonical")
        return {
            "workspace_id": str(self.actor.workspace_id),
            "principal_id": str(self.actor.principal_id),
            "account_id": str(self.account_id),
            "task_revision_id": str(self.task_revision_id),
            "task_sha256": self.task_sha256,
            "operation_ref": self.operation_ref,
            "invocation_id": str(self.invocation_id),
        }


class ActionStateProjection(TypedDict):
    schema: str
    state: ActionState


def _state(value: ActionState) -> ActionStateProjection:
    return {"schema": PROJECTION_SCHEMA, "state": value}


def project_scoped_action_state(
    controller_context: dict[str, Any],
    expected_scope: ExpectedActionScope,
    verified_bindings: tuple[VerifiedReceiptBinding, ...],
) -> ActionStateProjection:
    """Retain only a closed action state, never original claims or identifiers.

    A trusted caller must obtain these exact bindings independently from an
    authenticated provider outcome ledger, including the whole literal typed
    excerpt digest. Existing VerifiedReceiptBinding is *not* an authority token.
    Do not use trace completion, approval, session state, source hashes, model
    text, or a binding constructed from the very input being evaluated.

    This development entry point is not a general evidence projector: a single
    unbound/malformed/unknown/nonterminal record makes the result unverified.
    The only explicit negative is rejection of this exact scoped invocation;
    it says nothing about what happened elsewhere or at another time.
    """
    if (
        type(controller_context) is not dict
        or controller_context.get("verified_scope") != VERIFIED_SYNTHESIS_SCOPE
        or type(expected_scope) is not ExpectedActionScope
        or type(verified_bindings) is not tuple
        or not 1 <= len(verified_bindings) <= 64
        or any(type(binding) is not VerifiedReceiptBinding for binding in verified_bindings)
    ):
        return _state("unverified")
    try:
        scope = expected_scope.fields()
        bound = set(verified_bindings)
    except (TypeError, InvalidInputError):
        return _state("unverified")
    if len(bound) != len(verified_bindings):
        return _state("unverified")
    branches = controller_context.get("branches")
    if type(branches) is not list or not 1 <= len(branches) <= 64:
        return _state("unverified")
    seen: set[VerifiedReceiptBinding] = set()
    receipts: dict[str, VerifiedReceiptBinding] = {}
    outcomes: set[str] = set()
    count = 0
    for branch in branches:
        if type(branch) is not dict:
            return _state("unverified")
        records = branch.get("investigation")
        if type(records) is not list or not 1 <= len(records) <= 64:
            return _state("unverified")
        for record in records:
            if (
                type(record) is not dict
                or record.get("channel") != "external_tools"
                or record.get("status") != "completed"
            ):
                return _state("unverified")
            findings = record.get("findings")
            if type(findings) is not list or not 1 <= len(findings) <= 64:
                return _state("unverified")
            for raw in findings:
                count += 1
                if (
                    count > 64
                    or type(raw) is not dict
                    or set(raw) != {"source_ref", "source_sha256", "excerpt", "receipt_ref"}
                ):
                    return _state("unverified")
                try:
                    finding = EvidenceFinding(**raw)
                    binding = VerifiedReceiptBinding(
                        "external_tools",
                        finding.receipt_ref,
                        finding.source_ref,
                        finding.source_sha256,
                        hashlib.sha256(finding.excerpt.encode("utf-8")).hexdigest(),
                    )
                    if binding not in bound or (
                        finding.receipt_ref in receipts and receipts[finding.receipt_ref] != binding
                    ):
                        return _state("unverified")
                    value = strict_object(finding.excerpt, maximum=4096)
                except (InvalidInputError, TypeError, ValueError, AttributeError, UnicodeError):
                    return _state("unverified")
                if (
                    set(value) != {"schema", "state", *scope}
                    or value["schema"] != OUTCOME_SCHEMA
                    or any(value[key] != val for key, val in scope.items())
                    or type(value["state"]) is not str
                    or value["state"] not in {"verified", "request_rejected"}
                ):
                    return _state("unverified")
                receipts[finding.receipt_ref] = binding
                seen.add(binding)
                outcomes.add(value["state"])
    if seen != bound:
        return _state("unverified")
    if outcomes == {"verified"}:
        return _state("verified")
    if outcomes == {"request_rejected"}:
        return _state("request_rejected")
    if outcomes == {"verified", "request_rejected"}:
        return _state("conflicting")
    return _state("unverified")
