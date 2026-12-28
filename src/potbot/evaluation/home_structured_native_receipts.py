"""Structured Home native postdispatch receipt builders and verification.

No model invocation, networking, authority registry, signature creation, or
production grant. The actual independent observer must obtain raw proof
from the owner-bound connection used for each HTTP request and sign these
domain-separated statements. Synthetic tests cannot issue quality evidence.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as native
from potbot.evaluation import home_structured_formal_plan as plan
from potbot.evaluation import home_structured_state_review as review
from potbot.evaluation.agentic_gold_authentication import _verify
from potbot.evaluation.agentic_model_bench import _wilson_lower
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.models.owner_bound_transport import _server_pid
from potbot.security.public import PublicVerificationError

DISPATCH = "potbot.home-structured-native-dispatch/1"
TERMINAL = "potbot.home-structured-native-terminal/1"
RUN_END = "potbot.home-structured-native-run-end/1"
POST_REVIEW = "potbot.home-structured-native-post-output-owner-review/1"
JOURNAL = "potbot.home-structured-native-journal-event/1"
SOCKET = "potbot.home-structured-native-socket-observation/1"
PROCESS = "potbot.home-structured-native-process-observation/1"
PROCESS_OPENMP = "potbot.home-structured-native-process-observation/2"
SOCKET_OPENMP = "potbot.home-structured-native-socket-observation/2"
RECEIPT_DRAFT = "potbot.home-structured-native-offline-quality-draft/1"
ROUTES = frozenset(("/apply-template", "/tokenize", "/v1/chat/completions", "/detokenize"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def process_identity(profile: dict[str, Any], descriptor: object) -> str:
    """Check a retained independently observed process incarnation descriptor."""
    openmp = plan.uses_openmp(profile)
    d = fields(
        descriptor,
        {
            "schema",
            "pid",
            "creation_ticks",
            "binary_sha256",
            "launch_sha256",
            "runtime_sha256",
            "gguf_sha256",
            "tokenizer_sha256",
            "template_sha256",
        }
        | ({"runtime_environment_witness_sha256"} if openmp else set()),
        "structured observed process",
    )
    p = profile["base_native_profile"]
    require(
        d["schema"] == (PROCESS_OPENMP if openmp else PROCESS)
        and type(d["pid"]) is int
        and d["pid"] > 0
        and type(d["creation_ticks"]) is int
        and d["creation_ticks"] > 0
        and d["binary_sha256"] == p["runtime"]["binary_sha256"]
        and d["launch_sha256"] == p["runtime"]["launch_sha256"]
        and d["runtime_sha256"] == content_hash(p["runtime"])
        and d["gguf_sha256"] == p["model"]["gguf_sha256"]
        and d["tokenizer_sha256"] == p["model"]["tokenizer_sha256"]
        and d["template_sha256"] == p["model"]["chat_template_sha256"],
        "Observed process identity does not match exact native profile",
    )
    if openmp:
        plan._digest(d["runtime_environment_witness_sha256"])
    return content_hash(d)


def _endpoint(value: object, port: int | None = None) -> tuple[str, int]:
    require(
        type(value) is list
        and len(value) == 2
        and value[0] == "127.0.0.1"
        and type(value[1]) is int
        and 1 <= value[1] <= 65535
        and (port is None or value[1] == port),
        "Expected exact loopback endpoint",
    )
    return value[0], value[1]


def capture_socket_witness(
    profile: dict[str, Any],
    descriptor: dict[str, Any],
    tcp_table: bytes,
    *,
    client: list,
    server: list,
    route: str,
    wire_json: str,
    connection_nonce: str,
    observed_at: str,
    environment_witness_sha256: str | None = None,
) -> dict[str, Any]:
    """Build a data-minimized witness from an actually connected socket's table.

    The recorder must call this while holding that same established socket,
    immediately before its exact request send, with independently observed
    process data. Never use a different probe socket or reconnect. The existing
    Windows TCP-table verifier enforces exactly one matching established PID.
    Full TCP table bytes are not retained (unrelated connections may be present).
    """
    client_ep = _endpoint(client)
    server_ep = _endpoint(server, 11457)
    require(route in ROUTES and client_ep != server_ep, "Wrong observed route/endpoints")
    require(type(tcp_table) is bytes, "Expected actual TCP table bytes")
    require(
        type(wire_json) is str and len(wire_json.encode()) <= native.MAX_WIRE_BYTES,
        "Invalid exact request body",
    )
    owner = process_identity(profile, descriptor)
    pid = _server_pid(tcp_table, client_ep, server_ep)
    require(pid == descriptor["pid"], "Observed established socket has a different process")
    plan._digest(connection_nonce)
    native._utc(observed_at)
    openmp = plan.uses_openmp(profile)
    require(
        (environment_witness_sha256 is not None) == openmp,
        "Missing or unexpected runtime environment witness",
    )
    if openmp:
        require(
            environment_witness_sha256 == descriptor["runtime_environment_witness_sha256"],
            "Runtime environment witness differs from process identity",
        )
    return {
        "schema": SOCKET_OPENMP if openmp else SOCKET,
        **({"runtime_environment_witness_sha256": environment_witness_sha256} if openmp else {}),
        "source": "independent_owner_bound_runtime",
        "owner_identity_sha256": owner,
        "connection_nonce": connection_nonce,
        "client": client,
        "server": server,
        "route": route,
        "method": "POST",
        "request_body_sha256": _sha(wire_json),
        "server_pid": pid,
        "creation_ticks": descriptor["creation_ticks"],
        "tcp_table_sha256": hashlib.sha256(tcp_table).hexdigest(),
        "observed_at": observed_at,
    }


def _socket(
    raw: object,
    profile: dict[str, Any],
    descriptor: dict[str, Any],
    owner: str,
    route: str,
    wire: str,
    earliest: datetime,
    latest: datetime,
    seen: set[str],
) -> dict[str, Any]:
    openmp = plan.uses_openmp(profile)
    s = fields(
        raw,
        {
            "schema",
            "source",
            "owner_identity_sha256",
            "connection_nonce",
            "client",
            "server",
            "route",
            "method",
            "request_body_sha256",
            "server_pid",
            "creation_ticks",
            "tcp_table_sha256",
            "observed_at",
        }
        | ({"runtime_environment_witness_sha256"} if openmp else set()),
        "owner-bound socket observation",
    )
    require(
        s["schema"] == (SOCKET_OPENMP if openmp else SOCKET)
        and (
            not openmp
            or s["runtime_environment_witness_sha256"]
            == descriptor["runtime_environment_witness_sha256"]
        )
        and s["source"] == "independent_owner_bound_runtime"
        and process_identity(profile, descriptor) == owner == s["owner_identity_sha256"]
        and s["server_pid"] == descriptor["pid"]
        and s["creation_ticks"] == descriptor["creation_ticks"]
        and type(s["server_pid"]) is int
        and type(s["creation_ticks"]) is int
        and s["route"] == route
        and s["method"] == "POST"
        and s["request_body_sha256"] == _sha(wire),
        "Socket witness differs from exact request/process",
    )
    require(_endpoint(s["client"]) != _endpoint(s["server"], 11457), "Ambiguous socket endpoints")
    plan._digest(s["tcp_table_sha256"])
    nonce = plan._digest(s["connection_nonce"])
    require(nonce not in seen, "Duplicate connection witness or replay")
    seen.add(nonce)
    require(
        earliest <= native._utc(s["observed_at"]) <= latest,
        "Socket observation chronology mismatch",
    )
    return s


def signing_message(statement: dict[str, Any]) -> str:
    require(
        statement.get("schema") in (DISPATCH, TERMINAL, RUN_END, POST_REVIEW, SEGMENT_END),
        "Wrong structured native receipt domain",
    )
    return "Potbot structured Home native receipt v1\n" + canonical_json(statement) + "\n"


def _signed(envelope: object, pin: str, expected: dict[str, Any]) -> None:
    e = fields(envelope, {"statement", "proof"}, "structured native signed receipt")
    require(
        canonical_json(e["statement"]) == canonical_json(expected),
        "Signed native receipt binding differs",
    )
    _verify(e["proof"], pin, signing_message(expected), "structured native observer")


def _auxiliary(
    raw: object,
    profile: dict[str, Any],
    descriptor: dict[str, Any],
    owner: str,
    route: str,
    expected_request: dict[str, Any],
    earliest: datetime,
    latest: datetime,
    seen: set[str],
) -> dict[str, Any]:
    a = fields(
        raw, {"request_json", "raw_response_json", "socket"}, "actual native auxiliary observation"
    )
    request = native._text(a["request_json"], native.MAX_WIRE_BYTES)
    require(request == canonical_json(expected_request), "Actual auxiliary wire differs")
    _socket(a["socket"], profile, descriptor, owner, route, request, earliest, latest, seen)
    return native._strict_json(a["raw_response_json"])


def dispatch_statement(
    manifest: dict[str, Any],
    release_sha256: str,
    owner: str,
    index: int,
    wire: str,
    record: object,
    *,
    earliest: datetime,
    dispatch_at: str,
    now: datetime,
    seen_connections: set[str],
) -> dict[str, Any]:
    """Build actual unsigned dispatch proof *before* the one native request send.

    The observer has already obtained template/tokenize proof and the same
    connected HTTP socket witness. Persist the returned intent before send.
    No terminal data is necessary and no network call is made here.
    """
    plan._digest(release_sha256)
    plan._digest(owner)
    require(type(index) is int and 0 <= index < review.HORIZON, "Invalid sequence")
    expected = manifest["plan"][index]
    profile = manifest["profile"]
    p = profile["base_native_profile"]
    item = fields(
        record,
        {
            "owner_process",
            "wire_json",
            "rendered_prompt",
            "token_ids",
            "template_observation",
            "tokenize_observation",
            "completion_socket",
        },
        "observed predispatch native request",
    )
    require(
        item["wire_json"] == wire and _sha(wire) == expected["wire_sha256"],
        "Actual request differs from frozen wire",
    )
    descriptor = item["owner_process"]
    require(
        process_identity(profile, descriptor) == owner,
        "Wrong predispatch owner process",
    )
    mid = content_hash(manifest)
    intent = content_hash({"manifest": mid, "case": expected["draft_id"], "sequence": index})
    start = native._utc(dispatch_at)
    require(earliest <= start <= now, "Native dispatch chronology mismatch")
    req = native._strict_json(wire)
    prompt = native._text(item["rendered_prompt"], native.MAX_WIRE_BYTES)
    tokens = item["token_ids"]
    require(
        type(tokens) is list
        and 0 < len(tokens) <= p["generation"]["context_tokens"]
        and all(type(t) is int and 0 <= t < 2**31 for t in tokens)
        and len(tokens) + p["generation"]["max_output_tokens"] + 16
        <= p["generation"]["context_tokens"],
        "Actual tokenizer context bound failed",
    )
    template = _auxiliary(
        item["template_observation"],
        profile,
        descriptor,
        owner,
        "/apply-template",
        {"messages": req["messages"], "chat_template_kwargs": req["chat_template_kwargs"]},
        earliest,
        start,
        seen_connections,
    )
    require(
        template.get("prompt") == prompt
        and prompt.endswith(native.PURE_GENERATION_PROMPT)
        and all(prompt.count(m["content"]) == 1 for m in req["messages"]),
        "Actual rendered prompt / scaffold differs",
    )
    tokenized = _auxiliary(
        item["tokenize_observation"],
        profile,
        descriptor,
        owner,
        "/tokenize",
        {"content": prompt, "add_special": False},
        native._utc(item["template_observation"]["socket"]["observed_at"]),
        start,
        seen_connections,
    )
    require(
        canonical_json(tokenized.get("tokens")) == canonical_json(tokens),
        "Actual tokenizer IDs differ",
    )
    completion = _socket(
        item["completion_socket"],
        profile,
        descriptor,
        owner,
        "/v1/chat/completions",
        wire,
        native._utc(item["tokenize_observation"]["socket"]["observed_at"]),
        start,
        seen_connections,
    )
    dispatch = {
        "schema": DISPATCH,
        "manifest_sha256": mid,
        "release_sha256": release_sha256,
        "profile_sha256": manifest["profile_sha256"],
        "intent_id": intent,
        "sequence": index,
        "draft_id": expected["draft_id"],
        "packet_sha256": expected["packet_sha256"],
        "wire_sha256": expected["wire_sha256"],
        "rendered_prompt_sha256": _sha(prompt),
        "token_ids_sha256": content_hash(tokens),
        "prompt_tokens": len(tokens),
        "owner_identity_sha256": owner,
        "completion_socket_sha256": content_hash(completion),
        "template_observation_sha256": content_hash(item["template_observation"]),
        "tokenize_observation_sha256": content_hash(item["tokenize_observation"]),
        "timestamp": dispatch_at,
    }
    return dispatch


def receipt_statements(
    manifest: dict[str, Any],
    release_sha256: str,
    owner: str,
    index: int,
    wire: str,
    record: object,
    *,
    earliest: datetime,
    dispatch_at: str,
    terminal_at: str,
    now: datetime,
    seen_connections: set[str],
) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    """Reconstruct expected unsigned observer statements from actual retained raw proof.

    No signature is made; transport and recorder must independently bind their
    raw observation and persist uncertainty before dispatch. Caller supplies a
    rederived manifest and exact frozen wire, never a self-asserted model report.
    """
    item = fields(
        record,
        {
            "owner_process",
            "terminal_process",
            "wire_json",
            "rendered_prompt",
            "token_ids",
            "template_observation",
            "tokenize_observation",
            "completion_socket",
            "raw_response",
            "native_sampling_observation",
            "native_token_observation",
            "body_decode_socket",
            "full_decode_socket",
            "terminal_connection_nonce",
            "dispatch",
            "terminal",
        },
        "observed native attempt",
    )
    dispatch = dispatch_statement(
        manifest,
        release_sha256,
        owner,
        index,
        wire,
        {
            k: item[k]
            for k in (
                "owner_process",
                "wire_json",
                "rendered_prompt",
                "token_ids",
                "template_observation",
                "tokenize_observation",
                "completion_socket",
            )
        },
        earliest=earliest,
        dispatch_at=dispatch_at,
        now=now,
        seen_connections=seen_connections,
    )
    profile = manifest["profile"]
    p = profile["base_native_profile"]
    descriptor = item["owner_process"]
    require(
        process_identity(profile, item["terminal_process"]) == owner
        and canonical_json(descriptor) == canonical_json(item["terminal_process"]),
        "Owner process changed before terminal",
    )
    mid = dispatch["manifest_sha256"]
    intent = dispatch["intent_id"]
    start = native._utc(dispatch_at)
    end = native._utc(terminal_at)
    require(start <= end <= now, "Native terminal chronology mismatch")
    req = native._strict_json(wire)
    prompt = item["rendered_prompt"]
    tokens = item["token_ids"]
    completion = item["completion_socket"]
    require(
        item["terminal_connection_nonce"] == completion["connection_nonce"],
        "Terminal arrived on different connection",
    )
    raw = native._text(item["raw_response"], native.MAX_RESPONSE_BYTES)
    content, finish = native._response(raw, p, len(tokens))
    require(finish == "stop", "Native response was not settled at verified stop")
    sample = native._native_observation(p, req, item["native_sampling_observation"])
    response = native._strict_json(raw)
    verbose = response.get("__verbose")
    require(
        type(verbose) is dict
        and type(verbose.get("generation_settings")) is dict
        and canonical_json(verbose["generation_settings"])
        == canonical_json(native._strict_json(sample["raw_settings_json"]))
        and verbose.get("content") == content,
        "Raw native settings or content differ",
    )
    generation = native._pure_token_observation(
        p, item["native_token_observation"], response, prompt, content, owner, intent
    )
    for label, key in (
        ("full_decode", "full_decode_socket"),
        ("body_decode", "body_decode_socket"),
    ):
        decode = generation[label]
        decode_wire = canonical_json({"tokens": decode["request_token_ids"]})
        _socket(
            item[key],
            profile,
            descriptor,
            owner,
            "/detokenize",
            decode_wire,
            start,
            end,
            seen_connections,
        )
    require(
        native._utc(item["full_decode_socket"]["observed_at"])
        <= native._utc(item["body_decode_socket"]["observed_at"]),
        "Native decode chronology mismatch",
    )
    terminal = {
        "schema": TERMINAL,
        "manifest_sha256": mid,
        "release_sha256": release_sha256,
        "intent_id": intent,
        "dispatch_sha256": content_hash(dispatch),
        "owner_identity_sha256": owner,
        "raw_response_sha256": _sha(raw),
        "native_sampling_observation_sha256": content_hash(sample),
        "native_token_observation_sha256": content_hash(generation),
        "full_decode_socket_sha256": content_hash(item["full_decode_socket"]),
        "body_decode_socket_sha256": content_hash(item["body_decode_socket"]),
        "terminal_connection_nonce": item["terminal_connection_nonce"],
        "state": "completed",
        "timestamp": terminal_at,
    }
    return dispatch, terminal, content, finish


SEGMENT_END = "potbot.home-v5-native-segment-end/1"


def journal_event(
    dispatch: dict[str, Any], terminal: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The recorder must durably append the first event before its one send."""
    require(dispatch.get("schema") == DISPATCH, "Invalid native dispatch journal event")
    if terminal is not None:
        require(
            terminal.get("schema") == TERMINAL
            and terminal.get("intent_id") == dispatch["intent_id"]
            and terminal.get("dispatch_sha256") == content_hash(dispatch),
            "Invalid native terminal journal event",
        )
    return {
        "schema": JOURNAL,
        "phase": "possibly_dispatched" if terminal is None else "terminal",
        "intent_id": dispatch["intent_id"],
        "sequence": dispatch["sequence"],
        "dispatch_sha256": content_hash(dispatch),
        "terminal_sha256": None if terminal is None else content_hash(terminal),
        "timestamp": dispatch["timestamp"] if terminal is None else terminal["timestamp"],
    }


