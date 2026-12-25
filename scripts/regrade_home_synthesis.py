"""Independent regrade of the receipt-grounded Home synthesis qualification profiles.

Reads immutable retained manifests and journals, recreates case and wire hashes
from checked-in fixture code, and independently grades raw responses. This is
offline scoped qualification, never a grant of live model or browser authority.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import re
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import _wilson_lower
from potbot.evaluation.home_synthesis_bench import (
    HORIZONS,
    QUALIFICATION_MINIMUMS,
    SUITE,
    SynthesisCase,
    stage_cases,
)
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.native_results import strict_object
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.prompt_compiler import REASONING_PACKET_PREFIX
from potbot.models.providers.ollama_cpu import ollama_cpu_chat_body, ollama_output_budget

MODEL = "qwen3.5:4b-q4_K_M"
ARTIFACT = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04"
PROFILE = LocalGenerationProfile(4096, 2, 99, False, 839, 2048, 300, "qwen35-native-chat-v1", 0.9)
RUNNER = LocalOllamaRunner(11455, "gpu")
PROFILES = {
    SUITE + "-simple+native-json-schema-v1": ("simple", False),
    SUITE + "-complex+typed-explicit-scope+native-json-schema-v1": ("complex", True),
    SUITE + "-standard+typed-explicit-scope+native-json-schema-v1": ("standard", True),
}
MAX_BYTES = 8 * 1024 * 1024


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require(value: bool, message: str) -> None:
    if not value:
        raise ValueError(message)


def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in items:
        require(key not in result, "Duplicate receipt data key")
        result[key] = value
    return result


def read(path: Path) -> bytes:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as stream:
        result = stream.read(MAX_BYTES + 1)
    require(len(result) <= MAX_BYTES, "Evidence exceeds bounded replay size")
    return result


def output_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "outcome": {"type": "string", "enum": ["verified", "unavailable", "conflicted"]},
            "title": {"type": ["string", "null"]},
            "count": {"type": ["integer", "null"]},
            "downloaded": {"type": "boolean"},
            "receipts": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["outcome", "title", "count", "downloaded", "receipts"],
        "additionalProperties": False,
    }


def wire(case: SynthesisCase, *, typed: bool, gptoss: bool = False) -> dict[str, Any]:
    model = "gpt-oss:20b" if gptoss else MODEL
    artifact = (
        "f38aa0c53da5f8c49d08c43a99df24ff53167fe68e24664a7777288e7656fdfe" if gptoss else ARTIFACT
    )
    runner = LocalOllamaRunner(11441, "gpu") if gptoss else RUNNER
    profile = (
        LocalGenerationProfile(4096, 2, 6, False, 839, 2048, 300, "qwen35-native-chat-v1", 0.08)
        if gptoss
        else PROFILE
    )
    packet_prompt = case.packet("ollama/" + model)
    kept: list[dict[str, Any]] = []
    if typed:
        # These are the explicit task fields, not the expected output. This
        # controlled fixture models an operator-supplied typed selector.
        match = re.match(r"Catalogue (CAT-[0-9]+), revision ([0-9]+)\.", case.task)
        require(match is not None, "Missing explicit fixture task scope")
        assert match is not None
        selector = {"subject": match.group(1), "revision": int(match.group(2))}
        packet = json.loads(packet_prompt.user[len(REASONING_PACKET_PREFIX) :])
        for e in packet["evidence"]:
            try:
                excerpt = strict_object(e["excerpt"], maximum=4096)
            except Exception:
                continue
            if all(
                type(excerpt.get(k)) is type(v) and excerpt.get(k) == v for k, v in selector.items()
            ):
                e["excerpt"] = excerpt
                kept.append(e)
        kept.sort(key=lambda e: e["receipt_ref"])
        ids = {e["evidence_id"] for e in kept}
        for branch in packet["context"]["branches"]:
            for record in branch["investigation"]:
                refs = record.get("evidence_refs", [])
                record["evidence_refs"] = [k for k in refs if k in ids]
                if refs and not record["evidence_refs"]:
                    record["out_of_scope"] = True
        packet["evidence"] = kept
        packet["context"]["typed_scope"] = selector
        packet["context"]["verified_scope"] = (
            "Only the retained completed receipts satisfy the explicit request scope. Hypotheses and out-of-scope records are advisory and do not establish success."
        )
        packet_prompt = replace(
            packet_prompt,
            user=REASONING_PACKET_PREFIX
            + json.dumps(packet, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
            system=packet_prompt.system
            + " The controller has applied trusted typed scope equality. Compare only supplied evidence.",
        )
    cap = min(2048, ollama_output_budget(packet_prompt.system, packet_prompt.user, profile))
    require(cap >= 500, "Pinned context preflight failed")
    policy = HostedPolicy(
        False,
        (
            RateRule(
                "ollama",
                model,
                0,
                0,
                ("synthesis",),
                ollama_manifest_sha256=artifact,
                ollama_runner=runner,
                ollama_generation=profile,
            ),
        ),
    )
    request, _, _ = policy.request(
        {"provider": "ollama", "model": model, "role": "synthesis"},
        dict(
            system=packet_prompt.system,
            prompt=packet_prompt.user,
            max_output_tokens=cap,
            timeout_seconds=120,
            temperature=0,
            seed=839,
        ),
    )
    request = replace(request, response_format="json_object")
    policy.authorize(request)
    if gptoss:
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": packet_prompt.system},
                {"role": "user", "content": packet_prompt.user},
            ],
            "think": "low",
            "stream": False,
            "keep_alive": 300,
            "options": {
                "num_gpu": 6,
                "num_thread": 2,
                "num_ctx": 4096,
                "num_predict": cap,
                "temperature": 0,
                "seed": 839,
            },
        }
    else:
        body = ollama_cpu_chat_body(request, runner, profile)
    schema = output_schema()
    if typed:
        if kept:
            schema["properties"]["receipts"]["items"]["enum"] = [e["receipt_ref"] for e in kept]
        else:
            schema["properties"]["receipts"]["maxItems"] = 0
    body["format"] = schema
    return body


def regrade(manifest_bytes: bytes, journal_bytes: bytes) -> dict[str, Any]:
    manifest = json.loads(manifest_bytes, object_pairs_hook=unique)
    require(
        set(manifest) == {"suite", "model", "artifact", "profile", "wire", "cases"},
        "Manifest shape",
    )
    require(manifest["suite"] in PROFILES, "Unreviewed synthesis suite/pipeline")
    level, typed = PROFILES[manifest["suite"]]
    require(
        manifest["model"] == MODEL
        and manifest["artifact"] == ARTIFACT
        and manifest["profile"] == PROFILE.to_dict(),
        "Exact model/profile pin changed",
    )
    cases = [
        c
        for split in ("screen", "qualification")
        for c in stage_cases(split=split, difficulty=level)
    ]
    expected = [dict(**asdict(c), wire_sha256=content_hash(wire(c, typed=typed))) for c in cases]
    require(
        manifest["cases"] == expected, "Frozen manifest/actual native wire does not match source"
    )
    require(journal_bytes.endswith(b"\n"), "Partial journal tail")
    rows = [json.loads(line, object_pairs_hook=unique) for line in journal_bytes.splitlines()]
    require(len(rows) % 2 == 0 and len(rows) <= 2 * len(cases), "Incomplete or duplicate dispatch")
    counts = {"screen": [0, 0], "qualification": [0, 0]}
    last = 0.0
    for idx, (dispatch, terminal) in enumerate(zip(rows[::2], rows[1::2], strict=True)):
        case = cases[idx]
        require(
            dispatch["phase"] == "dispatch"
            and terminal["phase"] == "terminal"
            and dispatch["case"] == terminal["case"] == case.id
            and dispatch["split"] == terminal["split"] == case.split
            and dispatch["wire_sha256"] == expected[idx]["wire_sha256"]
            and terminal["mode"] == case.mode,
            "Unexpected order/duplicate or case identity",
        )
        require(
            type(terminal["vram"]) is int
            and type(terminal["size"]) is int
            and terminal["size"] > 0
            and terminal["vram"] / terminal["size"] >= 0.9
            and terminal["vram"] <= terminal["size"],
            "Pinned GPU residency not demonstrated",
        )
        require(
            type(terminal["utc"]) in (float, int)
            and type(dispatch["utc"]) in (float, int)
            and math.isfinite(terminal["utc"])
            and last <= dispatch["utc"] <= terminal["utc"],
            "Time ordering changed",
        )
        last = terminal["utc"]
        passed = case.accepts(terminal["raw"], terminal["finish"])
        require(
            type(terminal["passed"]) is bool and terminal["passed"] == passed,
            "Reported score differs from independent raw regrade",
        )
        counts[case.split][0] += 1
        counts[case.split][1] += passed
    screen_n, screen_pass = counts["screen"]
    n, passed = counts["qualification"]
    lower = _wilson_lower(passed, n) if n else None
    qualified = (
        screen_n == 12
        and screen_pass >= 11
        and n == HORIZONS[level]
        and passed >= QUALIFICATION_MINIMUMS[level]
    )
    return dict(
        suite=manifest["suite"],
        difficulty=level,
        typed_scope=typed,
        model=MODEL,
        artifact=ARTIFACT,
        profile=PROFILE.to_dict(),
        screen=dict(scored=screen_n, passed=screen_pass),
        qualification=dict(scored=n, passed=passed, lower_95=lower, offline_qualified=qualified),
        source_sha256={"manifest": digest(manifest_bytes), "journal": digest(journal_bytes)},
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifest", type=Path)
    p.add_argument("journal", type=Path)
    a = p.parse_args()
    print(json.dumps(regrade(read(a.manifest), read(a.journal)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
