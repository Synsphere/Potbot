"""Opt-in owner-bound Windows structured Home observer collector.

No launch, discovery, replay, provider access, or production routing. The
explicit collector consumes a signed preapproved *public* plan, independently
registered trust and actual runtime proofs. The sealed references never enter
this process. This module can be invoked only as an explicit local command.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import http.client
import json
import os
import re
import socket
import struct
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as native
from potbot.evaluation import home_structured_formal_plan as plan
from potbot.evaluation import home_structured_native_receipts as receipts
from potbot.evaluation import home_structured_openmp as omp
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_direct_signing import (
    _canonical_file,
    _json,
    _key_descriptor,
    _load_key,
    _private_directory,
    _publish,
)
from potbot.models.owner_bound_transport import (
    _HEADER_OVERHEAD,
    _address,
    _DeadlineSocket,
    _digest,
    _process,
    _remaining,
    _server_pid,
    _tcp_table,
    _TcpRow,
)

PROOFS = "potbot.home-structured-actual-runtime-proof-records/1"
MAX_HTTP = 65536
MAX_SECONDS = 300
MAX_LOG_DELTA = 65536
SAFE_CHILD_ENV_NAMES = frozenset(("PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR"))
PORT = 11457


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _hash_file(path: Path, expected_bytes: int) -> str:
    p = _canonical_file(path)
    require(p.stat().st_size == expected_bytes, "Artifact byte count differs")
    with p.open("rb") as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
    require(
        (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
        "Artifact changed while hashing",
    )
    return digest


def _log_identity(path: Path) -> str:
    p = _canonical_file(path)
    info = p.stat()
    require(info.st_ino != 0, "Native observer log file identity unavailable")
    return content_hash(
        {
            "path_sha256": hashlib.sha256(os.path.normcase(str(p)).encode()).hexdigest(),
            "device": info.st_dev,
            "inode": info.st_ino,
        }
    )


def _validate_startup(trace: str) -> None:
    eos = re.findall(r"print_info: EOS token\s*=\s*(\d+) '([^'\r\n]+)'\s*$", trace, re.M)
    eog = re.findall(r"print_info: EOG token\s*=\s*(\d+) '([^'\r\n]+)'\s*$", trace, re.M)
    metadata = re.findall(r"tokenizer\.ggml\.eos_token_id u32\s*=\s*(\d+)\s*$", trace, re.M)
    require(
        eos == [(str(native.PURE_EOS_ID), native.PURE_EOS_PIECE)]
        and metadata == [str(native.PURE_EOS_ID)]
        and sorted(eog) == sorted((str(k), v) for k, v in native.PURE_EOG.items()),
        "Native startup tokenizer proof incomplete or different",
    )


def validate_profile_records(profile: dict[str, Any], raw: object) -> None:
    """Bind actual sanitized independently observed records, never ambient environment."""
    p = profile["base_native_profile"]
    records = fields(
        raw,
        {"loaded_dependencies", "child_environment", "renderer", "device"},
        "actual sanitized observed profile",
    )
    runtime = p["runtime"]
    for key, pin in (
        ("loaded_dependencies", "dependency_manifest_sha256"),
        ("child_environment", "environment_sha256"),
        ("renderer", "rendering_sha256"),
        ("device", "device_configuration_sha256"),
    ):
        require(
            content_hash(records[key]) == runtime[pin],
            "Actual sanitized profile record digest differs",
        )
        require(
            type(records[key]) is dict
            and records[key].get("source") == "independent_owner_bound_runtime",
            "Static or unobserved profile record",
        )
    deps = fields(
        records["loaded_dependencies"], {"source", "modules"}, "loaded dependency inventory"
    )
    require(
        type(deps["modules"]) is list and 1 <= len(deps["modules"]) <= 4096,
        "Invalid loaded module inventory",
    )
    identities = set()
    for row in deps["modules"]:
        mod = fields(
            row, {"name", "path_sha256", "file_sha256", "file_bytes"}, "observed loaded module"
        )
        require(
            type(mod["name"]) is str
            and 0 < len(mod["name"]) <= 260
            and "/" not in mod["name"]
            and "\\" not in mod["name"]
            and type(mod["file_bytes"]) is int
            and mod["file_bytes"] > 0,
            "Invalid observed module metadata",
        )
        identity = plan._digest(mod["path_sha256"])
        plan._digest(mod["file_sha256"])
        require(identity not in identities, "Duplicate loaded module identity")
        identities.add(identity)
    if plan.uses_openmp(profile):
        omp.validate_record(records["child_environment"], deps["modules"])
    else:
        env = fields(
            records["child_environment"],
            {"source", "explicit_allowlist_names", "observed_entries"},
            "exact child environment",
        )
        require(
            type(env["explicit_allowlist_names"]) is list
            and type(env["observed_entries"]) is list
            and 0 < len(env["explicit_allowlist_names"]) <= 64,
            "Invalid explicit child environment inventory",
        )
        names = []
        for value in env["observed_entries"]:
            entry = fields(
                value, {"name", "value_sha256"}, "sanitized actual child environment entry"
            )
            name = entry["name"]
            require(
                type(name) is str
                and re.fullmatch(r"[A-Z_][A-Z0-9_]{0,127}", name) is not None
                and name in SAFE_CHILD_ENV_NAMES,
                "Unbounded child environment variable name",
            )
            names.append(name)
            plan._digest(entry["value_sha256"])
        require(
            names == sorted(SAFE_CHILD_ENV_NAMES) and names == env["explicit_allowlist_names"],
            "Actual child environment differs from explicit approved allowlist",
        )
    renderer = fields(
        records["renderer"],
        {
            "source",
            "tokenizer_sha256",
            "template_sha256",
            "structured_suffix_sha256",
            "template_kwargs",
            "reasoning_format",
        },
        "actual renderer",
    )
    require(
        renderer["tokenizer_sha256"] == p["model"]["tokenizer_sha256"]
        and renderer["template_sha256"] == p["model"]["chat_template_sha256"]
        and renderer["structured_suffix_sha256"] == profile["system_suffix_sha256"]
        and canonical_json(renderer["template_kwargs"])
        == canonical_json(p["generation"]["template_kwargs"])
        and renderer["reasoning_format"] == "none",
        "Actual renderer parameters differ",
    )
    device = fields(
        records["device"],
        {
            "source",
            "gpu_index",
            "gpu_uuid_sha256",
            "driver_version",
            "gpu_layers",
            "context_tokens",
            "threads",
            "observed_offload_trace_sha256",
        },
        "actual hardware",
    )
    require(
        type(device["gpu_index"]) is int
        and device["gpu_index"] == 0
        and all(
            type(device[k]) is int and device[k] == p["generation"][k]
            for k in ("gpu_layers", "context_tokens", "threads")
        )
        and type(device["driver_version"]) is str
        and 0 < len(device["driver_version"]) <= 64,
        "Actual native GPU/context/offload configuration differs",
    )
    plan._digest(device["gpu_uuid_sha256"])
    plan._digest(device["observed_offload_trace_sha256"])


def validate_actual_proofs(
    manifest: dict[str, Any], attestation: object, proofs: object
) -> tuple[dict[str, Any], str]:
    """Check exact signed independently-observed records, never ambient env data.

    The external launch/observer probe must actually capture these four
    runtime pins and explicit child-environment allowlist, not a static
    proposed configuration. A signature binds evidence, not its truth.
    """
    p = manifest["profile"]["base_native_profile"]
    a = fields(attestation, {"statement", "proof"}, "observer attestation")["statement"]
    records = fields(
        proofs,
        {
            "schema",
            "artifact_verification",
            "tokenizer_template_verification",
            "transport_verification",
            "native_owner_observation",
        },
        "actual runtime proof records",
    )
    openmp = plan.uses_openmp(manifest["profile"])
    require(
        records["schema"] == (omp.PROOFS_V2 if openmp else PROOFS), "Wrong runtime proof schema"
    )
    for name in (
        "artifact_verification",
        "tokenizer_template_verification",
        "transport_verification",
        "native_owner_observation",
    ):
        require(
            content_hash(records[name]) == a[name + "_sha256"],
            "Signed runtime proof digest differs",
        )
    ar = fields(
        records["artifact_verification"],
        {"gguf_sha256", "gguf_bytes", "binary_sha256", "actual_loaded_dependency_manifest_sha256"},
        "observed artifact proof",
    )
    require(
        ar
        == {
            "gguf_sha256": p["model"]["gguf_sha256"],
            "gguf_bytes": p["model"]["gguf_bytes"],
            "binary_sha256": p["runtime"]["binary_sha256"],
            "actual_loaded_dependency_manifest_sha256": p["runtime"]["dependency_manifest_sha256"],
        },
        "Observed artifact/dependency proof differs",
    )
    tok = fields(
        records["tokenizer_template_verification"],
        {
            "tokenizer_sha256",
            "template_sha256",
            "startup_tokenizer_trace",
            "actual_rendering_sha256",
        },
        "actual tokenizer/template proof",
    )
    require(
        tok["tokenizer_sha256"] == p["model"]["tokenizer_sha256"]
        and tok["template_sha256"] == p["model"]["chat_template_sha256"]
        and tok["actual_rendering_sha256"] == p["runtime"]["rendering_sha256"],
        "Observed tokenizer/template/renderer differs",
    )
    startup = native._text(tok["startup_tokenizer_trace"], native.MAX_WIRE_BYTES)
    _validate_startup(startup)
    tr = fields(
        records["transport_verification"],
        {"transport", "host", "port", "owner_identity_sha256", "exclusive_observer"},
        "observed transport proof",
    )
    require(
        tr
        == {
            "transport": "direct_loopback_http",
            "host": "127.0.0.1",
            "port": PORT,
            "owner_identity_sha256": a["owner_identity_sha256"],
            "exclusive_observer": True,
        }
        and type(tr["exclusive_observer"]) is bool,
        "Observer transport is not exclusive exact loopback",
    )
    own = fields(
        records["native_owner_observation"],
        {
            "descriptor",
            "observed_launch_descriptor",
            "actual_environment_sha256",
            "actual_device_configuration_sha256",
            "explicit_child_environment_verified",
            "native_log_identity_sha256",
            "actual_profile_records",
        }
        | ({"runtime_environment_witness"} if openmp else set()),
        "observed owner process proof",
    )
    d = own["descriptor"]
    require(
        receipts.process_identity(manifest["profile"], d) == a["owner_identity_sha256"]
        and canonical_json(own["observed_launch_descriptor"])
        == canonical_json(p["native_token_integrity"]["launch_descriptor"])
        and own["actual_environment_sha256"] == p["runtime"]["environment_sha256"]
        and own["actual_device_configuration_sha256"] == p["runtime"]["device_configuration_sha256"]
        and own["explicit_child_environment_verified"] is True,
        "Missing or mismatched observed runtime environment/device/launch",
    )
    plan._digest(own["native_log_identity_sha256"])
    validate_profile_records(manifest["profile"], own["actual_profile_records"])
    if openmp:
        witness = omp.validate_witness(
            own["actual_profile_records"]["child_environment"],
            d,
            own["runtime_environment_witness"],
        )
        require(
            content_hash(witness) == d["runtime_environment_witness_sha256"],
            "OpenMP runtime witness differs from exact process identity",
        )
    return d, startup


def validate_public_plan(
    manifest: dict[str, Any],
    trust: object,
    observer_attestation: object,
    owner_release: object,
    wires: object,
    proofs: object,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    release = plan.verify_signed_predispatch_bindings(
        manifest, trust, observer_attestation, owner_release
    )
    require(
        trust["evidence_kind"] == "operator_observed_structured_runtime"
        or plan.is_publisher_run(trust),
        "Synthetic or provisional authority cannot collect formal evidence",
    )
    require(
        type(wires) is list and len(wires) == len(manifest["plan"]) == 110,
        "Incomplete public wire plan",
    )
    p = manifest["profile"]["base_native_profile"]
    for w, case in zip(wires, manifest["plan"], strict=True):
        row = fields(w, {"draft_id", "wire_json"}, "model-facing public wire")
        wire = native._text(row["wire_json"], native.MAX_WIRE_BYTES)
        require(
            row["draft_id"] == case["draft_id"]
            and hashlib.sha256(wire.encode()).hexdigest() == case["wire_sha256"],
            "Exact public wire does not match approved manifest",
        )
        req = native._strict_json(wire)
        require(wire == canonical_json(req), "Public wire is not canonical JSON")
        messages = req.get("messages")
        require(
            type(messages) is list
            and len(messages) == 2
            and all(type(m) is dict and set(m) == {"role", "content"} for m in messages)
            and messages[0]["role"] == "system"
            and messages[1]["role"] == "user",
            "Unexpected model-facing message structure",
        )
        user = messages[1]["content"]
        require(
            type(user) is str
            and user.startswith("Authoritative task and evidence packet (JSON data):\n"),
            "Unexpected model-facing data prefix",
        )
        fact = native._strict_json(user.split("\n", 1)[1])
        fields(
            fact, {"task", "context", "constraints", "evidence"}, "model-facing structured facts"
        )
        require(
            fact["constraints"] == [] and fact["evidence"] == [],
            "Unexpected extra facts/constraints",
        )
        if plan.is_ordinary_v5(manifest["profile"]):
            from potbot.evaluation.home_ordinary_v5_formal import validate_public_wire

            validate_public_wire(manifest["profile"], fact, wire, case)
            continue
        ctx = fields(
            fact["context"],
            {"controller_verified_receipt_projection", "verified_scope"},
            "model-facing structured projection",
        )
        require(
            ctx["verified_scope"] == plan.VERIFIED_SCOPE, "Unknown structured evidence boundary"
        )
        projection = ctx["controller_verified_receipt_projection"]
        require(
            type(projection) is dict and projection.get("state") in plan.STATES,
            "Invalid typed fixture projection",
        )
        if projection["state"] in ("unverified", "conflicting"):
            require(set(projection) == {"state"}, "Negative projection carries hidden evidence")
        else:
            fields(
                projection,
                {"state", "scope", "verified_result", "receipt_integrity_sha256"},
                "positive synthetic projection",
            )
            require(
                type(projection["scope"]) is dict
                and {"task_id", "operation", "object"} <= set(projection["scope"])
                and set(projection["scope"])
                <= {"task_id", "operation", "object", "account", "revision"}
                and projection["verified_result"]
                == ("completed" if projection["state"] == "verified_completed" else "rejected")
                and type(projection["receipt_integrity_sha256"]) is list
                and 1 <= len(projection["receipt_integrity_sha256"]) <= 64,
                "Invalid positive fixture projection",
            )
            for h in projection["receipt_integrity_sha256"]:
                plan._digest(h)

        require(
            plan.difficulty(fact["task"] + json.dumps(ctx)) == plan.DIFFICULTY,
            "Not actual standard tier",
        )
        expected, packet = native._wire(p, plan._StructuredCase(fact["task"], ctx))
        expected["messages"][0]["content"] = packet.system + plan.SUFFIX
        require(
            packet.identity == case["packet_sha256"] and canonical_json(expected) == wire,
            "Exact compiler/runtime wire mismatch",
        )
    descriptor, startup = validate_actual_proofs(manifest, observer_attestation, proofs)
    if plan.is_publisher_run(trust):
        from potbot.evaluation.home_ordinary_v5_publisher import validate_device_proof

        validate_device_proof(proofs)
    return release, descriptor, startup


def _exclusive_pid(raw: bytes, client: tuple[str, int], server: tuple[str, int], pid: int) -> None:
    require(_server_pid(raw, client, server) == pid, "Established tuple owner mismatch")
    # Only the independently dedicated runtime may use this port during collection.
    count = struct.unpack_from("<I", raw)[0]
    size = ctypes.sizeof(_TcpRow)
    matches = 0
    for i in range(count):
        row = _TcpRow.from_buffer_copy(raw, 4 + i * size)
        if (
            row.state == 5
            and (_address(row.local_address), socket.ntohs(row.local_port & 0xFFFF)) == server
        ):
            matches += 1
    require(matches == 1, "Other established clients share the runtime port")


class ObserverHTTP:
    """One same-socket POST, no reconnect, no proxy and no retry."""

    def __init__(
        self,
        profile: dict[str, Any],
        descriptor: dict[str, Any],
        binary: Path,
        *,
        approved_completion_wire_hashes: frozenset[str],
        runtime_environment: dict[str, Any] | None = None,
    ):
        self.profile, self.descriptor, self.binary = profile, descriptor, _canonical_file(binary)
        receipts.process_identity(profile, descriptor)
        require(
            type(approved_completion_wire_hashes) is frozenset
            and 1 <= len(approved_completion_wire_hashes) <= 110,
            "Missing exact completion allowlist",
        )
        require(
            (plan.uses_openmp(profile)) == (runtime_environment is not None),
            "Exact runtime environment proof required for this profile",
        )
        self.runtime_environment = runtime_environment
        self.approved = frozenset(plan._digest(h) for h in approved_completion_wire_hashes)
        self.consumed: set[str] = set()
        self.failed = False

    def _recheck_environment(self) -> str | None:
        if self.runtime_environment is None:
            return None
        own = self.runtime_environment
        actual = own["actual_profile_records"]
        witness = own["runtime_environment_witness"]
        digest = omp.recheck_live(
            actual["child_environment"],
            self.descriptor,
            witness,
            actual["loaded_dependencies"]["modules"],
            self.binary,
        )
        require(
            digest == self.descriptor["runtime_environment_witness_sha256"],
            "Live OpenMP environment witness changed",
        )
        return digest

    def request(
        self,
        route: str,
        wire: str,
        *,
        before_send: Callable[[dict[str, Any]], None] | None = None,
        final_guard: Callable[[], None] | None = None,
        deadline_seconds: float = MAX_SECONDS,
    ) -> tuple[str, dict[str, Any]]:
        require(
            not self.failed
            and sys.platform == "win32"
            and route in receipts.ROUTES
            and type(wire) is str
            and 0 < len(wire.encode()) <= native.MAX_WIRE_BYTES
            and 1 <= deadline_seconds <= MAX_SECONDS
            and wire == canonical_json(native._strict_json(wire)),
            "Collector transport is unavailable or request exceeds exact scope",
        )
        require(
            (route == "/v1/chat/completions") == (before_send is not None),
            "Native completion needs durable intent callback",
        )
        if route == "/v1/chat/completions":
            wire_digest = hashlib.sha256(wire.encode()).hexdigest()
            require(
                wire_digest in self.approved and wire_digest not in self.consumed,
                "Unapproved or repeated completion wire",
            )
            # Any attempt on this collector consumes the exact case; no replay.
            self.consumed.add(wire_digest)
        payload = wire.encode("utf-8")
        deadline = time.monotonic() + deadline_seconds
        d = self.descriptor
        self.failed = True  # any exception/uncertainty ends this collector, even pre-send
        with _process(d["pid"]) as (birth, image, alive):
            require(
                birth == d["creation_ticks"]
                and image == self.binary
                and _digest(image) == d["binary_sha256"]
                and alive(),
                "Observed owner incarnation changed",
            )
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(min(2, _remaining(deadline)))
                sock.bind(("127.0.0.1", 0))
                sock.connect(("127.0.0.1", PORT))
                client, server = sock.getsockname(), sock.getpeername()
                raw = _tcp_table()
                require(
                    client[0] == "127.0.0.1" and server == ("127.0.0.1", PORT) and alive(),
                    "Wrong loopback owner",
                )
                _exclusive_pid(raw, client, server, d["pid"])
                environment_digest = self._recheck_environment()
                witness = receipts.capture_socket_witness(
                    self.profile,
                    d,
                    raw,
                    client=list(client),
                    server=list(server),
                    route=route,
                    wire_json=wire,
                    connection_nonce=hashlib.sha256(uuid4().bytes).hexdigest(),
                    observed_at=_now(),
                    environment_witness_sha256=environment_digest,
                )
                if before_send is not None:
                    before_send(witness)
                if final_guard is not None:
                    final_guard()
                # Reconfirm exact same established socket after potentially slow durable/signature operation.
                _exclusive_pid(_tcp_table(), client, server, d["pid"])
                require(alive(), "Owner exited before request")
                require(
                    self._recheck_environment() == environment_digest,
                    "Runtime environment changed before send",
                )
                if environment_digest is not None:
                    _exclusive_pid(_tcp_table(), client, server, d["pid"])
                    require(alive(), "Owner exited after runtime environment recheck")
                sock.settimeout(_remaining(deadline))
                header = (
                    f"POST {route} HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nConnection: close\r\n"
                    f"Accept: application/json\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(payload)}\r\n\r\n"
                ).encode("ascii")
                sock.sendall(header + payload)
                response = http.client.HTTPResponse(
                    cast(
                        socket.socket,
                        _DeadlineSocket(sock, deadline, MAX_HTTP + _HEADER_OVERHEAD, lambda: False),
                    ),
                    method="POST",
                )
                try:
                    response.begin()
                    lengths = response.headers.get_all("Content-Length", [])
                    enc = response.headers.get_all("Transfer-Encoding", [])
                    require(
                        response.status == 200
                        and len(lengths) <= 1
                        and len(enc) <= 1
                        and not (lengths and enc)
                        and bool(lengths or enc)
                        and (not enc or enc[0].lower() == "chunked")
                        and response.getheader("Content-Encoding", "identity") == "identity"
                        and (response.length is None or 0 <= response.length <= MAX_HTTP),
                        "Unexpected native HTTP status or framing",
                    )
                    body = response.read(MAX_HTTP + 1)
                    require(
                        response.length in (None, 0) and 0 < len(body) <= MAX_HTTP and alive(),
                        "Incomplete native response or changed owner",
                    )
                    require(
                        self._recheck_environment() == environment_digest,
                        "Runtime environment changed during request",
                    )
                    _remaining(deadline)
                    raw_text = body.decode("utf-8", "strict")
                    native._strict_json(raw_text)
                finally:
                    response.close()
        self.failed = False
        return raw_text, witness


class TraceWindow:
    """Read only the bounded append-only native trace window from the dedicated observer-owned log."""

    def __init__(self, path: Path, expected_sha256: str):
        self.path = _canonical_file(path)
        self.stream = self.path.open("rb")
        self.identity = os.fstat(self.stream.fileno())
        try:
            require(
                os.path.samestat(self.path.stat(), self.identity)
                and _log_identity(self.path) == expected_sha256,
                "Opened native trace differs from signed identity",
            )
        except BaseException:
            self.stream.close()
            raise
        self.offset = 0

    def mark(self) -> None:
        require(os.path.samestat(self.path.stat(), self.identity), "Native log identity changed")
        self.stream.seek(0, os.SEEK_END)
        self.offset = self.stream.tell()

    def sampling_trace(self) -> str:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            require(
                os.path.samestat(self.path.stat(), self.identity), "Native log identity changed"
            )
            self.stream.seek(0, os.SEEK_END)
            size = self.stream.tell()
            require(
                self.offset <= size <= self.offset + MAX_LOG_DELTA,
                "Native trace window truncated or oversized",
            )
            self.stream.seek(self.offset)
            raw = self.stream.read(size - self.offset).decode("utf-8", "strict")
            lines = [line for line in raw.splitlines() if "sampler chain: " in line]
            require(len(lines) <= 1, "Multiple native sampler traces in the observation window")
            if lines and raw.endswith("\n"):
                # Retain only the actual measured chain, not ambient log prompt content.
                return lines[0]
            time.sleep(0.05)
        raise InvalidInputError("Native sampler trace was not independently observed")

    def close(self) -> None:
        self.stream.close()


def _aux(http: ObserverHTTP, route: str, request: dict[str, Any]) -> dict[str, Any]:
    wire = canonical_json(request)
    raw, witness = http.request(route, wire)
    return {"request_json": wire, "raw_response_json": raw, "socket": witness}


def collect_approved_plan(
    manifest: dict[str, Any],
    trust: dict[str, Any],
    attestation: object,
    owner_release: object,
    wires: object,
    proofs: object,
    *,
    binary: Path,
    gguf: Path,
    native_log: Path,
    output: Path,
    signer: Callable[[dict[str, Any]], object],
    windows_acl_reviewed: bool,
    resident_guard: Callable[[], None] | None = None,
    continuation_original: object = None,
    continuation_custody: object = None,
    continuation_custody_sha256: str | None = None,
) -> dict[str, Any]:
    """Explicit future formal collection entry point; cannot run from a provisional profile.

    The signer is the independently registered observer, not owner or a generated
    key. Output must be a new owner-private directory. Any error leaves evidence
    and aborts the whole run; a retry/reopen is never attempted.
    """
    release, d, startup = validate_public_plan(
        manifest, trust, attestation, owner_release, wires, proofs
    )
    publisher = plan.is_publisher_run(trust)
    from potbot.evaluation.home_publisher_resume import segment_range, validate_continuation

    start, end = segment_range(manifest)
    if start:
        require(
            type(continuation_custody_sha256) is str,
            "Missing exact independent continuation custody",
        )
        validate_continuation(
            manifest,
            list(wires),
            continuation_original,
            continuation_custody,
            continuation_custody_sha256,
        )
    else:
        require(
            continuation_original is None
            and continuation_custody is None
            and continuation_custody_sha256 is None,
            "Unexpected continuation evidence",
        )
    require(
        not publisher or resident_guard is not None,
        "Publisher run requires live resident resource guard",
    )
    p = manifest["profile"]["base_native_profile"]
    require(sys.platform == "win32", "Windows owner-bound collector only")
    require(
        _hash_file(gguf, p["model"]["gguf_bytes"]) == p["model"]["gguf_sha256"],
        "Observed GGUF bytes differ",
    )
    require(
        _digest(_canonical_file(binary)) == p["runtime"]["binary_sha256"],
        "Observed executable bytes differ",
    )
    artifact = _canonical_file(gguf)
    artifact_stat = artifact.stat()
    require(
        _log_identity(native_log)
        == proofs["native_owner_observation"]["native_log_identity_sha256"],
        "Native trace file identity differs from signed observer proof",
    )
    _private_directory(output, windows_acl_reviewed=windows_acl_reviewed)
    output.mkdir(mode=0o700, exist_ok=False)
    journal = receipts.DurableIntentJournal(
        output / "journal.jsonl", release["manifest_sha256"], release["release_sha256"], start=start
    )
    trace = TraceWindow(
        native_log, proofs["native_owner_observation"]["native_log_identity_sha256"]
    )
    http = ObserverHTTP(
        manifest["profile"],
        d,
        binary,
        approved_completion_wire_hashes=frozenset(
            row["wire_sha256"] for row in manifest["plan"][start:end]
        ),
        **(
            {"runtime_environment": proofs["native_owner_observation"]}
            if plan.uses_openmp(manifest["profile"])
            else {}
        ),
    )
    owner = receipts.process_identity(manifest["profile"], d)
    previous = native._utc(owner_release["statement"]["released_at"])
    seen: set[str] = set()
    hashes = []

    def signed(statement: dict[str, Any]) -> object:
        envelope = signer(statement)
        receipts._signed(envelope, trust["registered_observer_signer_sha256"], statement)
        return envelope

    try:
        for i, row in enumerate(wires[start:end], start=start):
            if resident_guard is not None:
                resident_guard()
            wire = row["wire_json"]
            req = native._strict_json(wire)
            template = _aux(
                http,
                "/apply-template",
                {"messages": req["messages"], "chat_template_kwargs": req["chat_template_kwargs"]},
            )
            prompt = native._strict_json(template["raw_response_json"])["prompt"]
            tokenized = _aux(http, "/tokenize", {"content": prompt, "add_special": False})
            tokens = native._strict_json(tokenized["raw_response_json"])["tokens"]
            pre = {
                "owner_process": d,
                "wire_json": wire,
                "rendered_prompt": prompt,
                "token_ids": tokens,
                "template_observation": template,
                "tokenize_observation": tokenized,
            }
            holder = {}

            def before(
                witness: dict[str, Any], i=i, wire=wire, pre=pre, previous=previous, holder=holder
            ) -> None:
                if resident_guard is not None:
                    resident_guard()
                actual = artifact.stat()
                require(
                    os.path.samestat(actual, artifact_stat)
                    and (actual.st_size, actual.st_mtime_ns, actual.st_ctime_ns)
                    == (
                        artifact_stat.st_size,
                        artifact_stat.st_mtime_ns,
                        artifact_stat.st_ctime_ns,
                    ),
                    "Observed GGUF artifact changed",
                )
                pre["completion_socket"] = witness
                stamp = _now()
                statement = receipts.dispatch_statement(
                    manifest,
                    release["release_sha256"],
                    owner,
                    i,
                    wire,
                    pre,
                    earliest=previous,
                    dispatch_at=stamp,
                    now=datetime.now(UTC),
                    seen_connections=set(seen),
                )
                envelope = signed(statement)
                # Durable exact raw preflight and signed intent, then fsync journal, before send.
                _publish(output / f"dispatch-{i:03}.json", {"pre": pre, "dispatch": envelope})
                journal.begin(statement)
                holder.update(statement=statement, envelope=envelope)
                trace.mark()

            if publisher:
                raw, completion = http.request(
                    "/v1/chat/completions",
                    wire,
                    before_send=before,
                    final_guard=resident_guard,
                    deadline_seconds=180,
                )
            else:
                raw, completion = http.request("/v1/chat/completions", wire, before_send=before)
            require(
                completion == pre["completion_socket"] and holder,
                "Native completion lost exact pre-send intent",
            )
            response = native._strict_json(raw)
            content, finish = native._response(raw, p, len(tokens))
            require(finish == "stop", "Completion is not settled stop")
            verbose = response["__verbose"]
            ids = verbose["tokens"]
            require(
                type(ids) is list
                and 2 <= len(ids) <= p["generation"]["max_output_tokens"]
                and all(type(v) is int and 0 <= v <= 2**31 - 1 for v in ids)
                and ids[-1] == native.PURE_EOS_ID
                and all(v not in native.PURE_EOG for v in ids[:-1]),
                "Actual native output token boundary invalid",
            )
            sampler_trace = trace.sampling_trace()
            full = _aux(http, "/detokenize", {"tokens": ids})
            body = _aux(http, "/detokenize", {"tokens": ids[:-1]})
            sample = {
                "schema": native.NATIVE_OBSERVATION_SCHEMA,
                "source": "independent_owner_bound_runtime",
                "sampler_chain": p["native_sampling"]["effective_chain"],
                "raw_settings_json": canonical_json(verbose["generation_settings"]),
                "native_trace": sampler_trace,
            }
            token_observation = {
                "schema": native.PURE_TOKEN_OBSERVATION,
                "source": "independent_owner_bound_runtime",
                "owner_identity_sha256": owner,
                "intent_id": holder["statement"]["intent_id"],
                "observed_gguf_sha256": p["model"]["gguf_sha256"],
                "observed_tokenizer_sha256": p["model"]["tokenizer_sha256"],
                "observed_runtime_sha256": content_hash(p["runtime"]),
                "observed_launch_descriptor": p["native_token_integrity"]["launch_descriptor"],
                "startup_tokenizer_trace": startup,
                "full_decode": {
                    "request_token_ids": ids,
                    "raw_response_json": full["raw_response_json"],
                },
                "body_decode": {
                    "request_token_ids": ids[:-1],
                    "raw_response_json": body["raw_response_json"],
                },
            }
            item = {
                **pre,
                "terminal_process": d,
                "raw_response": raw,
                "native_sampling_observation": sample,
                "native_token_observation": token_observation,
                "full_decode_socket": full["socket"],
                "body_decode_socket": body["socket"],
                "terminal_connection_nonce": completion["connection_nonce"],
                "dispatch": holder["envelope"],
                "terminal": {},
            }
            terminal_at = _now()
            ds, ts, _, _ = receipts.receipt_statements(
                manifest,
                release["release_sha256"],
                owner,
                i,
                wire,
                item,
                earliest=previous,
                dispatch_at=holder["statement"]["timestamp"],
                terminal_at=terminal_at,
                now=datetime.now(UTC),
                seen_connections=seen,
            )
            require(ds == holder["statement"], "Actual dispatch changed before terminal")
            item["terminal"] = signed(ts)
            # Preserve raw signed terminal before marking settled journal.
            _publish(output / f"attempt-{i:03}.json", item)
            journal.finish(ts)
            previous = native._utc(ts["timestamp"])
            hashes.append(
                content_hash({"dispatch": item["dispatch"], "terminal": item["terminal"]})
            )
        require(journal.complete, "Incomplete native journal")
        journal.close()
        events = [
            json.loads(line)
            for line in (output / "journal.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        statement = (
            receipts.segment_end_statement(
                manifest,
                release["release_sha256"],
                owner,
                events,
                hashes,
                start=start,
                end=end,
                completed_at=_now(),
            )
            if start
            else receipts.run_end_statement(
                manifest, release["release_sha256"], owner, events, hashes, completed_at=_now()
            )
        )
        end = signed(statement)
        _publish(output / "run-end.json", end)
        return {
            "manifest_sha256": release["manifest_sha256"],
            "settled": len(hashes),
            "run_end_sha256": content_hash(end),
            "offline_quality_verified": False,
            "live_routing_granted": False,
        }
    except BaseException as error:
        # No retry/replay; preserve already fsync'd intent and raw artifacts.
        # Future publisher partial stop is signed only for a verified matched
        # prefix with no extra intent files and no pending/poisoned journal.
        if publisher:
            try:
                settled = journal.settled_prefix
                if settled is not None and settled == start + len(hashes):
                    expected = {f"dispatch-{i:03}.json" for i in range(start, settled)}
                    observed = {p.name for p in output.glob("dispatch-*.json")}
                    attempts = {p.name for p in output.glob("attempt-*.json")}
                    if observed == expected and attempts == {
                        f"attempt-{i:03}.json" for i in range(start, settled)
                    }:
                        events = [
                            json.loads(line)
                            for line in (output / "journal.jsonl")
                            .read_text(encoding="utf-8")
                            .splitlines()
                        ]
                        partial = receipts.segment_end_statement(
                            manifest,
                            release["release_sha256"],
                            owner,
                            events,
                            hashes,
                            start=start,
                            end=settled,
                            completed_at=_now(),
                        )
                        _publish(output / "segment-stopped-signed.json", signed(partial))
            except Exception:
                # Any failed recovery proof remains uncertain; never mask original failure.
                pass
        try:
            _publish(
                output / "collection-stopped.json",
                {
                    "status": "blocked_or_uncertain",
                    "settled_receipts": len(hashes),
                    "failure_type": type(error).__name__,
                    "offline_quality_verified": False,
                    "live_routing_granted": False,
                },
            )
        except OSError:
            pass
        raise
    finally:
        journal.close()
        trace.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "manifest",
        "registered-trust",
        "observer-attestation",
        "owner-release",
        "wires",
        "runtime-proofs",
    ):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("binary", "gguf", "native-log", "observer-key", "output"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--reviewed-private-acl", action="store_true")
    parser.add_argument(
        "--collect-reviewed-release",
        action="store_true",
        help="Explicitly collect the exact signed release; default validates public bindings only",
    )
    args = parser.parse_args(argv)
    manifest, trust, attestation, owner_release, wires, proofs = [
        _json(getattr(args, n))
        for n in (
            "manifest",
            "registered_trust",
            "observer_attestation",
            "owner_release",
            "wires",
            "runtime_proofs",
        )
    ]
    require(not plan.is_publisher_run(trust), "Use dedicated publisher collector; not operator CLI")
    release, _, _ = validate_public_plan(manifest, trust, attestation, owner_release, wires, proofs)
    if not args.collect_reviewed_release:
        print(
            canonical_json(
                {"validated_public_release": release["release_sha256"], "dispatched": False}
            )
        )
        return 0
    require(
        all(
            getattr(args, n) is not None
            for n in ("binary", "gguf", "native_log", "observer_key", "output")
        ),
        "Explicit collection requires binary, GGUF, native log, registered observer key and new output path",
    )
    key = _load_key(args.observer_key, windows_acl_reviewed=args.reviewed_private_acl)
    descriptor = _key_descriptor(key)
    require(
        descriptor["signer_hash"] == trust["registered_observer_signer_sha256"],
        "Wrong registered observer key",
    )

    def sign(statement: dict[str, Any]) -> dict[str, Any]:
        return {
            "statement": statement,
            "proof": {
                "identity": descriptor,
                "signature": base64.b64encode(
                    key.sign(receipts.signing_message(statement).encode())
                ).decode(),
            },
        }

    result = collect_approved_plan(
        manifest,
        trust,
        attestation,
        owner_release,
        wires,
        proofs,
        binary=args.binary,
        gguf=args.gguf,
        native_log=args.native_log,
        output=args.output,
        signer=sign,
        windows_acl_reviewed=args.reviewed_private_acl,
    )
    print(canonical_json(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
