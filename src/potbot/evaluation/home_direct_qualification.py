"""Direct llama.cpp GGUF Home evidence identity, not an admission authority.

The existing Ollama manifest/runner qualification is deliberately not reused.
This verifier checks an independently signed, exact direct-runtime observation
of the original frozen Home free-text cases. There is no model invocation,
network call, route grant or catalogue promotion. A direct-runtime authority
and independently reviewed custody adapter remain required.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_gold_authentication import _verify
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_free_text_bench import (
    HORIZONS,
    SUITE,
    TARGETS,
    grade_batch,
    stage_cases,
)

PROFILE = "potbot.home-direct-gguf-profile/1"
PROFILE_V2 = "potbot.home-direct-gguf-profile/2"
PROFILE_V3 = "potbot.home-direct-gguf-profile/3"
PURE_TOKEN_SCHEMA = "potbot.home-direct-qwen35-pure-token-profile/1"
PURE_TOKEN_OBSERVATION = "potbot.home-direct-qwen35-pure-token-observation/1"
PURE_LAUNCH_ARGS = [
    "-m", "@VERIFIED_GGUF_PATH@", "--alias", "qwen3.5:9b-q4_K_M",
    "--host", "127.0.0.1", "--port", "11457", "--device", "CUDA0",
    "-ngl", "16", "--fit", "off", "-lv", "4", "--offline", "--no-webui",
    "-t", "2", "-tb", "2", "-c", "4096", "-np", "1", "--jinja",
    "--reasoning", "off", "--reasoning-format", "none", "--skip-chat-parsing",
]
PURE_GGUF_SHA256 = "02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d"
PURE_BINARY_SHA256 = "7398415776427543d9c123a8473f20890f310d72cf6cc7500cf54266c6558ff6"
PURE_TOKENIZER_SHA256 = "198a86819576b3dcfc43aeeb0f34104a2e47dde36340b9aed9ee707635242af2"
PURE_TEMPLATE_SHA256 = "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715"
PURE_EOS_ID = 248046
PURE_EOS_PIECE = "<|im_end|>"
PURE_EOG = {
    248044: "<|endoftext|>", 248046: "<|im_end|>", 248063: "<|fim_pad|>",
    248064: "<|repo_name|>", 248065: "<|file_sep|>",
}
PURE_GENERATION_PROMPT = "<|im_start|>assistant\n<think>\n\n</think>\n\n"
PLAIN_ADDENDUM = (
    "Return exactly one short sentence of plain, unformatted natural language. "
    "Do not use Markdown bold, italics, code fences, bullets, headings, or any other "
    "formatting. Preserve all required facts and evidence uncertainty, and never "
    "claim an unsupported verification or tool result. Use no extra sentence or commentary."
)
PLAIN_ADDENDUM_SHA256 = hashlib.sha256(PLAIN_ADDENDUM.encode()).hexdigest()
NATIVE_SAMPLER_ORDER = [
    "penalties", "dry", "top_n_sigma", "top_k", "typ_p", "top_p",
    "min_p", "xtc", "temperature",
]
# The reviewed profile explicitly requests every stage, including disabled stages.
# The independently witnessed effective chain must agree; never infer a disabled
# sampler from omission in the request. Native greedy is an effective terminal
# sampler, not a valid b12977 request sampler name.
NATIVE_EFFECTIVE_CHAIN = [
    "logits", "?penalties", "?dry", "?top-n-sigma", "top-k", "?typical",
    "top-p", "min-p", "?xtc", "temp-ext", "greedy",
]
NATIVE_SAMPLING_SCHEMA = "potbot.home-direct-b12977-sampling/1"
NATIVE_OBSERVATION_SCHEMA = "potbot.home-direct-b12977-sampling-observation/1"
# Narrow first explicit profile; each value must be present in the profile,
# then explicitly emitted on the wire and independently observed. The request
# deliberately does not adopt omitted defaults from an earlier screen.
NATIVE_EXPLICIT_PARAMETERS = {
    "dry_multiplier": 0.0,
    "dry_base": 1.75,
    "dry_allowed_length": 2,
    "dry_penalty_last_n": 64,
    "dry_sequence_breakers": ["\n", ":", '"', "*"],
    "top_n_sigma": -1.0,
    "typical_p": 1.0,
    "xtc_probability": 0.0,
    "xtc_threshold": 0.10,
    "dynatemp_range": 0.0,
    "dynatemp_exponent": 1.0,
    "mirostat": 0,
    "mirostat_tau": 5.0,
    "mirostat_eta": 0.10,
    "adaptive_target": -1.0,
    "adaptive_decay": 0.90,
    "min_keep": 0,
    "ignore_eos": False,
    "n_keep": 0,
    "n_discard": 0,
    "n_probs": 0,
    "logit_bias": {},
    "grammar": "",
    "grammar_lazy": False,
    "backend_sampling": False,
}
MANIFEST = "potbot.home-direct-gguf-manifest/1"
TRUST = "potbot.home-direct-gguf-trust/1"
DISPATCH = "potbot.home-direct-gguf-dispatch/1"
TERMINAL = "potbot.home-direct-gguf-terminal/1"
OWNER_ATTESTATION = "potbot.home-direct-gguf-owner-attestation/1"
OFFLINE_RELEASE = "potbot.home-direct-gguf-offline-release/1"
MAX_RESPONSE_BYTES = 65536
MAX_WIRE_BYTES = 65536
MAX_CASES = max(HORIZONS.values())
SHA = re.compile(r"[0-9a-f]{64}\Z")
GIT = re.compile(r"[0-9a-f]{40}\Z")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
SOURCE_HASH_MODE = "utf8-lf-v1"
SOURCE_PATHS = (
    "evaluation/home_direct_qualification.py",
    "evaluation/home_free_text_bench.py",
    "evaluation/agentic_model_bench.py",
    "evaluation/routing_probes.py",
    "controller/reasoning_evaluation.py",
    "models/prompt_compiler.py",
    "models/synthesis_projection.py",
)


def _digest(value: Any) -> str:
    require(type(value) is str and SHA.fullmatch(value) is not None, "Expected exact SHA-256")
    return value


def _text(value: Any, bound: int) -> str:
    try:
        valid = type(value) is str and 0 < len(value.encode("utf-8")) <= bound
    except UnicodeEncodeError:
        valid = False
    require(valid, "Invalid bounded text")
    return value


def _int(value: Any, minimum: int, maximum: int) -> int:
    require(type(value) is int and minimum <= value <= maximum, "Invalid bounded integer")
    return value


def _utc(value: Any) -> datetime:
    try:
        stamp = datetime.fromisoformat(_text(value, 40))
    except ValueError:
        raise InvalidInputError("Invalid UTC observation timestamp") from None
    require(stamp.utcoffset() == timedelta(0), "Observation timestamp must use UTC")
    return stamp


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def direct_profile(raw: object) -> dict[str, Any]:
    """Validate immutable model, native execution and exact generation settings.

    All pins refer to actual bytes/effective settings, not aliases, filenames or
    model family claims. A verified observer must independently establish these
    at dispatch. Unknown GPU placement or sampling defaults cannot be evidence.
    The first schema covers plain-text native chat, not tools, vision, adapters,
    private stdio workers, or Ollama.
    """
    require(isinstance(raw, dict), "Expected direct profile object")
    v3 = raw.get("schema") == PROFILE_V3
    v2 = raw.get("schema") in (PROFILE_V2, PROFILE_V3)
    keys = {"schema", "runtime_kind", "model", "runtime", "generation"}
    if v2:
        keys |= {"adapter", "native_sampling"}
    if v3:
        keys.add("native_token_integrity")
    p = fields(raw, keys, "direct profile")
    require(
        (p["schema"] == PROFILE and p["runtime_kind"] == "direct_llama_cpp_gguf_chat_v1")
        or (p["schema"] == PROFILE_V2 and p["runtime_kind"] == "direct_llama_cpp_gguf_chat_v2")
        or (v3 and p["runtime_kind"] == "direct_llama_cpp_gguf_chat_v3"),
        "Not an exact direct llama.cpp chat profile",
    )
    model = fields(
        p["model"],
        {
            "id",
            "gguf_sha256",
            "gguf_bytes",
            "quantization",
            "tokenizer_sha256",
            "chat_template_sha256",
        },
        "GGUF model",
    )
    require(
        type(model["id"]) is str and MODEL.fullmatch(model["id"]) is not None,
        "Invalid direct model identifier",
    )
    for key in ("gguf_sha256", "tokenizer_sha256", "chat_template_sha256"):
        _digest(model[key])
    _int(model["gguf_bytes"], 1, 1024**4)
    _text(model["quantization"], 64)
    runtime = fields(
        p["runtime"],
        {
            "binary_sha256",
            "build_version",
            "source_revision",
            "dependency_manifest_sha256",
            "launch_sha256",
            "environment_sha256",
            "rendering_sha256",
            "transport",
            "device",
            "device_configuration_sha256",
        },
        "direct runtime",
    )
    for key in (
        "binary_sha256",
        "dependency_manifest_sha256",
        "launch_sha256",
        "environment_sha256",
        "rendering_sha256",
        "device_configuration_sha256",
    ):
        _digest(runtime[key])
    _text(runtime["build_version"], 128)
    require(
        type(runtime["source_revision"]) is str
        and GIT.fullmatch(runtime["source_revision"]) is not None,
        "Expected exact runner source revision",
    )
    require(
        runtime["transport"] in ("direct_loopback_http", "sandbox_unix_http"),
        "Unknown or non-direct runtime transport",
    )
    require(runtime["device"] in ("cpu", "gpu"), "Explicit device placement required")
    settings = fields(
        p["generation"],
        {
            "context_tokens",
            "total_token_budget",
            "max_output_tokens",
            "threads",
            "gpu_layers",
            "seed",
            "temperature_bps",
            "top_p_bps",
            "top_k",
            "min_p_bps",
            "repeat_penalty_bps",
            "repeat_last_n",
            "presence_penalty_bps",
            "frequency_penalty_bps",
            "sampler_order",
            "stop",
            "template_kwargs",
        },
        "direct generation",
    )
    ctx = _int(settings["context_tokens"], 1024, 32768)
    budget = _int(settings["total_token_budget"], 1000, 200000)
    allowance = min(8192, max(1024, budget // 4))
    _int(settings["max_output_tokens"], 16, min(2048, allowance // 2, ctx - 1))
    _int(settings["threads"], 1, 64)
    gpu = _int(settings["gpu_layers"], 0, 256)
    require((gpu == 0) == (runtime["device"] == "cpu"), "CPU/GPU placement does not match profile")
    _int(settings["seed"], 0, 2**31 - 1)
    _int(settings["temperature_bps"], 0, 20000)
    _int(settings["top_p_bps"], 1, 10000)
    _int(settings["top_k"], 0, 1000)
    _int(settings["min_p_bps"], 0, 10000)
    _int(settings["repeat_penalty_bps"], 1000, 30000)
    _int(settings["repeat_last_n"], -1, ctx)
    _int(settings["presence_penalty_bps"], -20000, 20000)
    _int(settings["frequency_penalty_bps"], -20000, 20000)
    # Exact ordered sampler list, including greedy if that is how the native
    # binary was configured. No hidden default sampler substitution.
    samplers = settings["sampler_order"]
    allowed = {
        "top_k",
        "top_p",
        "min_p",
        "temperature",
        "penalties",
        "greedy",
        "dist",
    }
    if v2:
        require(
            canonical_json(samplers) == canonical_json(NATIVE_SAMPLER_ORDER),
            "V2 requires the exact canonical requested native sampler order",
        )
    else:
        require(
            type(samplers) is list
            and 1 <= len(samplers) <= len(allowed)
            and all(type(s) is str and s in allowed for s in samplers)
            and len(set(samplers)) == len(samplers),
            "Invalid ordered effective sampler profile",
        )
    stops = settings["stop"]
    require(
        type(stops) is list
        and len(stops) <= 16
        and all(type(s) is str and 0 < len(s.encode("utf-8")) <= 128 for s in stops)
        and len(set(stops)) == len(stops),
        "Invalid exact stop profile",
    )
    kwargs = fields(settings["template_kwargs"], {"enable_thinking"}, "template controls")
    require(
        kwargs["enable_thinking"] is False, "Only nonthinking direct plain-text evidence supported"
    )
    if v2:
        _validate_native_v2(p)
    if v3:
        _validate_pure_v3(p)
    # Copy canonical data: a caller cannot mutate the validated profile in-place.
    return json.loads(canonical_json(p))


def _validate_native_v2(profile: dict[str, Any]) -> None:
    require(
        profile["runtime"]["source_revision"] == "1579b02545274244eb159d204218d8dfab37baf0",
        "Unreviewed native sampler source revision",
    )
    adapter = fields(profile["adapter"], {"kind", "system_addendum_sha256"}, "plain adapter")
    require(
        adapter["kind"] == "plain-output-addendum-v1"
        and adapter["system_addendum_sha256"] == PLAIN_ADDENDUM_SHA256,
        "Unknown or changed plain-output addendum",
    )
    native = fields(
        profile["native_sampling"], {"schema", "parameters", "effective_chain"}, "native sampling"
    )
    require(native["schema"] == NATIVE_SAMPLING_SCHEMA, "Unknown native sampler contract")
    require(
        canonical_json(native["parameters"]) == canonical_json(NATIVE_EXPLICIT_PARAMETERS),
        "Missing, changed or unsupported explicit native sampling parameters",
    )
    require(
        canonical_json(native["effective_chain"]) == canonical_json(NATIVE_EFFECTIVE_CHAIN),
        "Unexpected or missing expected effective sampler stages",
    )
    g = profile["generation"]
    # Support only this explicitly reviewed first greedy chain. Other settings
    # need a separate contract instead of assuming identical sampler activation.
    require(
        g["temperature_bps"] == 0
        and g["top_k"] == 40
        and g["top_p_bps"] == 9500
        and g["min_p_bps"] == 500
        and g["repeat_penalty_bps"] == 10000
        and g["repeat_last_n"] == 64
        and g["presence_penalty_bps"] == 0
        and g["frequency_penalty_bps"] == 0
        and g["stop"] == [],
        "Unrepresented native v2 setting",
    )


def _observed_value_matches(actual: object, expected: object) -> bool:
    # llama.cpp b12977 emits binary32 sampling parameters as JSON numbers.
    # Compare exact binary32 representation, not rounded printed baselines or
    # tolerances that could silently accept a different sampler setting.
    if type(expected) is float:
        if type(actual) not in (int, float):
            return False
        try:
            return (math.isfinite(actual) and math.isfinite(expected)
                    and struct.pack("<f", actual) == struct.pack("<f", expected))
        except (OverflowError, struct.error):
            return False
    return canonical_json(actual) == canonical_json(expected)


def _native_observation(profile: dict[str, Any], request: dict[str, Any], raw: object) -> dict[str, Any]:
    """Validate retained actual per-request native sampler trace and settings.

    The independent observer must obtain these records from the actual owner-
    bound runtime and sign their digest in the terminal receipt. A server
    default snapshot, fabricated log or earlier run cannot establish truth.
    This gate checks exact values, not the OS/recorder custody itself.
    """
    o = fields(
        raw,
        {"schema", "source", "sampler_chain", "raw_settings_json", "native_trace"},
        "actual native sampling observation",
    )
    require(o["schema"] == NATIVE_OBSERVATION_SCHEMA, "Unknown native sampling observation")
    require(o["source"] == "independent_owner_bound_runtime", "Unverified native sampling source")
    require(
        canonical_json(o["sampler_chain"]) == canonical_json(profile["native_sampling"]["effective_chain"]),
        "Observed effective sampler chain differs",
    )
    trace = _text(o["native_trace"], MAX_WIRE_BYTES)
    # Retain a nonempty actual trace and match the chain to a complete native
    # sampler-chain line; do not allow an observer to silently omit stages.
    chain_text = " -> ".join(profile["native_sampling"]["effective_chain"])
    lines = [line.split("sampler chain: ", 1)[1].strip() for line in trace.splitlines()
             if "sampler chain: " in line]
    require(lines == [chain_text], "Missing, duplicate or changed native sampler trace")
    settings = _strict_json(_text(o["raw_settings_json"], MAX_WIRE_BYTES))
    expected = dict(profile["native_sampling"]["parameters"])
    for key in (
        "seed", "temperature", "top_k", "top_p", "min_p", "repeat_penalty",
        "repeat_last_n", "presence_penalty", "frequency_penalty", "samplers",
        "stop", "max_tokens", "stream",
    ):
        expected[key] = request[key]
    # JSON need not serialize a float-valued field with a decimal point.
    # These field types come from the reviewed native source, not raw input.
    for key in (
        "temperature", "top_p", "min_p", "repeat_penalty",
        "presence_penalty", "frequency_penalty",
        *(k for k, v in NATIVE_EXPLICIT_PARAMETERS.items() if type(v) is float),
    ):
        expected[key] = float(expected[key])
    # Native reports an empty array of effective biases (wire uses an empty map).
    expected["logit_bias"] = []
    # These observed state fields are explicitly required; they are not inferred
    # from the absence of tools or adapters in the incoming wire.
    expected["lora"] = []
    expected["reasoning_format"] = request["reasoning_format"]
    expected["reasoning_in_content"] = False
    expected["speculative.types"] = "none"
    require(
        all(key in settings and _observed_value_matches(settings[key], value)
            for key, value in expected.items()),
        "Missing or mismatched actual native sampler settings",
    )
    return json.loads(canonical_json(o))



def _validate_pure_v3(p: dict[str, Any]) -> None:
    """Narrow, separately versioned Qwen pinned launch; no generic EOS stripping."""
    model, runtime, g = p["model"], p["runtime"], p["generation"]
    require(
        model == {
            "id": "qwen3.5:9b-q4_K_M", "gguf_sha256": PURE_GGUF_SHA256,
            "gguf_bytes": 5629109120, "quantization": "Q4_K_M",
            "tokenizer_sha256": PURE_TOKENIZER_SHA256,
            "chat_template_sha256": PURE_TEMPLATE_SHA256,
        },
        "Unreviewed pure parser model/tokenizer/template identity",
    )
    require(
        runtime["binary_sha256"] == PURE_BINARY_SHA256
        and runtime["transport"] == "direct_loopback_http"
        and runtime["device"] == "gpu"
        and g["context_tokens"] == 4096 and g["max_output_tokens"] == 256
        and g["threads"] == 2 and g["gpu_layers"] == 16 and g["seed"] == 839,
        "Unreviewed pure parser runtime/device/budget identity",
    )
    native = fields(
        p["native_token_integrity"], {"schema", "launch_descriptor"}, "pure token profile",
    )
    require(native["schema"] == PURE_TOKEN_SCHEMA, "Unknown pure token profile")
    descriptor = {
        "binary_sha256": PURE_BINARY_SHA256, "gguf_sha256": PURE_GGUF_SHA256,
        "argv": PURE_LAUNCH_ARGS,
    }
    require(
        canonical_json(native["launch_descriptor"]) == canonical_json(descriptor)
        and runtime["launch_sha256"] == content_hash(descriptor),
        "Pure parser launch descriptor does not bind exact parameters",
    )


def _pure_token_observation(
    p: dict[str, Any], raw: object, response: dict[str, Any],
    prompt: str, content: str, owner: str, intent: str,
) -> dict[str, Any]:
    """Bind actual terminal IDs and both native decodes, not text normalization.

    Independent observer must capture startup tokenizer output and actual
    owner-bound launch/decoding receipts. This verifies their signed contents,
    not OS ownership, which remains a separate reviewed predispatch proof.
    """
    o = fields(
        raw,
        {
            "schema", "source", "owner_identity_sha256", "intent_id",
            "observed_gguf_sha256", "observed_tokenizer_sha256", "observed_runtime_sha256",
            "observed_launch_descriptor", "startup_tokenizer_trace",
            "full_decode", "body_decode",
        },
        "pure token observation",
    )
    require(
        o["schema"] == PURE_TOKEN_OBSERVATION
        and o["source"] == "independent_owner_bound_runtime"
        and o["owner_identity_sha256"] == owner and o["intent_id"] == intent
        and o["observed_gguf_sha256"] == p["model"]["gguf_sha256"]
        and o["observed_tokenizer_sha256"] == p["model"]["tokenizer_sha256"]
        and o["observed_runtime_sha256"] == content_hash(p["runtime"])
        and canonical_json(o["observed_launch_descriptor"])
        == canonical_json(p["native_token_integrity"]["launch_descriptor"]),
        "Pure token observation identity mismatch",
    )
    trace = _text(o["startup_tokenizer_trace"], MAX_WIRE_BYTES)
    eos = re.findall(r"print_info: EOS token\s*=\s*(\d+) '([^'\r\n]+)'\s*$", trace, re.M)
    eog = re.findall(r"print_info: EOG token\s*=\s*(\d+) '([^'\r\n]+)'\s*$", trace, re.M)
    metadata = re.findall(r"tokenizer\.ggml\.eos_token_id u32\s*=\s*(\d+)\s*$", trace, re.M)
    require(
        eos == [(str(PURE_EOS_ID), PURE_EOS_PIECE)]
        and metadata == [str(PURE_EOS_ID)]
        and sorted(eog) == sorted((str(k), v) for k, v in PURE_EOG.items()),
        "Startup tokenizer EOS/EOG proof is incomplete, duplicate or mismatched",
    )
    verbose = response.get("__verbose")
    require(type(verbose) is dict, "Missing native terminal token evidence")
    settings = verbose.get("generation_settings")
    require(
        type(settings) is dict
        and settings.get("generation_prompt") == PURE_GENERATION_PROMPT
        and verbose.get("prompt") == prompt and prompt.endswith(PURE_GENERATION_PROMPT)
        and verbose.get("stop_type") == "eos" and verbose.get("stop") is True
        and verbose.get("stopping_word") == "" and verbose.get("truncated") is False
        and response["choices"][0]["finish_reason"] == "stop",
        "Pure parser scaffold or EOS terminal proof mismatch",
    )
    ids = verbose.get("tokens")
    require(
        type(ids) is list and 2 <= len(ids) <= p["generation"]["max_output_tokens"]
        and all(type(v) is int and 0 <= v <= 2**31-1 for v in ids)
        and ids[-1] == PURE_EOS_ID and all(v not in PURE_EOG for v in ids[:-1])
        and type(verbose.get("tokens_predicted")) is int
        and verbose["tokens_predicted"] == len(ids)
        and response["usage"]["completion_tokens"] == len(ids),
        "Generated IDs lack exactly one verified terminal EOS or have embedded EOG",
    )
    for name, expected_ids, expected_content in (
        ("full_decode", ids, content + PURE_EOS_PIECE),
        ("body_decode", ids[:-1], content),
    ):
        observed = fields(o[name], {"request_token_ids", "raw_response_json"}, name)
        require(
            canonical_json(observed["request_token_ids"]) == canonical_json(expected_ids),
            "Actual native decode token IDs differ",
        )
        result = _strict_json(_text(observed["raw_response_json"], MAX_RESPONSE_BYTES))
        require(
            type(result.get("content")) is str and result["content"] == expected_content,
            "Native full/body decoding differs from exact expected content",
        )
    require(all(piece not in content for piece in PURE_EOG.values()), "EOG marker appeared in generated answer")
    return json.loads(canonical_json(o))


def canonical_source_sha256(raw: bytes) -> str:
    """Portable Python source identity: CRLF checkout only, no semantic rewriting."""
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise InvalidInputError("Expected UTF-8 frozen Python source") from None
    return _sha_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def _wire(profile: dict[str, Any], case: Any) -> tuple[dict[str, Any], Any]:
    # Use the same compiler and evidence projection as ordinary frozen Home,
    # but identify this transport as direct llama.cpp, never as Ollama.
    packet = case.packet("llamacpp/" + profile["model"]["id"])
    g = profile["generation"]
    system = packet.system
    if profile["schema"] in (PROFILE_V2, PROFILE_V3):
        system += "\n\n" + PLAIN_ADDENDUM
    request = {
        "model": profile["model"]["id"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": packet.user},
        ],
        "max_tokens": g["max_output_tokens"],
        "seed": g["seed"],
        "temperature": g["temperature_bps"] / 10000,
        "top_p": g["top_p_bps"] / 10000,
        "top_k": g["top_k"],
        "min_p": g["min_p_bps"] / 10000,
        "repeat_penalty": g["repeat_penalty_bps"] / 10000,
        "repeat_last_n": g["repeat_last_n"],
        "presence_penalty": g["presence_penalty_bps"] / 10000,
        "frequency_penalty": g["frequency_penalty_bps"] / 10000,
        "samplers": g["sampler_order"],
        "stop": g["stop"],
        "chat_template_kwargs": g["template_kwargs"],
        "stream": False,
        "cache_prompt": False,
    }
    if profile["schema"] in (PROFILE_V2, PROFILE_V3):
        request.update(profile["native_sampling"]["parameters"])
        request.update(verbose=True, reasoning_format="none")
    if profile["schema"] == PROFILE_V3:
        request["return_tokens"] = True
    return request, packet


def direct_manifest(
    raw_profile: object, *, source_revision: str, split: str, level: str, run_nonce: str
) -> dict[str, Any]:
    """Freeze canonical request body bytes and exact existing cohort before dispatch.

    Does not call a tokenizer or server. The signed run observer independently
    observes the actual rendered prompt and token IDs before each send. This
    does not transplant the Ollama token budget proof to direct GGUF.
    """
    profile = direct_profile(raw_profile)
    require(
        type(source_revision) is str and GIT.fullmatch(source_revision) is not None,
        "Expected exact source revision",
    )
    require(
        split in ("development", "screen", "holdout") and level in HORIZONS,
        "Unknown native Home text cohort",
    )
    _digest(run_nonce)
    source_root = Path(__file__).resolve().parent.parent
    cases = stage_cases(split=split, level=level)  # type: ignore[arg-type]
    plan = []
    for case in cases:
        request, packet = _wire(profile, case)
        body = canonical_json(request).encode("utf-8")
        require(len(body) <= MAX_WIRE_BYTES, "Direct request exceeds wire byte bound")
        plan.append(
            {
                "case_id": case.id,
                "packet_sha256": packet.identity,
                "prompt_version": packet.prompt_version,
                "wire_sha256": _sha_bytes(body),
                "max_output_tokens": profile["generation"]["max_output_tokens"],
            }
        )
    return {
        "schema": MANIFEST,
        "suite": SUITE,
        "split": split,
        "level": level,
        "role": "synthesis",
        "source_revision": source_revision,
        "run_nonce": run_nonce,
        "profile": profile,
        "profile_sha256": content_hash(profile),
        "plan": plan,
        "grader_sha256": content_hash(
            [{"id": c.id, "reference": c.reference, "accepted": c.accepted} for c in cases]
        ),
        "source_hash_mode": SOURCE_HASH_MODE,
        "source_sha256": {
            path: canonical_source_sha256((source_root / path).read_bytes())
            for path in SOURCE_PATHS
        },
    }


def signing_message(statement: object) -> str:
    require(
        isinstance(statement, dict)
        and statement.get("schema")
        in (MANIFEST, DISPATCH, TERMINAL, OWNER_ATTESTATION, OFFLINE_RELEASE),
        "Unknown direct Home signing domain",
    )
    encoded = canonical_json(statement)
    require(
        len(encoded.encode("utf-8")) <= 256 * 1024,
        "Direct Home statement exceeds signed size bound",
    )
    return "Potbot direct GGUF Home evidence v1\n" + encoded + "\n"


def _signed(envelope: object, pin: str, expected: dict[str, Any]) -> None:
    row = fields(envelope, {"statement", "proof"}, "direct signed envelope")
    # Compare canonical bytes rather than Python equality (bool/int alias).
    require(canonical_json(row["statement"]) == canonical_json(expected), "Signed binding differs")
    _verify(row["proof"], pin, signing_message(expected), "direct Home observer")


def _strict_json(raw: str) -> dict[str, Any]:
    _text(raw, MAX_RESPONSE_BYTES)

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        output: dict[str, Any] = {}
        for key, value in items:
            require(key not in output, "Duplicate direct response key")
            output[key] = value
        return output

    def nonfinite(_: str) -> None:
        raise InvalidInputError("Nonfinite response value")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=nonfinite)
        require(type(value) is dict, "Expected direct response object")
        canonical_json(value)
        return value
    except (ValueError, TypeError, RecursionError):
        raise InvalidInputError("Malformed direct response") from None


def _response(raw: str, profile: dict[str, Any], prompt_count: int) -> tuple[str, str]:
    reply = _strict_json(raw)
    require(reply.get("model") == profile["model"]["id"], "Returned direct model alias mismatch")
    choices = reply.get("choices")
    require(type(choices) is list and len(choices) == 1, "Expected one direct choice")
    choice = choices[0]
    require(
        type(choice) is dict and type(choice.get("index")) is int and choice["index"] == 0,
        "Invalid direct completion",
    )
    message = choice.get("message")
    require(
        type(message) is dict
        and set(message)
        <= {"role", "content", "reasoning_content", "thinking", "tool_calls", "function_call"}
        and message.get("role") == "assistant"
        and type(message.get("content")) is str,
        "Invalid direct assistant content",
    )
    require(
        message.get("reasoning_content") in (None, "")
        and message.get("thinking") in (None, "")
        and message.get("tool_calls") in (None, [])
        and message.get("function_call") is None,
        "Unexpected reasoning or tool calls",
    )
    content = message["content"]
    require(
        not any(marker in content.casefold() for marker in ("<think>", "</think>", "<tool_call>")),
        "Unexpected thinking/tool markers; no stripping",
    )
    finish = choice.get("finish_reason")
    require(finish in ("stop", "length"), "Unverified terminal completion reason")
    usage = reply.get("usage")
    require(
        type(usage) is dict
        and type(usage.get("prompt_tokens")) is int
        and usage["prompt_tokens"] == prompt_count,
        "Direct prompt token accounting mismatch",
    )
    generated = _int(usage.get("completion_tokens"), 0, profile["generation"]["max_output_tokens"])
    require(
        type(usage.get("total_tokens")) is int
        and usage["total_tokens"] == prompt_count + generated,
        "Direct total token accounting mismatch",
    )
    return content, finish


def verify_direct_home_run(
    trust: object, manifest_envelope: object, observations: object, *, now: datetime | None = None
) -> dict[str, Any]:
    """Verify complete signed exact direct observations; never issue qualification.

    Trust must be supplied from the operator's independent pre-registration.
    The manifest signer and run observer are distinct pinned public identities;
    signatures attest observations, not proof that a server's claims are true.
    A missing/unknown/mismatched or non-terminal receipt blocks the whole run.
    """
    current = now if now is not None else datetime.now(UTC)
    require(
        isinstance(current, datetime) and current.utcoffset() == timedelta(0),
        "UTC verification time required",
    )
    policy = fields(
        trust,
        {
            "schema",
            "evidence_kind",
            "manifest_sha256",
            "profile_sha256",
            "manifest_signer_sha256",
            "observer_signer_sha256",
            "approved_at",
        },
        "operator direct trust",
    )
    require(
        policy["schema"] == TRUST
        and policy["evidence_kind"] in ("synthetic_test", "operator_observed_direct_runtime"),
        "Unknown direct trust scope",
    )
    for key in (
        "manifest_sha256",
        "profile_sha256",
        "manifest_signer_sha256",
        "observer_signer_sha256",
    ):
        _digest(policy[key])
    require(
        policy["manifest_signer_sha256"] != policy["observer_signer_sha256"],
        "Independent signer pins required",
    )
    approved = _utc(policy["approved_at"])
    require(current - timedelta(days=30) <= approved <= current, "Direct trust stale or future")
    envelope = fields(manifest_envelope, {"statement", "proof"}, "direct manifest envelope")
    submitted = fields(
        envelope["statement"],
        {
            "schema",
            "suite",
            "split",
            "level",
            "role",
            "source_revision",
            "run_nonce",
            "profile",
            "profile_sha256",
            "plan",
            "grader_sha256",
            "source_hash_mode",
            "source_sha256",
        },
        "direct manifest",
    )
    manifest = direct_manifest(
        submitted["profile"],
        source_revision=submitted["source_revision"],
        split=submitted["split"],
        level=submitted["level"],
        run_nonce=submitted["run_nonce"],
    )
    manifest_sha = content_hash(manifest)
    require(
        policy["manifest_sha256"] == manifest_sha
        and policy["profile_sha256"] == manifest["profile_sha256"],
        "Operator frozen direct profile or manifest differs",
    )
    _signed(manifest_envelope, policy["manifest_signer_sha256"], manifest)
    require(
        type(observations) is list and len(observations) == len(manifest["plan"]) <= MAX_CASES,
        "Incomplete direct frozen cohort",
    )
    profile = manifest["profile"]
    settings = profile["generation"]
    identities = set()
    responses = {}
    previous = approved
    run_owner: str | None = None
    cases = stage_cases(split=manifest["split"], level=manifest["level"])
    for index, (case, plan, row) in enumerate(
        zip(cases, manifest["plan"], observations, strict=True)
    ):
        keys = {"dispatch", "terminal", "wire_json", "rendered_prompt", "token_ids", "raw_response"}
        v3 = profile["schema"] == PROFILE_V3
        v2 = profile["schema"] in (PROFILE_V2, PROFILE_V3)
        if v3:
            keys.add("native_token_observation")
        if v2:
            keys.add("native_sampling_observation")
        item = fields(row, keys, "direct attempt evidence")
        dispatch = fields(
            fields(item["dispatch"], {"statement", "proof"}, "dispatch envelope")["statement"],
            {
                "schema",
                "manifest_sha256",
                "profile_sha256",
                "case_id",
                "intent_id",
                "sequence",
                "packet_sha256",
                "wire_sha256",
                "rendered_prompt_sha256",
                "token_ids_sha256",
                "prompt_tokens",
                "observed_gguf_sha256",
                "observed_runtime_sha256",
                "owner_identity_sha256",
                "timestamp",
            },
            "direct dispatch",
        )
        intent = content_hash({"manifest": manifest_sha, "case": case.id, "sequence": index})
        require(intent not in identities, "Duplicate direct dispatch intent")
        identities.add(intent)
        request, packet = _wire(profile, case)
        wire = _text(item["wire_json"], MAX_WIRE_BYTES)
        require(
            wire == canonical_json(request) and _sha_bytes(wire.encode()) == plan["wire_sha256"],
            "Actual direct wire packet differs from frozen plan",
        )
        prompt = _text(item["rendered_prompt"], MAX_WIRE_BYTES)
        tokens = item["token_ids"]
        require(
            type(tokens) is list
            and 0 < len(tokens) <= settings["context_tokens"]
            and all(type(t) is int and 0 <= t < 2**31 for t in tokens),
            "Invalid observed tokenizer IDs",
        )
        require(
            len(tokens) + settings["max_output_tokens"] <= settings["context_tokens"],
            "Observed direct tokenizer context bound failed",
        )
        stamp = _utc(dispatch["timestamp"])
        require(previous <= stamp <= current, "Direct dispatch chronology or replay mismatch")
        owner = _digest(dispatch["owner_identity_sha256"])
        if run_owner is None:
            run_owner = owner
        require(owner == run_owner, "Direct owner changed within frozen cohort")
        expected_dispatch = {
            "schema": DISPATCH,
            "manifest_sha256": manifest_sha,
            "profile_sha256": manifest["profile_sha256"],
            "case_id": case.id,
            "intent_id": intent,
            "sequence": index,
            "packet_sha256": packet.identity,
            "wire_sha256": plan["wire_sha256"],
            "rendered_prompt_sha256": _sha_bytes(prompt.encode()),
            "token_ids_sha256": content_hash(tokens),
            "prompt_tokens": len(tokens),
            "observed_gguf_sha256": profile["model"]["gguf_sha256"],
            "observed_runtime_sha256": content_hash(profile["runtime"]),
            "owner_identity_sha256": owner,
            "timestamp": dispatch["timestamp"],
        }
        _signed(item["dispatch"], policy["observer_signer_sha256"], expected_dispatch)
        terminal_keys = {
            "schema", "manifest_sha256", "intent_id", "dispatch_sha256",
            "owner_identity_sha256", "raw_response_sha256", "observed_gguf_sha256",
            "observed_runtime_sha256", "state", "timestamp",
        }
        if v2:
            terminal_keys.add("native_sampling_observation_sha256")
        if v3:
            terminal_keys.add("native_token_observation_sha256")
        terminal = fields(
            fields(item["terminal"], {"statement", "proof"}, "terminal envelope")["statement"],
            terminal_keys,
            "direct terminal",
        )
        end = _utc(terminal["timestamp"])
        require(stamp <= end <= current, "Direct terminal chronology mismatch")
        raw = _text(item["raw_response"], MAX_RESPONSE_BYTES)
        expected_terminal = {
            "schema": TERMINAL,
            "manifest_sha256": manifest_sha,
            "intent_id": intent,
            "dispatch_sha256": content_hash(expected_dispatch),
            "owner_identity_sha256": owner,
            "raw_response_sha256": _sha_bytes(raw.encode()),
            "observed_gguf_sha256": profile["model"]["gguf_sha256"],
            "observed_runtime_sha256": content_hash(profile["runtime"]),
            "state": "completed",
            "timestamp": terminal["timestamp"],
        }
        if v2:
            sampler_observation = _native_observation(
                profile, request, item["native_sampling_observation"]
            )
            verbose = _strict_json(raw).get("__verbose")
            require(type(verbose) is dict, "Missing actual native terminal report")
            require(
                type(verbose.get("generation_settings")) is dict
                and canonical_json(verbose["generation_settings"])
                == canonical_json(_strict_json(sampler_observation["raw_settings_json"])),
                "Actual terminal settings and retained native observation differ",
            )
            # With reasoning_format=none, thought text must not be stripped
            # by the native parser. Compare raw native content to the exact
            # parsed reply and reject hidden or altered text.
            content, _ = _response(raw, profile, len(tokens))
            require(
                type(verbose.get("content")) is str and verbose["content"] == content,
                "Raw native and parsed reply content differ",
            )
            expected_terminal["native_sampling_observation_sha256"] = content_hash(sampler_observation)
            if v3:
                token_observation = _pure_token_observation(
                    profile, item["native_token_observation"], _strict_json(raw),
                    prompt, content, owner, intent,
                )
                expected_terminal["native_token_observation_sha256"] = content_hash(token_observation)
        _signed(item["terminal"], policy["observer_signer_sha256"], expected_terminal)
        responses[case.id] = _response(raw, profile, len(tokens))
        previous = end
    grade = grade_batch(split=manifest["split"], level=manifest["level"], responses=responses)
    blockers = ["direct_runtime_formal_authority_not_implemented"]
    if policy["evidence_kind"] == "synthetic_test":
        blockers.append("synthetic_fixture")
    if manifest["split"] != "holdout":
        blockers.append("not_formal_holdout")
    elif not grade["threshold_met"]:
        blockers.append("strict_existing_threshold_not_met")
    return {
        "schema": "potbot.home-direct-gguf-observation-report/1",
        "trust_sha256": content_hash(policy),
        "signed_receipts_sha256": content_hash(
            [{"dispatch": row["dispatch"], "terminal": row["terminal"]} for row in observations]
        ),
        "proof_verified": True,
        "manifest_sha256": manifest_sha,
        "profile_sha256": manifest["profile_sha256"],
        "strict_grade": grade,
        "blockers": blockers,
        "qualification_eligible": False,
        "automatically_promoted": False,
        "live_routing_granted": False,
    }


def verify_offline_direct_home_quality(
    trust: object,
    manifest_envelope: object,
    observations: object,
    owner_attestation: object,
    operator_release: object,
    *,
    registered_operator_signer_sha256: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify a narrowly delegated offline quality receipt, not live admission.

    The caller MUST supply an operator signer pin already authorized outside the
    result package for this exact offline-purpose authority. Never accept that
    pin from a run, downloaded manifest, or model. The separately pinned
    observer attests exact native owner/file/template/transport proof records;
    the registered operator independently approves their digests before any
    holdout dispatch. This function verifies those signed bindings, not OS
    ownership itself. No trusted direct authority registry or recorder is
    created by this module.
    """
    report = verify_direct_home_run(trust, manifest_envelope, observations, now=now)
    policy = fields(
        trust,
        {
            "schema",
            "evidence_kind",
            "manifest_sha256",
            "profile_sha256",
            "manifest_signer_sha256",
            "observer_signer_sha256",
            "approved_at",
        },
        "operator direct trust",
    )
    operator = _digest(registered_operator_signer_sha256)
    require(
        policy["manifest_signer_sha256"] == operator
        and policy["observer_signer_sha256"] != operator,
        "Direct release signer is not the independently registered operator",
    )
    require(
        policy["evidence_kind"] == "operator_observed_direct_runtime",
        "Synthetic direct evidence cannot issue offline qualification",
    )
    manifest = manifest_envelope["statement"]  # checked by the full verifier above
    grade = report["strict_grade"]
    level = manifest["level"]
    require(
        manifest["split"] == "holdout"
        and grade["complete"] is True
        and grade["total"] == HORIZONS[level]
        and grade["threshold_met"] is True,
        "Direct offline quality requires the complete existing strict holdout gate",
    )
    require(
        grade["wilson_lower_95"] >= TARGETS[level] and grade["invalid_evidence_answers"] == 0,
        "Direct offline confidence or evidence safety threshold not met",
    )

    first = observations[0]["dispatch"]["statement"]  # complete cohort already verified
    owner = first["owner_identity_sha256"]
    profile = manifest["profile"]
    attestation = fields(
        fields(owner_attestation, {"statement", "proof"}, "owner attestation envelope")[
            "statement"
        ],
        {
            "schema",
            "manifest_sha256",
            "profile_sha256",
            "owner_identity_sha256",
            "observed_gguf_sha256",
            "observed_runtime_sha256",
            "observed_tokenizer_sha256",
            "observed_template_sha256",
            "native_owner_observation_sha256",
            "artifact_verification_sha256",
            "tokenizer_template_verification_sha256",
            "transport_verification_sha256",
            "observed_at",
        },
        "direct native attestation",
    )
    approved = _utc(policy["approved_at"])
    attested = _utc(attestation["observed_at"])
    dispatch_time = _utc(first["timestamp"])
    require(approved <= attested <= dispatch_time, "Direct owner attestation chronology mismatch")
    expected_attestation = {
        "schema": OWNER_ATTESTATION,
        "manifest_sha256": report["manifest_sha256"],
        "profile_sha256": report["profile_sha256"],
        "owner_identity_sha256": owner,
        "observed_gguf_sha256": profile["model"]["gguf_sha256"],
        "observed_runtime_sha256": content_hash(profile["runtime"]),
        "observed_tokenizer_sha256": profile["model"]["tokenizer_sha256"],
        "observed_template_sha256": profile["model"]["chat_template_sha256"],
        "native_owner_observation_sha256": _digest(attestation["native_owner_observation_sha256"]),
        "artifact_verification_sha256": _digest(attestation["artifact_verification_sha256"]),
        "tokenizer_template_verification_sha256": _digest(
            attestation["tokenizer_template_verification_sha256"]
        ),
        "transport_verification_sha256": _digest(attestation["transport_verification_sha256"]),
        "observed_at": attestation["observed_at"],
    }
    _signed(owner_attestation, policy["observer_signer_sha256"], expected_attestation)
    release = fields(
        fields(operator_release, {"statement", "proof"}, "operator offline release envelope")[
            "statement"
        ],
        {
            "schema",
            "scope",
            "trust_sha256",
            "manifest_sha256",
            "profile_sha256",
            "owner_attestation_sha256",
            "grader_sha256",
            "specialization",
            "difficulty",
            "case_count",
            "target_bps",
            "released_at",
        },
        "operator offline release",
    )
    released = _utc(release["released_at"])
    require(attested <= released <= dispatch_time, "Offline operator release was not pre-dispatch")
    expected_release = {
        "schema": OFFLINE_RELEASE,
        "scope": "offline_home_quality_only",
        "trust_sha256": report["trust_sha256"],
        "manifest_sha256": report["manifest_sha256"],
        "profile_sha256": report["profile_sha256"],
        "owner_attestation_sha256": content_hash(owner_attestation),
        "grader_sha256": manifest["grader_sha256"],
        "specialization": "free_text_synthesis",
        "difficulty": level,
        "case_count": HORIZONS[level],
        "target_bps": int(TARGETS[level] * 10000),
        "released_at": release["released_at"],
    }
    _signed(operator_release, operator, expected_release)
    # This receipt has a new, explicit identity. It is not a declared runtime
    # alias, checkpoint, or Ollama manifest row, and currently has no live route.
    return {
        "schema": "potbot.home-direct-gguf-offline-quality-receipt/1",
        "qualification_status": "offline_quality_verified",
        "model": profile["model"]["id"],
        "artifact": {
            "kind": "direct_gguf_profile",
            "gguf_sha256": profile["model"]["gguf_sha256"],
            "profile_sha256": report["profile_sha256"],
        },
        "specialization": "free_text_synthesis",
        "difficulty": level,
        "case_count": grade["total"],
        "passed": grade["passed"],
        "wilson_lower_95": grade["wilson_lower_95"],
        "target": TARGETS[level],
        "suite_sha256": manifest["grader_sha256"],
        "source_hash_mode": manifest["source_hash_mode"],
        "source_sha256": manifest["source_sha256"],
        "manifest_sha256": report["manifest_sha256"],
        "trust_sha256": report["trust_sha256"],
        "signed_receipts_sha256": report["signed_receipts_sha256"],
        "owner_attestation_sha256": content_hash(owner_attestation),
        "operator_release_sha256": content_hash(operator_release),
        "registered_operator_signer_sha256": operator,
        "observer_signer_sha256": policy["observer_signer_sha256"],
        "offline_quality_verified": True,
        "catalogue_inserted": False,
        "deployment_availability": "not_checked",
        "production_authority": False,
        "automatically_promoted": False,
        "live_routing_granted": False,
    }