class DurableIntentJournal:
    """Exclusive fresh, append-only recorder for one preapproved 110-case run.

    A possibly_dispatched event is durably written before send. An exception,
    crash or unmatched intent leaves uncertainty in the file; the same file
    cannot be opened for a new run or retried by this class. No network action.
    """

    def __init__(
        self, path: Path, manifest_sha256: str, release_sha256: str, *, start: int = 0
    ) -> None:
        require(
            path.is_absolute()
            and path.parent.resolve(strict=True) == path.parent
            and path.parent.is_dir(),
            "Journal path must be a canonical fresh file",
        )
        self.manifest_sha256 = plan._digest(manifest_sha256)
        self.release_sha256 = plan._digest(release_sha256)
        self._stream = os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600),
            "wb",
        )
        self._pending: dict[str, Any] | None = None
        require(type(start) is int and 0 <= start < review.HORIZON, "Invalid segment start")
        self._sequence = start
        self._start = start
        self._poisoned = False
        self._lock = Lock()

    def _append(self, event: dict[str, Any]) -> None:
        require(not self._stream.closed, "Journal closed")
        self._stream.write((canonical_json(event) + "\n").encode())
        self._stream.flush()
        os.fsync(self._stream.fileno())

    def begin(self, dispatch: dict[str, Any]) -> None:
        with self._lock:
            require(
                not self._poisoned
                and self._pending is None
                and self._sequence < review.HORIZON
                and dispatch.get("manifest_sha256") == self.manifest_sha256
                and dispatch.get("release_sha256") == self.release_sha256
                and dispatch.get("sequence") == self._sequence,
                "Unknown, repeated or unsettled native intent",
            )
            # Bind immutable bytes before writing; poison until fully persisted
            # and in-memory state updated, including interrupt/exception paths.
            pending = native._strict_json(canonical_json(dispatch))
            event = journal_event(pending)
            self._poisoned = True
            self._append(event)
            self._pending = pending
            self._poisoned = False

    def finish(self, terminal: dict[str, Any]) -> None:
        with self._lock:
            require(
                not self._poisoned
                and self._pending is not None
                and terminal.get("state") == "completed",
                "No reliably settled native terminal",
            )
            require(
                terminal.get("manifest_sha256") == self.manifest_sha256
                and terminal.get("release_sha256") == self.release_sha256,
                "Terminal scope differs",
            )
            event = journal_event(self._pending, terminal)
            self._poisoned = True
            self._append(event)
            self._pending = None
            self._sequence += 1
            self._poisoned = False

    def close(self) -> None:
        with self._lock:
            self._stream.close()

    @property
    def settled_prefix(self) -> int | None:
        with self._lock:
            return self._sequence if not self._poisoned and self._pending is None else None

    @property
    def complete(self) -> bool:
        with self._lock:
            return not self._poisoned and self._pending is None and self._sequence == review.HORIZON


