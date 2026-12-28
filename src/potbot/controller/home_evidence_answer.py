"""Host-only Home answer from the actual scoped provider outcome verifier.

This controller renders authenticated typed state, not model-written prose.
It does not dispatch a tool, prove a new action, qualify a language model,
enroll an authority or enable any default live route.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.action_receipt_projection import ExpectedActionScope, project_scoped_action_state
from potbot.models.native_results import strict_object
from potbot.models.provider_outcome_verification import (
    IndependentOutcomeAuthority,
    _binding_for_verified_finding,
    _verified_scoped_provider_findings,
)
from potbot.models.synthesis_projection import VERIFIED_SYNTHESIS_SCOPE

SCHEMA = "potbot.home-scoped-provider-outcome-answer/1"
_STATUS = {
    "verified": "verified_scoped_outcome",
    "request_rejected": "verified_scoped_request_rejection",
    "unverified": "not_verified",
    "conflicting": "conflicting_verified_outcomes",
}


@dataclass(frozen=True, slots=True)
class HomeEvidenceAnswer:
    """Immutable controller result; no raw provider data or model output.

    The exact private scope is retained for controller auditing. Only text is
    intended for the user's answer. Neither this record nor its digest is an
    authorization token or independent proof of provider authenticity.
    """

    text: str
    central_record_json: str
    scope_rendered: bool
    rendering_status: str
    model_invocations: int = 0
    model_quality_verified: bool = False

    @property
    def central_record(self) -> dict[str, Any]:
        return strict_object(self.central_record_json, maximum=8192)


def _render(state: str, operation_ref: str) -> tuple[str, bool, str]:
    """One grounded natural sentence; no raw receipt, prompt or user labels.

    Display only a conservative operation suffix from the actual canonical
    scope. Other canonical operation paths remain in the private record, and
    get a generic status sentence rather than interpolating arbitrary text.
    """
    ref = operation_ref.removeprefix("syn://thing/")
    scoped = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", ref) is not None
    attempt = f'the requested "{ref}" attempt' if scoped else "the requested attempt"
    sentence = {
        "verified": f"The outcome of {attempt} is verified.",
        "request_rejected": f"The provider rejected {attempt}.",
        "unverified": f"The outcome of {attempt} could not be verified.",
        "conflicting": f"The evidence for {attempt} conflicts, so its outcome could not be verified.",
    }[state]
    return (
        sentence,
        scoped,
        ("scoped_controller_render" if scoped else "scope_rendering_held_safe_status_only"),
    )


def answer_scoped_action(
    actor: WorkspaceContext,
    expected_scope: ExpectedActionScope,
    authority: IndependentOutcomeAuthority | None,
    *,
    now: int,
) -> HomeEvidenceAnswer:
    """Recheck independently selected scope and read actual authorized ledger once.

    Neither model/caller context nor asserted projections are supplied. The
    host injects the independent authority from reviewed application assembly;
    no production implementation is provided. The provider verifier checks
    the complete signed ledger, native readback, current scope, chronology and
    atomic consumption before revealing immutable findings. Its rejection
    state describes this exact request only, not global non-occurrence.
    """
    if (
        type(actor) is not WorkspaceContext
        or type(expected_scope) is not ExpectedActionScope
        or expected_scope.actor != actor
        or type(now) is not int
        or not 0 < now <= 2**53 - 1
    ):
        raise InvalidInputError("Host-selected scoped evidence identity differs")
    scope = expected_scope.fields()
    # The only route into positive facts. No caller-supplied findings/bindings.
    findings = _verified_scoped_provider_findings(expected_scope, authority, now=now)
    bindings = tuple(_binding_for_verified_finding(finding) for finding in findings)
    context = {
        "verified_scope": VERIFIED_SYNTHESIS_SCOPE,
        "branches": [
            {
                "investigation": [
                    {
                        "channel": "external_tools",
                        "status": "completed",
                        "findings": [
                            {
                                "source_ref": f.source_ref,
                                "source_sha256": f.source_sha256,
                                "excerpt": f.excerpt,
                                "receipt_ref": f.receipt_ref,
                            }
                            for f in findings
                        ],
                    }
                ]
            }
        ],
    }
    projected = project_scoped_action_state(context, expected_scope, bindings)
    state = projected["state"]
    central: dict[str, Any] = {
        "schema": SCHEMA,
        "state": state,
        "requested_scope": scope,
        "evidence_status": _STATUS[state],
    }
    if state in ("verified", "request_rejected"):
        # The real provider contract does not identify a generic completed
        # effect or rejected-before-effect outcome. Preserve literal authority.
        central["verified_outcome"] = state
        central["receipt_integrity_sha256"] = sorted(
            content_hash(
                {
                    "channel": b.channel,
                    "receipt_ref": b.receipt_ref,
                    "source_ref": b.source_ref,
                    "source_sha256": b.source_sha256,
                    "excerpt_sha256": b.excerpt_sha256,
                }
            )
            for b in bindings
        )
    text, rendered, status = _render(state, scope["operation_ref"])
    return HomeEvidenceAnswer(text, canonical_json(central), rendered, status)
