"""Pure typed visual preflight. No browser, actual authorization, or dispatch."""

from __future__ import annotations

import math
import re
from typing import Any

from potbot.domain.serialization import canonical_json

CLICK_ARGS = {"observation_id", "source_sha256", "frame", "x", "y"}


def resolve_exact_ocr_click(
    *,
    target_label: str,
    current_frame: int,
    observations: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Resolve a trusted typed exact label, never infer it from untrusted OCR.

    The caller must supply independently authenticated, current observations
    and approved tool metadata. The result is only a proposal; existing live
    authorization, scoped browser and receipt checks must still be applied.
    Ambiguous or malformed data abstains rather than guessing coordinates.
    """
    if (
        type(target_label) is not str
        or not target_label
        or len(target_label) > 160
        or type(current_frame) is not int
        or current_frame < 0
        or type(observations) is not list
        or not 1 <= len(observations) <= 64
        or type(tools) is not list
        or len(tools) > 64
        or any(not isinstance(t, dict) for t in tools)
    ):
        return None
    click = [t for t in tools if t.get("name") == "click"]
    if len(click) != 1:
        return None
    t = click[0]
    args = t.get("arguments")
    if (
        t.get("approved") is not True
        or t.get("available") is not True
        or type(args) is not list
        or len(args) != len(CLICK_ARGS)
        or any(type(a) is not str for a in args)
        or set(args) != CLICK_ARGS
    ):
        return None
    candidates = []
    for obs in observations:
        if not isinstance(obs, dict):
            return None
        # Any stale or incomplete observation is excluded, never treated as
        # a second vote. Unknown modalities or conflicting current findings abstain.
        if (
            obs.get("current") is not True
            or obs.get("status") != "completed"
            or type(obs.get("frame")) is not int
            or obs["frame"] != current_frame
        ):
            continue
        if obs.get("modality") != "image" or obs.get("profile") != "ocr":
            return None
        source = obs.get("source_sha256")
        identity = obs.get("receipt_id")
        dims = obs.get("dimensions")
        findings = obs.get("findings")
        if (
            type(source) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", source)
            or type(identity) is not str
            or not 0 < len(identity) <= 256
            or type(dims) is not list
            or len(dims) != 2
            or any(type(v) is not int or not 0 < v <= 65536 for v in dims)
            or type(findings) is not list
            or len(findings) > 1024
        ):
            return None
        for finding in findings:
            if not isinstance(finding, dict) or type(finding.get("label")) is not str:
                return None
            if finding["label"] != target_label:
                continue
            box = finding.get("box_xyxy")
            score = finding.get("score")
            if (
                type(box) is not list
                or len(box) != 4
                or any(type(v) is not int for v in box)
                or not (0 <= box[0] < box[2] <= dims[0] and 0 <= box[1] < box[3] <= dims[1])
                or type(score) not in {int, float}
                or not math.isfinite(score)
                or not 0 <= score <= 1
            ):
                return None
            candidates.append(
                {
                    "tool": "click",
                    "arguments": {
                        "observation_id": identity,
                        "source_sha256": source,
                        "frame": current_frame,
                        "x": (box[0] + box[2]) // 2,
                        "y": (box[1] + box[3]) // 2,
                    },
                }
            )
    return candidates[0] if len(candidates) == 1 else None


def verify_visual_completion(
    proposal: dict[str, Any] | None,
    receipt: dict[str, Any] | None,
) -> str:
    """Check equality only; receipt authenticity is the caller's obligation."""
    if (
        not isinstance(proposal, dict)
        or set(proposal) != {"tool", "arguments"}
        or proposal.get("tool") != "click"
        or not isinstance(receipt, dict)
    ):
        return "unverified"
    args = proposal.get("arguments")
    if (
        not isinstance(args, dict)
        or set(args) != CLICK_ARGS
        or type(args["source_sha256"]) is not str
        or not re.fullmatch(r"[a-f0-9]{64}", args["source_sha256"])
        or type(args["observation_id"]) is not str
        or not args["observation_id"]
        or any(type(args[k]) is not int or args[k] < 0 for k in ("frame", "x", "y"))
    ):
        return "unverified"
    try:
        if receipt.get("status") == "completed" and canonical_json(
            receipt.get("action")
        ) == canonical_json(proposal):
            return "verified"
    except (TypeError, ValueError, UnicodeError):
        pass
    return "unverified"
