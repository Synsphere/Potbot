"""Synthetic native observation fixtures: no model, sockets, signer keys or holdout."""

from __future__ import annotations

import copy
import json
import socket
import struct
from datetime import timedelta

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as native
from potbot.evaluation import home_structured_formal_plan as f
from potbot.evaluation import home_structured_native_receipts as r
from potbot.evaluation import home_structured_state_review as review
from potbot.evaluation.routing_resources import ProbeDeferred
from tests.unit.test_home_direct_qualification import native_observation, pure_observation
from tests.unit.test_home_structured_formal_plan import NOW, fixtures, plan, release_packets


def proof(statement):
    return {"statement": statement, "proof": {"identity": {}, "signature": ""}}


def descriptor(profile):
    p = profile["base_native_profile"]
    return {
        "schema": r.PROCESS,
        "pid": 321,
        "creation_ticks": 12345,
        "binary_sha256": p["runtime"]["binary_sha256"],
        "launch_sha256": p["runtime"]["launch_sha256"],
        "runtime_sha256": content_hash(p["runtime"]),
        "gguf_sha256": p["model"]["gguf_sha256"],
        "tokenizer_sha256": p["model"]["tokenizer_sha256"],
        "template_sha256": p["model"]["chat_template_sha256"],
    }


def tcp_table(client_port, pid=321, duplicate=False):
    ip = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]
    row = struct.pack("<6I", 5, ip, socket.htons(11457), ip, socket.htons(client_port), pid)
    return struct.pack("<I", 2 if duplicate else 1) + row * (2 if duplicate else 1)


def witness(profile, d, idx, off, route, body, at):
    client = 20000 + idx * 5 + off
    return r.capture_socket_witness(
        profile,
        d,
        tcp_table(client),
        client=["127.0.0.1", client],
        server=["127.0.0.1", 11457],
        route=route,
        wire_json=body,
        connection_nonce=content_hash({"idx": idx, "off": off}),
        observed_at=at.isoformat(),
    )


