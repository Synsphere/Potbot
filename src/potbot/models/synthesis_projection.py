"""Controller-owned synthesis projection; never promote unreceipted output."""

from __future__ import annotations

from typing import Any

from potbot.domain.errors import InvalidInputError

_CHANNELS = {"external_libraries", "external_tools", "internal_workflows"}
_STATUSES = {
    "completed",
    "unavailable",
    "failed",
    "budget_limited",
    "context_reassessment_required",
    "indeterminate",
    "unverified",
}
VERIFIED_SYNTHESIS_SCOPE = (
    "Only controller-retained completed findings with source digests and invocation receipts "
    "are evidence. Hypotheses and critiques are advisory. Unavailable or discarded findings "
    "do not establish that an action succeeded."
)


def project_verified_synthesis(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep complete trusted finding records and losslessly retain branch hypotheses.

    This is a second structural check on previously admitted tool evidence, not a
    way to authenticate arbitrary source strings. The tool gateway and ledger
    remain responsible for verifying receipts before this projection.
    """
    from potbot.controller.reasoning_investigation import EvidenceFinding

    branches = payload.get("branches")
    if not isinstance(branches, list):
        return payload
    projected = []
    for branch in branches:
        if not isinstance(branch, dict):
            raise InvalidInputError("Synthesis branches must be records")
        records = branch.get("investigation")
        if not isinstance(records, list):
            records = []
        retained = []
        for record in records:
            if not isinstance(record, dict):
                continue
            channel = record.get("channel")
            if not isinstance(channel, str) or channel not in _CHANNELS:
                continue
            status = record.get("status")
            if not isinstance(status, str) or status not in _STATUSES:
                status = "unverified"
            output: dict[str, Any] = {"channel": channel, "status": status}
            if status == "completed":
                candidates = record.get("findings", [])
                if not isinstance(candidates, list):
                    candidates = []
                valid = []
                for item in candidates:
                    if not isinstance(item, dict) or set(item) != {
                        "source_ref",
                        "source_sha256",
                        "excerpt",
                        "receipt_ref",
                    }:
                        continue
                    try:
                        finding = EvidenceFinding(**item)
                    except (InvalidInputError, TypeError, AttributeError):
                        continue
                    valid.append(finding.to_dict())
                output["findings"] = valid
                if record.get("reused") is True:
                    output["reused"] = True
                if len(valid) != len(candidates):
                    output["discarded_findings"] = len(candidates) - len(valid)
                    if not valid:
                        output["status"] = "unverified"
            retained.append(output)
        projected.append({**branch, "investigation": retained})
    return {**payload, "branches": projected, "verified_scope": VERIFIED_SYNTHESIS_SCOPE}


def synthesis_packet_fields(
    payload: dict[str, Any],
) -> tuple[tuple[dict[str, Any], ...], dict[str, Any]]:
    """Move authenticated findings into Home's actual evidence lane.

    Avoid duplicating raw excerpts inside the advisory branch payload. Retain
    branch-to-evidence references and the complete verified observations;
    conflicting excerpts for the same receipt/source identity fail closed.
    """
    projected = project_verified_synthesis(payload)
    branches = projected.get("branches")
    if not isinstance(branches, list):
        return (), projected
    evidence: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    linked = []
    for branch in branches:
        records = []
        for record in branch["investigation"]:
            row = {key: value for key, value in record.items() if key != "findings"}
            refs = []
            for finding in record.get("findings", []):
                key = (
                    record["channel"],
                    finding["receipt_ref"],
                    finding["source_ref"],
                    finding["source_sha256"],
                )
                value = {"channel": record["channel"], "status": "completed", **finding}
                if key in evidence:
                    previous = evidence[key]
                    if {k: v for k, v in previous.items() if k != "evidence_id"} != value:
                        raise InvalidInputError(
                            "Conflicting excerpts for the same admitted receipt"
                        )
                    identity = previous["evidence_id"]
                else:
                    identity = f"e{len(evidence) + 1}"
                    evidence[key] = {"evidence_id": identity, **value}
                if identity not in refs:
                    refs.append(identity)
            if record["status"] == "completed":
                row["evidence_refs"] = refs
            records.append(row)
        linked.append({**branch, "investigation": records})
    if len(evidence) > 64:
        raise InvalidInputError("Synthesis evidence exceeds the bounded prompt capacity")
    context = {
        **projected,
        "branches": linked,
        "verified_scope": (
            "Top-level evidence is controller-retained from completed tool receipts. "
            "Branch evidence_refs link to evidence_id. Guesses and critiques are advisory; "
            "missing evidence never proves an action succeeded."
        ),
    }
    return tuple(evidence.values()), context