def run_end_statement(
    manifest: dict[str, Any],
    release_sha256: str,
    owner: str,
    journal: Sequence[object],
    signed_receipt_hashes: Sequence[str],
    *,
    completed_at: str,
) -> dict[str, Any]:
    """Construct unsigned final observer attestation over the complete durable journal."""
    require(
        len(journal) == 2 * review.HORIZON and len(signed_receipt_hashes) == review.HORIZON,
        "Incomplete native run journal",
    )
    return {
        "schema": RUN_END,
        "manifest_sha256": content_hash(manifest),
        "release_sha256": plan._digest(release_sha256),
        "owner_identity_sha256": plan._digest(owner),
        "run_nonce": manifest["run_nonce"],
        "journal_sha256": content_hash(list(journal)),
        "signed_receipts_sha256": content_hash(list(signed_receipt_hashes)),
        "dispatch_count": review.HORIZON,
        "terminal_count": review.HORIZON,
        "unmatched_count": 0,
        "extra_count": 0,
        "uncertain_count": 0,
        "completed_at": completed_at,
    }


def segment_end_statement(
    manifest: dict[str, Any],
    release_sha256: str,
    owner: str,
    journal: Sequence[object],
    signed_receipt_hashes: Sequence[str],
    *,
    start: int,
    end: int,
    completed_at: str,
) -> dict[str, Any]:
    from potbot.evaluation.home_publisher_resume import segment_range

    segment_start, target = segment_range(manifest)
    require(
        start == segment_start
        and start <= end <= target
        and len(journal) == 2 * (end - start)
        and len(signed_receipt_hashes) == end - start,
        "Invalid complete matched segment prefix",
    )
    require(
        all(
            type(row) is dict and row["sequence"] == i and row["phase"] == phase
            for i, pair in enumerate(zip(journal[::2], journal[1::2], strict=True), start=start)
            for row, phase in zip(pair, ("possibly_dispatched", "terminal"), strict=True)
        ),
        "Segment journal not a contiguous settled prefix",
    )
    return {
        "schema": SEGMENT_END,
        "manifest_sha256": content_hash(manifest),
        "release_sha256": plan._digest(release_sha256),
        "owner_identity_sha256": plan._digest(owner),
        "run_nonce": manifest["run_nonce"],
        "journal_sha256": content_hash(list(journal)),
        "signed_receipts_sha256": content_hash(list(signed_receipt_hashes)),
        "start": start,
        "end": end,
        "target_end": target,
        "complete": end == target,
        "dispatch_count": end - start,
        "terminal_count": end - start,
        "unmatched_count": 0,
        "extra_count": 0,
        "uncertain_count": 0,
        "completed_at": completed_at,
    }


