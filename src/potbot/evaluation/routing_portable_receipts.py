"""Read independently signed, operator-pinned portable evidence for current routes."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.portable_qualification import (
    deployment_from_document,
    verify_portable_quality,
)

if TYPE_CHECKING:
    from potbot.domain.auth import WorkspaceContext
    from potbot.evaluation.routing_evidence import Candidate, Settings

MAX_BUNDLE_BYTES = 512 * 1024


def route_runtime_identity(context: WorkspaceContext, candidate: Candidate) -> str:
    """Opaque pin to the exact effective runner, variant and connection in this scope."""
    return content_hash(
        {
            "schema": "potbot-route-runtime/v1",
            "workspace_id": str(context.workspace_id),
            "principal_id": str(context.principal_id),
            "provider": candidate.provider,
            "model": candidate.name,
            "revision": candidate.revision,
            "profile": candidate.profile,
        }
    )


def _bounded(path: Path) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(MAX_BUNDLE_BYTES + 1)
    if len(raw) > MAX_BUNDLE_BYTES:
        raise InvalidInputError("Portable evidence exceeds its input bound")
    return raw


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInputError("Duplicate portable evidence field")
        result[key] = value
    return result


@dataclass(frozen=True)
class PortableQuality:
    path: Path
    file_sha256: str
    trust_sha256: str
    source_passed: int
    source_total: int
    lower_95: float
    pair_total: int
    expires_at: float

    def current(self) -> bool:
        if self.expires_at <= time.time():
            return False
        try:
            return (
                not self.path.is_symlink()
                and hashlib.sha256(_bounded(self.path)).hexdigest() == self.file_sha256
            )
        except (OSError, InvalidInputError):
            return False

    def view(self) -> dict[str, Any]:
        return {
            "basis": "portable_quality",
            "trust_sha256": self.trust_sha256,
            "source_passed": self.source_passed,
            "source_total": self.source_total,
            "source_lower_95": self.lower_95,
            "paired_cases": self.pair_total,
            "expires_at": datetime.fromtimestamp(self.expires_at, UTC).isoformat(),
        }


def load_portable_quality(
    root: Path,
    context: WorkspaceContext,
    candidates: list[Candidate],
    settings: Settings,
) -> tuple[dict[tuple[Candidate, str, str], PortableQuality], dict[str, str]]:
    """Only operator-pinned trust is admitted; an arbitrary self-signed bundle is insufficient."""
    accepted: dict[tuple[Candidate, str, str], PortableQuality] = {}
    held: dict[str, str] = {}
    if not settings.specialized_routing or not settings.portable_quality_trust:
        return accepted, held
    by_runtime = {route_runtime_identity(context, m): m for m in candidates if m.granted}
    for filename, pin in settings.portable_quality_trust.items():
        key = "portable:" + filename
        try:
            path = root / filename
            if root.is_symlink() or path.is_symlink() or path.resolve().parent != root.resolve():
                raise InvalidInputError("Portable file escapes the configured directory")
            raw = _bounded(path)
            bundle = json.loads(raw, object_pairs_hook=_unique)
            if not isinstance(bundle, dict) or set(bundle) != {
                "source",
                "target",
                "trust",
                "quality",
                "equivalence",
            }:
                raise InvalidInputError("Unexpected portable evidence bundle")
            trust = bundle["trust"]
            if content_hash(trust) != pin:
                raise InvalidInputError("Portable trust is not independently pinned")
            target = by_runtime.get(trust["target_runtime_sha256"])
            if target is None:
                held[key] = "portable_target_unavailable"
                continue
            if not target.local:
                # Hosted connection IDs do not attest an exact weight revision.
                held[key] = "portable_target_identity_unverified"
                continue
            source_spec = deployment_from_document(bundle["source"])
            target_spec = deployment_from_document(bundle["target"])
            report = verify_portable_quality(
                source_spec, target_spec, trust, bundle["quality"], bundle["equivalence"]
            )
            scope = report["scope"]
            role, level = scope["role"], scope["difficulty"]
            if str(context.workspace_id) != scope["workspace_id"] or role not in target.roles:
                raise InvalidInputError("Portable role or workspace outside grant")
            if (
                not report["portable_quality_evidence"]
                or report["source_lower_95"] < settings.targets.target(level) / 100
            ):
                held[key] = "portable_below_target"
                continue
            if target.local and settings.measure_runner_memory:
                held[key] = "portable_target_memory_measurement_required"
                continue
            expiry = min(
                datetime.fromisoformat(bundle["quality"]["statement"]["completed_at"])
                + timedelta(days=90),
                datetime.fromisoformat(bundle["equivalence"]["statement"]["completed_at"])
                + timedelta(days=30),
            )
            value = PortableQuality(
                path,
                hashlib.sha256(raw).hexdigest(),
                pin,
                report["source_passed"],
                report["source_total"],
                report["source_lower_95"],
                report["pair_total"],
                expiry.timestamp(),
            )
            k = (target, role, level)
            prior = accepted.get(k)
            if prior is None or (value.lower_95, value.expires_at) > (
                prior.lower_95,
                prior.expires_at,
            ):
                accepted[k] = value
        except (OSError, InvalidInputError, KeyError, TypeError, ValueError, RecursionError):
            held[key] = "portable_evidence_invalid"
    return accepted, held
