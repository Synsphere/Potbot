"""Regrade operator-pinned same-runner native adapter evidence.

Only the exact native routing fixtures, model, adapter, generation settings,
loopback runtime, full horizon and retained journal can enter live selection.
Custom specialist tests and portable deployments remain separate.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, _wilson_lower
from potbot.evaluation.fork_benchmark import SYSTEM, _packet, _terminal
from potbot.evaluation.model_adapter_benchmark import AdapterPlan
from potbot.evaluation.offline_model_qualifications import load_catalogue
from potbot.evaluation.routing_portable_receipts import PortableQuality, route_runtime_identity
from potbot.evaluation.routing_probes import probe as routing_probe
from potbot.models.model_io_adapters import adapt_input, adapt_output, contract_from_shape
from potbot.models.providers.ollama_cpu import ollama_cpu_chat_body

if TYPE_CHECKING:
    from potbot.domain.auth import WorkspaceContext
    from potbot.evaluation.routing_evidence import Candidate, Settings
    from potbot.models.hosted_policy import HostedPolicy

MAX_NATIVE_BYTES = 8 * 1024 * 1024


def _read(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(MAX_NATIVE_BYTES + 1)
    if len(data) > MAX_NATIVE_BYTES:
        raise InvalidInputError("Native qualification bundle exceeds bound")
    return data


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in items:
        if key in result:
            raise InvalidInputError("Duplicate native qualification key")
        result[key] = value
    return result


@dataclass(frozen=True)
class NativeQuality(PortableQuality):
    runner_origin: str
    runner_version: str
    version_observer: Callable[[str], str] | None = field(default=None, compare=False, repr=False)

    def current(self) -> bool:
        try:
            return (
                self.expires_at > time.time()
                and not self.path.is_symlink()
                and hashlib.sha256(_read(self.path)).hexdigest() == self.file_sha256
                and (self.version_observer or _runner_version)(self.runner_origin)
                == self.runner_version
            )
        except (OSError, DomainError, ValueError, httpx.HTTPError):
            return False

    def view(self) -> dict[str, Any]:
        return {
            "basis": "native_regraded",
            "operator_pin_sha256": self.trust_sha256,
            "source_passed": self.source_passed,
            "source_total": self.source_total,
            "source_lower_95": self.lower_95,
            "expires_at": datetime.fromtimestamp(self.expires_at, UTC).isoformat(),
        }


def _runner_version(origin: str) -> str:
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", origin):
        raise InvalidInputError("Invalid native runner origin")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
        response = client.get(origin + "/api/version")
        response.raise_for_status()
        version = response.json().get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise InvalidInputError("Unknown native runner version")
    return version


def regrade(
    bundle: dict[str, Any], target: Candidate, policy: HostedPolicy, context: WorkspaceContext
) -> tuple[str, str, int, int, float, float]:
    if set(bundle) != {
        "schema",
        "runtime_sha256",
        "recorded",
        "source_evidence_sha256",
        "manifest_text",
        "execution_settings_text",
        "journal_text",
    } or bundle["schema"] not in {
        "potbot-native-adapter-receipt/v1",
        "potbot-native-legacy-mixed-reasoning/v1",
    }:
        raise InvalidInputError("Invalid native receipt schema")
    if (
        bundle["runtime_sha256"] != route_runtime_identity(context, target)
        or not target.local
        or not target.granted
    ):
        raise InvalidInputError("Native receipt runtime is unapproved or different")
    texts = [bundle[key] for key in ("manifest_text", "execution_settings_text", "journal_text")]
    if any(not isinstance(text, str) for text in texts) or not texts[2].endswith("\n"):
        raise InvalidInputError("Native receipt source text is incomplete")
    if bundle["schema"] == "potbot-native-legacy-mixed-reasoning/v1":
        return _regrade_legacy_mixed_reasoning(bundle, target, policy)
    manifest, execution = (json.loads(text, object_pairs_hook=_unique) for text in texts[:2])
    journal = [json.loads(line, object_pairs_hook=_unique) for line in texts[2].splitlines()]
    plan = AdapterPlan(
        ModelTarget.from_dict(manifest["target"]),
        manifest["role"],
        manifest["difficulty"],
        manifest["profile"],
        manifest["split"],
        manifest["fixture"],
    )
    matches = [
        row
        for row in load_catalogue()
        if row["evidence_sha256"] == bundle["source_evidence_sha256"]
        and row["model"] == target.name
        and row["role"] == plan.role
        and row["difficulty"] == plan.difficulty
        and row["specialization"] == plan.role + ":routing"
        and row["runtime"].get("execution_pin") == manifest["execution_pin"]
        and row["runtime"].get("target", {}).get("revision") == plan.target.revision
    ]
    if len(matches) != 1:
        raise InvalidInputError("Native receipt is not the exact reviewed catalogue result")
    source = matches[0]["source_sha256"]
    for text, suffix in (
        (texts[0], "qualification/manifest.json"),
        (texts[2], "qualification/journal.jsonl"),
    ):
        if hashlib.sha256(text.encode("utf8")).hexdigest() not in [
            value for path, value in source.items() if path.endswith(suffix)
        ]:
            raise InvalidInputError("Native receipt original source bytes differ")
    rule = policy.rule(target.provider, target.name, plan.role)
    runner = policy.local_runner(target.name)
    profile = rule.ollama_generation
    if (
        profile is None
        or not profile.qualification_adapter
        or profile.qualification_adapter != plan.profile
        or target.revision != rule.ollama_manifest_sha256
        or plan.target.model != target.name
        or plan.target.revision != "sha256:" + target.revision
        or plan.target.backend != "loopback_ollama_v1"
        or plan.target.base_url != runner.origin + "/api"
        or plan.split != "qualification"
        or plan.fixture != "routing"
        or plan.target.max_output_tokens != profile.qualification_output_tokens
        or plan.role not in target.roles
        or manifest["plan_sha256"] != plan.identity
        or manifest["suite"] != "model-io-adapter-probes-v1"
        or manifest["execution_pin"] != content_hash(execution)
    ):
        raise InvalidInputError("Native receipt does not match live profile and routing fixture")
    options = {
        "num_ctx": profile.context_tokens,
        "num_thread": profile.cpu_threads,
        "num_predict": profile.qualification_output_tokens,
        "temperature": 0,
        "seed": profile.seed,
    }
    if runner.device == "cpu":
        options["num_gpu"] = 0
    elif profile.gpu_layers is not None:
        options["num_gpu"] = profile.gpu_layers
    if (
        execution.get("options") != options
        or type(execution.get("think")) is not type(profile.think)
        or execution.get("think") != profile.think
        or execution.get("model_manifest") != target.revision
        or execution.get("format") != "text"
        or execution.get("keep_alive", "60s") != "60s"
        or not isinstance(execution.get("runner"), str)
        or runner.device == "gpu"
        and (
            profile.minimum_vram_fraction is None
            or execution.get("minimum_vram_fraction") != profile.minimum_vram_fraction
        )
    ):
        raise InvalidInputError("Native receipt generation options differ")
    recorded = datetime.fromisoformat(bundle["recorded"])
    if (
        recorded.tzinfo is None
        or recorded > datetime.now(UTC)
        or recorded.date().isoformat() != matches[0]["recorded"]
    ):
        raise InvalidInputError("Native receipt date is invalid")
    expiry = (recorded + timedelta(days=90)).timestamp()
    if expiry <= time.time():
        raise InvalidInputError("Native qualification expired")
    frozen = []
    planned = {}
    for cid, probe in plan.cases:
        adapted = adapt_input(
            plan.profile, target.name, SYSTEM, probe.prompt, contract_from_shape(probe.structured)
        )
        if adapted.native_json:
            raise InvalidInputError("Native schema adapters require a separate wire contract")
        packet = _packet(plan.target, adapted.user, adapted.system)
        identity = {"case_id": cid, "profile": plan.profile, "plan_sha256": plan.identity}
        wire = dict(
            case_id=cid, prompt_sha256=packet.identity, system=packet.system, user=packet.user
        )
        request, _, _ = policy.request(
            {"provider": target.provider, "model": target.name, "role": plan.role},
            {
                "prompt": adapted.user,
                "system": adapted.system,
                "temperature": 0,
                "seed": profile.seed,
                "max_output_tokens": profile.qualification_output_tokens,
                "timeout_seconds": profile.qualification_timeout_seconds,
            },
        )
        actual_body = ollama_cpu_chat_body(request, runner, profile)
        expected_body = {
            "model": target.name,
            "messages": [
                {"role": "system", "content": adapted.system},
                {"role": "user", "content": adapted.user},
            ],
            "stream": False,
            "think": profile.think,
            "keep_alive": "60s",
            "options": options,
        }
        if actual_body != expected_body:
            raise InvalidInputError("Current native transport differs from retained benchmark")
        planned[content_hash(identity)] = (identity, wire, probe)
        frozen.append(dict(id=cid, reference=asdict(probe), input_sha256=adapted.digest))
    if manifest["cases"] != frozen or manifest["suite_sha256"] != content_hash(frozen):
        raise InvalidInputError("Native qualification cases differ from the current frozen suite")
    if not isinstance(journal, list) or len(journal) != 2 * len(planned):
        raise InvalidInputError("Native qualification journal is incomplete")
    dispatched, completed = set(), set()
    passed = 0
    for row in journal:
        key = row["cell_key"]
        if key not in planned:
            raise InvalidInputError("Unknown native qualification case")
        identity, wire, question = planned[key]
        if row["request_sha256"] != content_hash(wire) or any(
            row.get(k) != v for k, v in identity.items()
        ):
            raise InvalidInputError("Native qualification request does not match")
        if row["phase"] == "possibly_dispatched":
            if key in dispatched or any(row.get(k) != v for k, v in wire.items()):
                raise InvalidInputError("Duplicate or changed native qualification dispatch")
            dispatched.add(key)
        elif row["phase"] == "terminal":
            if key not in dispatched or key in completed:
                raise InvalidInputError("Unmatched or duplicate native qualification response")
            gen = Generation(**{**row["response"]["generation"], "ollama_deployment": None})
            choice = row["response"]["choices"]
            if (
                not _terminal(plan.target, gen)
                or row["response"]["model"] != target.name
                or len(choice) != 1
                or choice[0]["message"]["content"] != gen.text
                or row["raw"] != gen.text
                or choice[0]["finish_reason"] != gen.finish_reason
                or gen.origin != "measured"
                or not 0 < gen.output_tokens <= profile.qualification_output_tokens
                or gen.elapsed_ms > profile.qualification_timeout_seconds * 1000
            ):
                raise InvalidInputError("Native qualification response identity is invalid")
            value = adapt_output(
                plan.profile,
                gen.text,
                contract_from_shape(question.structured),
                finish_reason=gen.finish_reason,
            )
            passed += int(value is not None and question.accepts(value))
            completed.add(key)
        else:
            raise InvalidInputError("Uncertain native qualification dispatch")
    if dispatched != set(planned) or completed != dispatched:
        raise InvalidInputError("Native qualification horizon did not settle")
    if (passed, len(completed)) != (matches[0]["passed"], matches[0]["case_count"]):
        raise InvalidInputError("Regraded native receipt differs from catalogue")
    return (
        plan.role,
        plan.difficulty,
        passed,
        len(completed),
        _wilson_lower(passed, len(completed)),
        expiry,
    )


def _regrade_legacy_mixed_reasoning(
    bundle: dict[str, Any], target: Candidate, policy: HostedPolicy
) -> tuple[str, str, int, int, float, float]:
    """Verify the earlier mixed-GPU Gemma complex routing run without rewriting evidence.

    Its controller retained exact wire hashes, raw responses, both disjoint splits,
    and actual per-call residency. It predates the adapter-grid journal format.
    Admit only that reviewed source shape and the same current transport/profile.
    This is scoped numerical reasoning evidence, not a browser or synthesis
    acceptance test.
    """
    role, level = "reasoning", "complex"
    manifest_text = bundle["manifest_text"]
    execution_text = bundle["execution_settings_text"]
    journal_text = bundle["journal_text"]
    manifest = json.loads(manifest_text, object_pairs_hook=_unique)
    execution = json.loads(execution_text, object_pairs_hook=_unique)
    rows = [json.loads(line, object_pairs_hook=_unique) for line in journal_text.splitlines()]
    matches = [
        row
        for row in load_catalogue()
        if row["evidence_sha256"] == bundle["source_evidence_sha256"]
        and row["model"] == target.name
        and row["role"] == role
        and row["difficulty"] == level
        and row["specialization"] == "reasoning:routing"
        and row["runtime"].get("execution_pin") == content_hash(execution)
        and row["runtime"].get("io_profile") == "gemma4-native-chat-v1"
        and row["runtime"].get("target", {}).get("revision") == "sha256:" + target.revision
    ]
    if len(matches) != 1:
        raise InvalidInputError("Legacy native receipt is not the exact reviewed catalogue result")
    reviewed = matches[0]
    for key, text in (
        ("manifest.json", manifest_text),
        ("journal.jsonl", journal_text),
        ("execution-settings.json", execution_text),
    ):
        if hashlib.sha256(text.encode("utf8")).hexdigest() != reviewed["source_sha256"].get(key):
            raise InvalidInputError("Legacy native qualification source bytes differ")
    rule = policy.rule(target.provider, target.name, role)
    runner = policy.local_runner(target.name)
    profile = rule.ollama_generation
    if (
        profile is None
        or runner.device != "gpu"
        or profile.qualification_adapter != "gemma4-native-chat-v1"
        or profile.gpu_layers is None
        or profile.minimum_vram_fraction is None
        or profile.think is not True
        or profile.qualification_timeout_seconds != 300
        or target.revision != rule.ollama_manifest_sha256
        or reviewed["runtime"]["target"].get("base_url") != runner.origin + "/api"
        or reviewed["runtime"]["target"].get("max_output_tokens")
        != profile.qualification_output_tokens
        or manifest["suite"] != "routing-probes-v1"
        or manifest["model"] != target.name
        or manifest["artifact"] != target.revision
        or manifest["profile"] != profile.qualification_adapter
        or manifest["think"] is not True
        or manifest["format"] != "native text"
        or execution["model_manifest"] != target.revision
        or execution["profile"] != profile.qualification_adapter
        or execution["think"] is not True
        or execution["format"] != "native text"
        or execution["keep_alive"] != "60s"
        or execution["system"] != SYSTEM
        or not isinstance(execution["runner"], str)
    ):
        raise InvalidInputError("Legacy native qualification does not match current profile")
    options = {
        "num_ctx": profile.context_tokens,
        "num_thread": profile.cpu_threads,
        "num_gpu": profile.gpu_layers,
        "num_predict": profile.qualification_output_tokens,
        "temperature": 0,
        "seed": profile.seed,
    }
    if execution["options"] != options or manifest["options"] != options:
        raise InvalidInputError("Legacy native generation options differ")
    observed_size, observed_vram = (
        execution["observed_model_bytes"],
        execution["observed_vram_bytes"],
    )
    if (
        type(observed_size) is not int
        or type(observed_vram) is not int
        or not 0 < observed_vram <= observed_size
        # Fix the resource floor to the measured fraction rounded down to
        # hundredths; do not invent an unrecorded historical configuration.
        or profile.minimum_vram_fraction != (observed_vram * 100 // observed_size) / 100
    ):
        raise InvalidInputError("Legacy native GPU residency differs from reviewed measurements")
    if manifest["policy"] != {
        "screen_horizon": 12,
        "screen_minimum": 11,
        "qualification_horizon": 53,
        "qualification_minimum": 52,
        "confidence_target": 0.9,
    }:
        raise InvalidInputError("Legacy native qualification gate differs")
    recorded = datetime.fromisoformat(bundle["recorded"])
    if (
        recorded.tzinfo is None
        or recorded > datetime.now(UTC)
        or recorded.date().isoformat() != reviewed["recorded"]
    ):
        raise InvalidInputError("Legacy native qualification date differs")
    expiry = (recorded + timedelta(days=90)).timestamp()
    if expiry <= time.time():
        raise InvalidInputError("Legacy native qualification expired")
    expected = []
    planned = {}
    for split, indices in (("screen", range(564, 576)), ("qualification", range(53))):
        for i in indices:
            question = routing_probe(role, level, i)
            adapted = adapt_input(
                profile.qualification_adapter,
                target.name,
                SYSTEM,
                question.prompt,
                contract_from_shape(question.structured),
            )
            if adapted.native_json:
                raise InvalidInputError("Legacy native wire must be text")
            cid = f"reasoning-complex-{i:04d}"
            expected.append(
                dict(
                    id=cid,
                    index=i,
                    split=split,
                    probe=asdict(question),
                    system=adapted.system,
                    user=adapted.user,
                )
            )
            request, _, _ = policy.request(
                {"provider": target.provider, "model": target.name, "role": role},
                {
                    "prompt": adapted.user,
                    "system": adapted.system,
                    "temperature": 0,
                    "seed": profile.seed,
                    "max_output_tokens": profile.qualification_output_tokens,
                    "timeout_seconds": profile.qualification_timeout_seconds,
                },
            )
            actual = ollama_cpu_chat_body(request, runner, profile)
            historical = {
                "model": target.name,
                "messages": [
                    {"role": "system", "content": adapted.system},
                    {"role": "user", "content": adapted.user},
                ],
                "stream": False,
                "think": True,
                "keep_alive": "60s",
                "options": options,
            }
            if actual != historical:
                raise InvalidInputError("Legacy native wire differs from live transport")
            planned[cid] = (split, question, content_hash(historical))
    if (
        manifest["cases"] != expected
        or content_hash(expected) != reviewed["suite_sha256"]
        or len({c["user"] for c in expected}) != 65
        or len(rows) != 130
    ):
        raise InvalidInputError("Legacy native cases differ from reviewed frozen suite")
    sent: dict[str, float] = {}
    finished = set()
    passes = {"screen": 0, "qualification": 0}
    for row in rows:
        cid = row["case"]
        if cid not in planned:
            raise InvalidInputError("Unknown legacy native case")
        split, question, request_hash = planned[cid]
        utc = row["utc"]
        if type(utc) not in (int, float) or not math.isfinite(utc) or utc <= 0:
            raise InvalidInputError("Invalid legacy native observation time")
        if row["phase"] == "dispatch":
            if (
                set(row) != {"case", "phase", "request_sha256", "utc"}
                or cid in sent
                or row["request_sha256"] != request_hash
            ):
                raise InvalidInputError("Legacy native dispatch is duplicated or differs")
            sent[cid] = utc
        elif row["phase"] == "terminal":
            if (
                cid not in sent
                or cid in finished
                or utc < sent[cid]
                or row["split"] != split
                or row["size"] != observed_size
                or row["vram"] != observed_vram
                or row["finish"] not in {"stop", "length"}
                or any(type(row[key]) is not bool for key in ("valid", "passed", "strict"))
                or type(row["thinking_chars"]) is not int
                or row["thinking_chars"] < 0
                or not isinstance(row["raw"], str)
                or type(row["tokens"]) is not int
                or not 0 < row["tokens"] <= profile.qualification_output_tokens
                or type(row["elapsed_s"]) not in (float, int)
                or not math.isfinite(row["elapsed_s"])
                or not 0 < row["elapsed_s"] <= profile.qualification_timeout_seconds
            ):
                raise InvalidInputError("Legacy native response is unmatched or differs")
            answer = adapt_output(
                profile.qualification_adapter,
                row["raw"],
                contract_from_shape(question.structured),
                finish_reason=row["finish"],
            )
            valid, passed = answer is not None, answer is not None and question.accepts(answer)
            strict = row["finish"] == "stop" and question.accepts(row["raw"])
            if (row["valid"], row["passed"], row["strict"]) != (valid, passed, strict):
                raise InvalidInputError("Legacy native grading disagrees with raw response")
            passes[split] += int(passed)
            finished.add(cid)
        else:
            raise InvalidInputError("Uncertain legacy native dispatch")
    if (
        set(sent) != set(planned)
        or finished != set(sent)
        or passes["screen"] < 11
        or passes["qualification"] < 52
        or (passes["qualification"], 53) != (reviewed["passed"], reviewed["case_count"])
    ):
        raise InvalidInputError("Legacy native qualification horizon/gate did not settle")
    passed = passes["qualification"]
    return role, level, passed, 53, _wilson_lower(passed, 53), expiry


def load_native_quality(
    root: Path,
    context: WorkspaceContext,
    candidates: list[Candidate],
    settings: Settings,
    policy: HostedPolicy,
    *,
    version_observer: Callable[[str], str] | None = None,
) -> tuple[dict[tuple[Candidate, str, str], NativeQuality], dict[str, str]]:
    accepted: dict[tuple[Candidate, str, str], NativeQuality] = {}
    held: dict[str, str] = {}
    if not settings.specialized_routing or not settings.native_quality_trust:
        return accepted, held
    by_runtime = {
        route_runtime_identity(context, model): model
        for model in candidates
        if model.local and model.granted
    }
    versions: dict[str, str] = {}
    for filename, pin in settings.native_quality_trust.items():
        key = "native:" + filename
        try:
            path = root / filename
            if root.is_symlink() or path.is_symlink() or path.resolve().parent != root.resolve():
                raise InvalidInputError("Native receipt escapes the configured directory")
            raw = _read(path)
            if hashlib.sha256(raw).hexdigest() != pin:
                raise InvalidInputError("Native receipt is not operator pinned")
            bundle = json.loads(raw, object_pairs_hook=_unique)
            target = by_runtime.get(bundle["runtime_sha256"])
            if target is None:
                held[key] = "native_target_unavailable"
                continue
            role, level, passed, total, lower, expiry = regrade(bundle, target, policy, context)
            origin = policy.local_runner(target.name).origin
            if origin not in versions:
                versions[origin] = (version_observer or _runner_version)(origin)
                if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", versions[origin]):
                    raise InvalidInputError("Unknown native runner version")
            source_runner = json.loads(bundle["execution_settings_text"])["runner"]
            if not source_runner.startswith("ollama-" + versions[origin] + "-"):
                held[key] = "native_runner_version_changed"
                continue
            if lower < settings.targets.target(level) / 100:
                held[key] = "native_below_target"
                continue
            if settings.measure_runner_memory:
                held[key] = "native_target_memory_measurement_required"
                continue
            value = NativeQuality(
                path,
                pin,
                pin,
                passed,
                total,
                lower,
                0,
                expiry,
                origin,
                versions[origin],
                version_observer,
            )
            k = (target, role, level)
            if k not in accepted or value.lower_95 > accepted[k].lower_95:
                accepted[k] = value
        except (
            OSError,
            DomainError,
            KeyError,
            TypeError,
            ValueError,
            RecursionError,
            httpx.HTTPError,
        ):
            held[key] = "native_evidence_invalid"
    return accepted, held