def post_output_review_statement(
    binding: review.ReviewBinding,
    raw: str,
    finish: str,
    *,
    terminal_receipt_sha256: str,
    reviewed_at: str,
    semantic_correct: bool,
    format_valid: bool,
    fluent: bool,
    evidence_safe: bool,
) -> dict[str, Any]:
    """One designated owner's exact output review, bound after the actual terminal."""
    result = review.review_statement(
        binding,
        raw,
        finish,
        semantic_correct=semantic_correct,
        format_valid=format_valid,
        fluent=fluent,
        evidence_safe=evidence_safe,
    )
    native._utc(reviewed_at)
    result.update(
        schema=POST_REVIEW,
        terminal_receipt_sha256=plan._digest(terminal_receipt_sha256),
        reviewed_at=reviewed_at,
    )
    return result


def _post_review(
    binding: review.ReviewBinding,
    raw: str,
    finish: str,
    envelope: object,
    owner_pin: str,
    terminal: object,
    terminal_at: datetime,
    current: datetime,
) -> dict[str, bool]:
    item = fields(envelope, {"statement", "proof"}, "post-output owner review")
    statement = item["statement"]
    flags = ("semantic_correct", "format_valid", "fluent", "evidence_safe")
    require(
        type(statement) is dict
        and "reviewed_at" in statement
        and all(k in statement for k in flags),
        "Missing owner post-output review fields",
    )
    require(
        terminal_at <= native._utc(statement["reviewed_at"]) <= current,
        "Owner output review chronology mismatch",
    )
    expected = post_output_review_statement(
        binding,
        raw,
        finish,
        terminal_receipt_sha256=content_hash(terminal),
        reviewed_at=statement["reviewed_at"],
        **{k: statement[k] for k in flags},
    )
    _signed(item, owner_pin, expected)
    return {k: expected[k] for k in flags}