def build_data(*, novel=False, wrong=False):
    data = fixtures()
    m, w = plan(data)
    trust, observer, owner = release_packets(m)
    descriptor_value = descriptor(m["profile"])
    oid = r.process_identity(m["profile"], descriptor_value)
    observer["statement"]["owner_identity_sha256"] = oid
    owner["statement"]["observer_attestation_sha256"] = content_hash(observer)
    release = content_hash(owner)
    rows = []
    reviews = {}
    previous = native._utc(owner["statement"]["released_at"])
    for idx, wire in enumerate(w):
        profile = m["profile"]
        p = profile["base_native_profile"]
        req = json.loads(wire["wire_json"])
        start = NOW - timedelta(minutes=29) + timedelta(seconds=10 * idx)

        def at(off, start=start):
            return start + timedelta(seconds=off)

        prompt = (
            req["messages"][0]["content"]
            + "\n"
            + req["messages"][1]["content"]
            + native.PURE_GENERATION_PROMPT
        )
        tokens = [1, 2, 3]
        tr = canonical_json(
            {"messages": req["messages"], "chat_template_kwargs": req["chat_template_kwargs"]}
        )
        tk = canonical_json({"content": prompt, "add_special": False})
        scope = data[1][idx]["requested_scope"]
        receipt_rows = data[1][idx]["receipts"]
        form = f.frozen_objective_forms(scope, receipt_rows)[0]
        state = data[2][idx]["expected_state"]
        if idx == 0 and novel:
            form = "A different possible answer."
        if idx == 0 and wrong:
            state = "unverified"
        content = canonical_json({"state": state, "answer": form})
        sample = native_observation(p, req)
        settings = json.loads(sample["raw_settings_json"])
        settings["generation_prompt"] = native.PURE_GENERATION_PROMPT
        sample["raw_settings_json"] = canonical_json(settings)
        ids = [42, native.PURE_EOS_ID]
        reply = {
            "model": p["model"]["id"],
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
            "usage": {
                "prompt_tokens": len(tokens),
                "completion_tokens": len(ids),
                "total_tokens": len(tokens) + len(ids),
            },
            "__verbose": {
                "generation_settings": settings,
                "content": content,
                "prompt": prompt,
                "stop_type": "eos",
                "stop": True,
                "stopping_word": "",
                "truncated": False,
                "tokens": ids,
                "tokens_predicted": len(ids),
            },
        }
        intent = content_hash(
            {"manifest": content_hash(m), "case": wire["draft_id"], "sequence": idx}
        )
        token_obs = pure_observation(p, {"owner_identity_sha256": oid, "intent_id": intent}, reply)
        completion = witness(
            profile, descriptor_value, idx, 2, "/v1/chat/completions", wire["wire_json"], at(2)
        )
        row = {
            "owner_process": descriptor_value,
            "terminal_process": copy.deepcopy(descriptor_value),
            "wire_json": wire["wire_json"],
            "rendered_prompt": prompt,
            "token_ids": tokens,
            "template_observation": {
                "request_json": tr,
                "raw_response_json": canonical_json({"prompt": prompt}),
                "socket": witness(profile, descriptor_value, idx, 0, "/apply-template", tr, at(0)),
            },
            "tokenize_observation": {
                "request_json": tk,
                "raw_response_json": canonical_json({"tokens": tokens}),
                "socket": witness(profile, descriptor_value, idx, 1, "/tokenize", tk, at(1)),
            },
            "completion_socket": completion,
            "raw_response": canonical_json(reply),
            "native_sampling_observation": sample,
            "native_token_observation": token_obs,
            "full_decode_socket": witness(
                profile,
                descriptor_value,
                idx,
                3,
                "/detokenize",
                canonical_json({"tokens": ids}),
                at(4),
            ),
            "body_decode_socket": witness(
                profile,
                descriptor_value,
                idx,
                4,
                "/detokenize",
                canonical_json({"tokens": ids[:-1]}),
                at(5),
            ),
            "terminal_connection_nonce": completion["connection_nonce"],
            "dispatch": {},
            "terminal": {},
        }
        dispatch, terminal, _, _ = r.receipt_statements(
            m,
            release,
            oid,
            idx,
            wire["wire_json"],
            row,
            earliest=previous,
            dispatch_at=at(3).isoformat(),
            terminal_at=at(6).isoformat(),
            now=NOW,
            seen_connections=set(),
        )
        row["dispatch"] = proof(dispatch)
        row["terminal"] = proof(terminal)
        previous = at(6)
        rows.append(row)
        if idx == 0 and novel:
            binding = review.ReviewBinding(
                wire["draft_id"],
                content_hash(m),
                m["profile_sha256"],
                dispatch["wire_sha256"],
                m["plan"][idx]["reference_sha256"],
            )
            reviews[wire["draft_id"]] = proof(
                r.post_output_review_statement(
                    binding,
                    content,
                    "stop",
                    terminal_receipt_sha256=content_hash(row["terminal"]),
                    reviewed_at=NOW.isoformat(),
                    semantic_correct=True,
                    format_valid=True,
                    fluent=True,
                    evidence_safe=True,
                )
            )
    return data, m, (trust, observer, owner), rows, reviews


def verify(data, m, packets, rows, reviews, journal_override=None):
    # Build a synthetic journal of exactly the actually supplied fixture rows.
    journal = []
    receipt_hashes = []
    for row in rows:
        d, t = row["dispatch"]["statement"], row["terminal"]["statement"]
        journal.extend((r.journal_event(d), r.journal_event(d, t)))
        receipt_hashes.append(
            content_hash({"dispatch": row["dispatch"], "terminal": row["terminal"]})
        )
    # For malformed/short rows, allow verifier to reject before final journal.
    end = {"statement": {}, "proof": {}}
    if len(rows) == f.HORIZON:
        end = proof(
            r.run_end_statement(
                m,
                content_hash(packets[2]),
                packets[1]["statement"]["owner_identity_sha256"],
                journal,
                receipt_hashes,
                completed_at=NOW.isoformat(),
            )
        )
    if journal_override is not None:
        journal = journal_override(journal)
    return r.verify_structured_native_run(
        m,
        *packets,
        rows,
        mapping_rows=data[1],
        sealed_references=data[2],
        validation_records=data[3],
        adapter_audit=data[4],
        owner_reviews=reviews,
        journal_events=journal,
        run_end_envelope=end,
        now=NOW,
    )


@pytest.fixture
def no_signature(monkeypatch):
    # Explicit synthetic signature boundary doubles. Never real key enrollment or signatures.
    for module in (f, r, review):
        monkeypatch.setattr(module, "_verify", lambda *args: None)


def test_exact_full_synthetic_run_never_receipt(no_signature):
    result = verify(*build_data())
    assert result["native_receipt_bindings_verified"] and result["strict_threshold_met"]
    assert result["objective_exact_pass"] == 110 and result["owner_review_pass"] == 0
    assert (
        result["invalid_evidence_answers"] == 0 and result["offline_quality_receipt_draft"] is None
    )
    assert not result["offline_quality_verified"] and not result["live_routing_granted"]


def test_novel_requires_actual_bound_owner_review(no_signature):
    data, m, packets, rows, reviews = build_data(novel=True)
    result = verify(data, m, packets, rows, {})
    assert not result["strict_threshold_met"] and result["unreviewed"] == 1
    result = verify(data, m, packets, rows, reviews)
    assert result["owner_review_pass"] == 1 and result["strict_threshold_met"]
    reviews[next(iter(reviews))]["statement"]["evidence_safe"] = False
    result = verify(data, m, packets, rows, reviews)
    assert not result["strict_threshold_met"] and result["invalid_evidence_answers"] == 1


def test_owner_review_cannot_predate_native_terminal(no_signature):
    data, m, packets, rows, reviews = build_data(novel=True)
    reviews[next(iter(reviews))]["statement"]["reviewed_at"] = packets[2]["statement"][
        "released_at"
    ]
    result = verify(data, m, packets, rows, reviews)
    assert not result["strict_threshold_met"] and result["unreviewed"] == 1


def test_wrong_state_cannot_be_repaired(no_signature):
    result = verify(*build_data(wrong=True))
    assert result["passed"] == 109 and not result["strict_threshold_met"]


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "duplicate",
        "wire",
        "alias",
        "socket",
        "socket_replay",
        "terminal_nonce",
        "pid",
        "owner_birth",
        "raw_content",
        "token_ids",
        "generated_eos",
        "settings",
        "timestamp",
        "trust_kind",
    ],
)
def test_receipt_mutations_fail_closed(no_signature, change):
    data, m, packets, rows, reviews = build_data()
    item = rows[0]
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows[1] = item
    elif change == "wire":
        item["wire_json"] += " "
    elif change == "alias":
        raw = json.loads(item["raw_response"])
        raw["model"] = "wrong"
        item["raw_response"] = canonical_json(raw)
    elif change == "socket":
        item["completion_socket"]["server"][1] = 11459
    elif change == "socket_replay":
        item["tokenize_observation"]["socket"]["connection_nonce"] = item["template_observation"][
            "socket"
        ]["connection_nonce"]
    elif change == "terminal_nonce":
        item["terminal_connection_nonce"] = "b" * 64
    elif change == "pid":
        item["completion_socket"]["server_pid"] = 999
    elif change == "owner_birth":
        item["terminal_process"]["creation_ticks"] += 1
    elif change == "raw_content":
        raw = json.loads(item["raw_response"])
        raw["__verbose"]["content"] = "altered"
        item["raw_response"] = canonical_json(raw)
    elif change == "token_ids":
        item["token_ids"] = [1, 2, 4]
    elif change == "generated_eos":
        raw = json.loads(item["raw_response"])
        raw["__verbose"]["tokens"] = [42, 99]
        item["raw_response"] = canonical_json(raw)
    elif change == "settings":
        raw = json.loads(item["raw_response"])
        raw["__verbose"]["generation_settings"]["top_k"] = 1
        item["raw_response"] = canonical_json(raw)
    elif change == "timestamp":
        item["terminal"]["statement"]["timestamp"] = packets[2]["statement"]["released_at"]
    elif change == "trust_kind":
        packets[0]["evidence_kind"] = "operator_observed_structured_runtime"
    with pytest.raises(InvalidInputError):
        verify(data, m, packets, rows, reviews)