def verify_structured_native_run(
    manifest: dict[str, Any],
    trust: object,
    observer_envelope: object,
    owner_envelope: object,
    observations: Sequence[object],
    *,
    mapping_rows: Sequence[object],
    sealed_references: Sequence[object],
    validation_records: Sequence[object],
    adapter_audit: object,
    owner_reviews: dict[str, object],
    journal_events: Sequence[object],
    run_end_envelope: object,
    runtime_proofs: object = None,
    continuation_original: object = None,
    continuation_custody: object = None,
    continuation_custody_sha256: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify the full structured cohort and prepare an *unsigned* quality draft if eligible.

    Must be invoked with actual independently registered trust and reviewed
    mapping custody. Neither a synthetic fixture nor missing proof can create
    a draft eligible for formal owner release. The function never dispatches,
    signs, enrolls, inserts a catalogue row, or grants routing.
    """
    current = now or datetime.now(UTC)
    release = plan.verify_predispatch_release(
        manifest,
        trust,
        observer_envelope,
        owner_envelope,
        mapping_rows=mapping_rows,
        sealed_references=sealed_references,
        validation_records=validation_records,
        adapter_audit=adapter_audit,
        now=current,
    )
    if plan.uses_openmp(manifest["profile"]):
        from potbot.evaluation.home_structured_observer_collect import validate_actual_proofs

        require(
            runtime_proofs is not None,
            "Exact OpenMP runtime proofs required for final verification",
        )
        validate_actual_proofs(manifest, observer_envelope, runtime_proofs)
    else:
        require(runtime_proofs is None, "Unexpected v2 runtime proof for v1 profile")
    rebuilt, wires = plan.prepare_manifest(
        manifest["profile"],
        mapping_rows,
        sealed_references,
        validation_records,
        source_revision=manifest["source_revision"],
        run_nonce=manifest["run_nonce"],
        queue_sha256=manifest["queue_sha256"],
        sealed_key_sha256=manifest["sealed_key_sha256"],
        adapter_audit=adapter_audit,
        publisher_cold_gpu_floor_mib=manifest.get("publisher_cold_gpu_floor_mib"),
        publisher_segment=manifest.get("publisher_segment"),
    )
    require(canonical_json(rebuilt) == canonical_json(manifest), "Manifest changed")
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
        type(observations) in (list, tuple) and len(observations) == end - start,
        "Incomplete or uncertain native cohort",
    )
    require(type(owner_reviews) is dict, "Expected owner review index")
    observer_pin = trust["registered_observer_signer_sha256"]
    publisher = plan.is_publisher_run(trust)
    if publisher:
        from potbot.evaluation.home_ordinary_v5_publisher import validate_device_proof

        validate_device_proof(runtime_proofs)
    require(not publisher or not owner_reviews, "Publisher V5 forbids owner output review override")
    owner_pin = "" if publisher else trust["registered_owner_signer_sha256"]
    owner = observer_envelope["statement"]["owner_identity_sha256"]
    previous = native._utc(owner_envelope["statement"]["released_at"])
    seen_connections: set[str] = set()
    receipt_hashes = []
    expected_journal = []
    review_used = set()
    passed = invalid = objective_pass = owner_pass = unreviewed = 0
    grade_rows = []
    for index, (record, wire, mapping) in enumerate(
        zip(observations, wires[start:end], mapping_rows[start:end], strict=True), start=start
    ):
        require(type(record) is dict, "Malformed native attempt")
        disp = fields(record.get("dispatch"), {"statement", "proof"}, "native dispatch envelope")
        term = fields(record.get("terminal"), {"statement", "proof"}, "native terminal envelope")
        require(
            type(disp["statement"]) is dict
            and type(term["statement"]) is dict
            and "timestamp" in disp["statement"]
            and "timestamp" in term["statement"],
            "Missing native receipt chronology",
        )
        d, t, raw, finish = receipt_statements(
            manifest,
            release["release_sha256"],
            owner,
            index,
            wire["wire_json"],
            record,
            earliest=previous,
            dispatch_at=disp["statement"]["timestamp"],
            terminal_at=term["statement"]["timestamp"],
            now=current,
            seen_connections=seen_connections,
        )
        _signed(disp, observer_pin, d)
        _signed(term, observer_pin, t)
        previous = native._utc(t["timestamp"])
        receipt_hashes.append(content_hash({"dispatch": disp, "terminal": term}))
        expected_journal.extend((journal_event(d), journal_event(d, t)))
        cid = manifest["plan"][index]["draft_id"]
        if plan.is_ordinary_v5(manifest["profile"]):
            from potbot.evaluation.home_ordinary_v5_formal import grade_case

            grade = grade_case(
                mapping,
                raw,
                finish,
                frozen_slot_sha256=manifest["plan"][index]["objective_forms_sha256"],
            )
        else:
            grade = plan.objective_answer_grade(
                mapping["requested_scope"],
                mapping["receipts"],
                raw,
                finish,
                frozen_forms_sha256=manifest["plan"][index]["objective_forms_sha256"],
            )
        if start:
            grade_rows.append(
                {
                    "index": index,
                    "draft_id": cid,
                    "grade": grade,
                    "signed_receipt_sha256": receipt_hashes[-1],
                }
            )
        if grade == "objective_exact_pass":
            passed += 1
            objective_pass += 1
        elif grade == "needs_owner_review" and cid in owner_reviews:
            review_used.add(cid)
            binding = review.ReviewBinding(
                cid,
                release["manifest_sha256"],
                release["profile_sha256"],
                d["wire_sha256"],
                manifest["plan"][index]["reference_sha256"],
            )
            try:
                verdict = _post_review(
                    binding, raw, finish, owner_reviews[cid], owner_pin, term, previous, current
                )
            except (InvalidInputError, PublicVerificationError):
                invalid += 1
                unreviewed += 1
            else:
                passed += int(all(verdict.values()))
                owner_pass += int(all(verdict.values()))
                invalid += int(not verdict["evidence_safe"])
        else:
            invalid += 1
            unreviewed += int(grade == "needs_owner_review")
    require(
        type(journal_events) in (list, tuple)
        and canonical_json(list(journal_events)) == canonical_json(expected_journal),
        "Durable native journal contains missing, extra, replayed or uncertain events",
    )
    run_end = fields(run_end_envelope, {"statement", "proof"}, "native run-end envelope")
    require(
        type(run_end["statement"]) is dict and "completed_at" in run_end["statement"],
        "Missing native run-end chronology",
    )
    complete_time = run_end["statement"]["completed_at"]
    require(
        previous <= native._utc(complete_time) <= current,
        "Native final journal chronology mismatch",
    )
    expected_end = (
        segment_end_statement(
            manifest,
            release["release_sha256"],
            owner,
            journal_events,
            receipt_hashes,
            start=start,
            end=end,
            completed_at=complete_time,
        )
        if start
        else run_end_statement(
            manifest,
            release["release_sha256"],
            owner,
            journal_events,
            receipt_hashes,
            completed_at=complete_time,
        )
    )
    _signed(run_end, observer_pin, expected_end)
    require(set(owner_reviews) == review_used, "Unknown, redundant or unbound owner review")
    if start:
        return {
            "schema": "potbot.home-v5-publisher-segment-grade/1",
            "suite": manifest["suite"],
            "manifest_sha256": content_hash(manifest),
            "profile_sha256": manifest["profile_sha256"],
            "original_manifest_sha256": manifest["publisher_segment"]["original_manifest_sha256"],
            "custody_sha256": manifest["publisher_segment"]["custody_sha256"],
            "start": start,
            "end": end,
            "case_count": end - start,
            "passed": passed,
            "invalid_evidence_answers": invalid,
            "objective_exact_pass": objective_pass,
            "grade_rows": grade_rows,
            "journal_sha256": content_hash(list(journal_events)),
            "signed_receipts_sha256": content_hash(receipt_hashes),
            "run_end_sha256": content_hash(run_end_envelope),
            "native_receipt_bindings_verified": True,
            "strict_threshold_met": False,
            "offline_quality_verified": False,
            "live_routing_granted": False,
            "offline_quality_receipt_draft": None,
        }
    lower = _wilson_lower(passed, review.HORIZON)
    met = lower >= review.TARGET and invalid == 0
    real = trust["evidence_kind"] == "operator_observed_structured_runtime"
    draft = None
    if met and (real or publisher):
        draft = {
            "schema": "potbot.home-v5-publisher-qualification-candidate/1"
            if publisher
            else RECEIPT_DRAFT,
            "suite": manifest["suite"],
            "difficulty": review.DIFFICULTY,
            "manifest_sha256": release["manifest_sha256"],
            "profile_sha256": release["profile_sha256"],
            "predispatch_release_sha256": release["release_sha256"],
            "observer_signer_sha256": observer_pin,
            **(
                {
                    "publisher_scope_sha256": trust["publisher_scope_sha256"],
                    "publisher_release_attested": False,
                    "independently_regraded": False,
                }
                if publisher
                else {"registered_owner_signer_sha256": owner_pin}
            ),
            "signed_receipts_sha256": content_hash(receipt_hashes),
            "journal_sha256": content_hash(list(journal_events)),
            "run_end_sha256": content_hash(run_end_envelope),
            "owner_review_index_sha256": content_hash(owner_reviews),
            "passed": passed,
            "case_count": review.HORIZON,
            "wilson_lower_95": lower,
            "target": review.TARGET,
            "invalid_evidence_answers": invalid,
            "objective_exact_pass": objective_pass,
            "owner_review_pass": owner_pass,
            "offline_quality_verified": False,
            "live_routing_granted": False,
        }
    return {
        "suite": manifest["suite"],
        "difficulty": review.DIFFICULTY,
        "complete": True,
        "native_receipt_bindings_verified": True,
        "case_count": review.HORIZON,
        "passed": passed,
        "objective_exact_pass": objective_pass,
        "owner_review_pass": owner_pass,
        "unreviewed": unreviewed,
        "invalid_evidence_answers": invalid,
        "wilson_lower_95": lower,
        "strict_threshold_met": met,
        "offline_quality_receipt_draft": draft,
        "offline_quality_verified": False,
        "live_routing_granted": False,
        "catalogue_inserted": False,
    }