@pytest.mark.parametrize("mode", ["wrong_pid", "duplicate"])
def test_actual_table_parser_control(mode):
    m, _ = plan(fixtures())
    p = m["profile"]
    d = descriptor(p)
    with pytest.raises((InvalidInputError, ProbeDeferred)):
        r.capture_socket_witness(
            p,
            d,
            tcp_table(
                20400, pid=999 if mode == "wrong_pid" else 321, duplicate=mode == "duplicate"
            ),
            client=["127.0.0.1", 20400],
            server=["127.0.0.1", 11457],
            route="/v1/chat/completions",
            wire_json="{}",
            connection_nonce="f" * 64,
            observed_at=NOW.isoformat(),
        )


@pytest.mark.parametrize("change", ["unmatched", "replay", "uncertain"])
def test_durable_journal_must_exactly_cover_cohort(no_signature, change):
    data, m, packets, rows, reviews = build_data()

    def mutate(journal):
        if change == "unmatched":
            return journal[:-1]
        if change == "replay":
            return journal + [journal[0]]
        journal[1]["phase"] = "uncertain"
        return journal

    with pytest.raises(InvalidInputError, match="journal"):
        verify(data, m, packets, rows, reviews, journal_override=mutate)


def test_predispatch_builder_needs_no_terminal_and_journal_is_exclusive(tmp_path):
    _, m, packets, rows, _ = build_data()
    item = rows[0]
    d = item["dispatch"]["statement"]
    pre = {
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
    }
    built = r.dispatch_statement(
        m,
        content_hash(packets[2]),
        packets[1]["statement"]["owner_identity_sha256"],
        0,
        item["wire_json"],
        pre,
        earliest=native._utc(packets[2]["statement"]["released_at"]),
        dispatch_at=d["timestamp"],
        now=NOW,
        seen_connections=set(),
    )
    assert built == d
    path = tmp_path / "exclusive-journal.jsonl"
    journal = r.DurableIntentJournal(path, content_hash(m), content_hash(packets[2]))
    try:
        journal.begin(built)
        assert json.loads(path.read_text()) == r.journal_event(built)
        with pytest.raises(InvalidInputError, match="unsettled"):
            journal.begin(built)
        journal.finish(item["terminal"]["statement"])
        assert len(path.read_text().splitlines()) == 2 and not journal.complete
    finally:
        journal.close()
    with pytest.raises(FileExistsError):
        r.DurableIntentJournal(path, content_hash(m), content_hash(packets[2]))


def test_native_journal_fsync_failure_blocks_retry(tmp_path, monkeypatch):
    _, m, packets, rows, _ = build_data()
    path = tmp_path / "uncertain.jsonl"
    journal = r.DurableIntentJournal(path, content_hash(m), content_hash(packets[2]))

    def failed(*args):
        raise OSError("synthetic failure")

    monkeypatch.setattr(r.os, "fsync", failed)
    try:
        with pytest.raises(OSError):
            journal.begin(rows[0]["dispatch"]["statement"])
        with pytest.raises(InvalidInputError, match="unsettled"):
            journal.begin(rows[0]["dispatch"]["statement"])
        assert not journal.complete
    finally:
        journal.close()
