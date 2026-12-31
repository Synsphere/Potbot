"""Synthetic 110 V5 verified-only source/native receipt wiring; no actual holdout."""

from __future__ import annotations

import json
import socket
import struct

import pytest

from potbot.controller.home_ordinary_answer import SOURCE, V5_MODEL_SCOPE
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as native
from potbot.evaluation import home_ordinary_v5_formal as v
from potbot.evaluation import home_structured_formal_plan as f
from potbot.evaluation import home_structured_native_receipts as r
from potbot.evaluation import home_structured_observer_collect as c
from tests.unit.test_home_direct_qualification import native_observation
from tests.unit.test_home_structured_formal_plan import release_packets
from tests.unit.test_home_structured_openmp import envelope, packet


def profile_and_proofs(tmp_path):
    m, records = packet(tmp_path)
    profile = m["profile"]
    profile.update(
        schema=v.PROFILE,
        system_suffix_sha256=v.SUFFIX_SHA,
        input_profile_identity=v.INPUT_PROFILE_IDENTITY,
        model_scope=V5_MODEL_SCOPE,
    )
    own = records["native_owner_observation"]
    renderer = own["actual_profile_records"]["renderer"]
    renderer["structured_suffix_sha256"] = v.SUFFIX_SHA
    p = profile["base_native_profile"]
    p["runtime"]["rendering_sha256"] = content_hash(renderer)
    records["tokenizer_template_verification"]["actual_rendering_sha256"] = content_hash(renderer)
    own["descriptor"]["runtime_sha256"] = content_hash(p["runtime"])
    records["transport_verification"]["owner_identity_sha256"] = r.process_identity(
        profile, own["descriptor"]
    )
    return profile, records


def publisher_profile_and_proofs(tmp_path):
    from datetime import UTC, datetime, timedelta

    from potbot.evaluation import publisher_resident_guard as guard

    profile, proofs = profile_and_proofs(tmp_path)
    now = datetime.now(UTC)
    born = now - timedelta(seconds=30)
    ticks = 116444736000000000 + int(born.timestamp()) * 10000000 + born.microsecond * 10
    owner = proofs["native_owner_observation"]
    d = owner["descriptor"]
    witness = owner["runtime_environment_witness"]
    d["creation_ticks"] = witness["creation_ticks"] = ticks
    d["runtime_environment_witness_sha256"] = content_hash(witness)
    trace = "\n".join(
        [
            "0.01.074.176 I load_tensors: offloaded 16/33 layers to GPU",
            "0.01.074.176 I llama_context: n_ctx                 = 4096",
            "0.01.074.176 I cmn  common_param: system_info: n_threads = 2 (n_threads_batch = 2) / 20 | CUDA : ARCHS = 890 |",
            "0.01.074.176 I llama_prepare_model_devices: using device CUDA0 (NVIDIA GeForce RTX 4060 Ti) (0000:01:00.0) - 7075 MiB free",
        ]
    )
    proof = proofs["tokenizer_template_verification"]
    proof["startup_tokenizer_trace"] += "\n" + trace
    cold = guard.HostObservation(
        guard.COLD_RAM,
        11 * guard.GIB,
        guard.GIB,
        0,
        guard.GPU_UUID_SHA256,
        guard.DRIVER_VERSION,
        5100,
        0.0,
        40.0,
        frozenset({11}),
        frozenset(),
        (),
    )
    device = guard.observed_device_record(trace, cold)
    owner["actual_profile_records"]["device"] = device
    p = profile["base_native_profile"]
    p["runtime"]["device_configuration_sha256"] = owner["actual_device_configuration_sha256"] = (
        content_hash(device)
    )
    d["runtime_sha256"] = content_hash(p["runtime"])
    proofs["transport_verification"]["owner_identity_sha256"] = r.process_identity(profile, d)
    baseline = guard.cold_baseline_record(cold, now - timedelta(seconds=60))
    return profile, proofs, baseline


def cohort(profile):
    maps, refs, validations, audited = [], [], [], []
    for i in range(110):
        if i < 30:
            inner = {"operation": "multiply_add", "operands": [i + 1, 2, 3]}
            host = {
                "schema": SOURCE,
                "operation": inner["operation"],
                "requested_field": "result",
                "kind": "integer",
                "data": inner,
            }
        elif i < 66:
            inner = {
                "operation": "lookup_field",
                "fields": [{"field": "label", "value": f"Item {i}"}],
                "requested": "label",
            }
            host = {
                "schema": SOURCE,
                "operation": inner["operation"],
                "requested_field": "label",
                "kind": "string",
                "data": inner,
            }
        else:
            inner = {
                "operation": "unique_order",
                "items": [f"A{i}", f"B{i}"],
                "before": [[f"A{i}", f"B{i}"]],
                "rank": 1,
            }
            host = {
                "schema": SOURCE,
                "operation": inner["operation"],
                "requested_field": "record",
                "kind": "string",
                "logic": inner,
            }
        computed = v._host_plan(host)
        context = computed.model_context
        task = "State the independently verified requested result from the supplied context. Use the central answer slot only, no external tools."
        family_id = f"synthetic-family-{i:03}"
        source_context = {"fixture": i}
        source_case = content_hash(
            {"family_id": family_id, "task": task, "context": source_context}
        )
        pin = content_hash(
            {
                "source_case_sha256": source_case,
                "profile": v.INPUT_PROFILE_IDENTITY,
                "task": task,
                "context": context,
            }
        )
        m = {
            "id": pin[:24],
            "source_id": source_case[:24],
            "source_case_sha256": source_case,
            "source_family_id": family_id,
            "source_family_sha256": content_hash(family_id),
            "source_context_sha256": content_hash(source_context),
            "input_profile_sha256": pin,
            "family": "synthetic",
            "mechanism_stratum": f"synthetic-stratum-{i // 2:02}",
            "task": task,
            "context": context,
            "host_request": host,
            "host_request_sha256": content_hash(host),
            "actual_tier_precheck": "standard",
            **({"retained_v4_position": i + 1} if i < 31 else {}),
        }
        central = computed.controller_answer.central_record["slot"]
        ref = {
            "id": m["id"],
            "source_id": m["source_id"],
            "source_case_sha256": source_case,
            "input_profile_sha256": pin,
            "requested_field": host["requested_field"],
            "kind": host["kind"],
            "verified_slot": central,
            "renderer_frame": "The result is {value}.",
            "mechanism_stratum": m["mechanism_stratum"],
            "source_sha256": context["controller_verified_projection"]["source_sha256"],
            "source_kind": context["controller_verified_source"]["kind"],
        }
        validation = {
            "schema": v.VALIDATION,
            "draft_id": m["id"],
            "source_case_sha256": source_case,
            "mapping_sha256": content_hash(m),
            "reference_sha256": content_hash(ref),
            "method": "objective_typed",
            "proof_sha256": content_hash({"synthetic-proof": i}),
        }
        audit = {
            "draft_id": m["id"],
            "source_case_sha256": source_case,
            "source_family_sha256": m["source_family_sha256"],
            "mapping_sha256": content_hash(m),
            "reference_sha256": content_hash(ref),
            "mapping_status": "resolved",
            "raw_observations_sha256": content_hash(source_context),
            "source_mapping_sha256": content_hash(host),
            "validation_record_sha256": content_hash(validation),
        }
        maps.append(m)
        refs.append(ref)
        validations.append(validation)
        audited.append(audit)
    review = {
        "schema": v.AUDIT,
        "queue_sha256": "a" * 64,
        "sealed_key_sha256": "b" * 64,
        "mapping_sha256": content_hash(maps),
        "reference_sha256": content_hash(refs),
        "adapter_source_sha256": "c" * 64,
        "rows": audited,
    }
    return profile, maps, refs, validations, review


def manifest_for(data):
    profile, maps, refs, validations, review = data
    return f.prepare_manifest(
        profile,
        maps,
        refs,
        validations,
        source_revision="a" * 40,
        run_nonce="d" * 64,
        queue_sha256="a" * 64,
        sealed_key_sha256="b" * 64,
        adapter_audit=review,
    )


def test_exact_formal_scope_and_model_only_source(tmp_path):
    profile, proofs = profile_and_proofs(tmp_path)
    data = cohort(profile)
    manifest, wires = manifest_for(data)
    assert manifest["schema"] == v.MANIFEST and manifest["suite"] == v.SUITE
    assert manifest["review_policy"] == v.REVIEW_POLICY
    assert manifest["validation_counts"] == {"objective_typed": 110}
    assert manifest["source_kind_counts"] == v.CATEGORY_COUNTS
    assert manifest["retained_source_cases"] == 31
    for case, wire, m, ref in zip(manifest["plan"], wires, data[1], data[2], strict=True):
        body = json.loads(wire["wire_json"])
        fact = json.loads(body["messages"][1]["content"].split("\n", 1)[1])
        v.validate_public_wire(profile, fact, wire["wire_json"], case)
        assert (
            v.grade_case(
                m,
                canonical_json(ref["verified_slot"]),
                "stop",
                frozen_slot_sha256=case["objective_forms_sha256"],
            )
            == "objective_exact_pass"
        )
        assert (
            v.grade_case(
                m,
                '{"status":"unknown","answer":null,"missing_field":"wrong"}',
                "stop",
                frozen_slot_sha256=case["objective_forms_sha256"],
            )
            != "objective_exact_pass"
        )
    assert (
        c.validate_actual_proofs(manifest, envelope(proofs), proofs)[0]["schema"]
        == r.PROCESS_OPENMP
    )


def test_v5_public_wire_reject_unknown_or_injected_projection(tmp_path):
    profile, _ = profile_and_proofs(tmp_path)
    manifest, wires = manifest_for(cohort(profile))
    body = json.loads(wires[0]["wire_json"])
    fact = json.loads(body["messages"][1]["content"].split("\n", 1)[1])
    fact["context"]["controller_verified_projection"]["value"] = 999
    with pytest.raises(InvalidInputError, match="projection"):
        v.validate_public_wire(profile, fact, wires[0]["wire_json"], manifest["plan"][0])


@pytest.mark.parametrize("publisher_run", [False, True, "segment"])
def test_v5_collector_full_synthetic_native_receipt_dataflow(tmp_path, monkeypatch, publisher_run):
    if publisher_run:
        profile, records, baseline = publisher_profile_and_proofs(tmp_path)
    else:
        profile, records = profile_and_proofs(tmp_path)
    data = cohort(profile)
    manifest, wires = manifest_for(data)
    segment = publisher_run == "segment"
    start = 8 if segment else 0
    original = custody = custody_sha = None
    if segment:
        from datetime import UTC, datetime, timedelta

        from potbot.evaluation import home_publisher_resume as resume
        from potbot.evaluation import publisher_resident_guard as guard
        from tests.unit.test_publisher_resident_guard import cold

        original = manifest
        custody = {k: "a" * 64 for k in resume.CUSTODY_HASHES}
        custody.update({k: True for k in resume.CUSTODY_FLAGS})
        custody.update(
            schema=resume.CUSTODY,
            original_manifest_sha256=content_hash(original),
            original_wires_sha256=content_hash(list(wires)),
            profile_sha256=original["profile_sha256"],
            original_stop_signed=False,
            prefix_start=0,
            prefix_end=start,
            completed_ids=[p["draft_id"] for p in original["plan"][:start]],
            next_case_id=original["plan"][start]["draft_id"],
            unmatched_count=0,
            extra_dispatch_count=0,
            audited_at=datetime.now(UTC).isoformat(),
        )
        custody_sha = content_hash(custody)
        seg = resume.make_segment(original, list(wires), custody, custody_sha)
        manifest, same = f.prepare_manifest(
            profile,
            *data[1:4],
            source_revision="a" * 40,
            run_nonce="e" * 64,
            queue_sha256="a" * 64,
            sealed_key_sha256="b" * 64,
            adapter_audit=data[4],
            publisher_segment=seg,
        )
        assert same == wires
        baseline = guard.cold_baseline_record(
            cold(),
            datetime.now(UTC) - timedelta(seconds=60),
            resource_policy=resume.POLICY,
            manifest_sha256=content_hash(manifest),
        )
        resume.validate_continuation(manifest, list(wires), original, custody, custody_sha)
        with pytest.raises(InvalidInputError):
            resume.validate_continuation(
                manifest,
                list(wires),
                original,
                dict(custody, extra_dispatch_count=1),
                content_hash(dict(custody, extra_dispatch_count=1)),
            )
    trust, attestation, owner = release_packets(manifest)
    # Test-only signature-call double, never actual independent authority.
    trust["evidence_kind"] = "operator_observed_structured_runtime"
    attestation["statement"].update(envelope(records)["statement"])
    attestation["statement"]["trust_sha256"] = content_hash(trust)
    owner["statement"]["trust_sha256"] = content_hash(trust)
    owner["statement"]["observer_attestation_sha256"] = content_hash(attestation)
    owner["statement"]["review_policy"] = v.REVIEW_POLICY
    owner["statement"]["validation_counts"] = v.COUNTS
    for module in (f, r):
        monkeypatch.setattr(module, "_verify", lambda *args: None)
    if publisher_run:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from potbot.evaluation import home_ordinary_v5_publisher as publisher

        trust, attestation, owner = publisher.freeze_session(
            manifest,
            records,
            content_hash(manifest),
            content_hash(baseline),
            Ed25519PrivateKey.generate(),
        )
    binary = tmp_path / "fake.exe"
    binary.write_bytes(b"fixture")
    model = tmp_path / "fake.gguf"
    model.write_bytes(b"fixture")
    p = profile["base_native_profile"]
    monkeypatch.setattr(c, "_hash_file", lambda *args: p["model"]["gguf_sha256"])
    monkeypatch.setattr(c, "_digest", lambda *args: p["runtime"]["binary_sha256"])
    monkeypatch.setattr(c, "_private_directory", lambda *args, **kwargs: None)

    class SyntheticTrace:
        def __init__(self, *a):
            pass

        def mark(self):
            pass

        def close(self):
            pass

        def sampling_trace(self):
            return "fixture sampler chain: " + " -> ".join(native.NATIVE_EFFECTIVE_CHAIN)

    class SyntheticHTTP:
        def __init__(
            self, prof, desc, binary, *, approved_completion_wire_hashes, runtime_environment
        ):
            self.prof, self.desc, self.approved = prof, desc, approved_completion_wire_hashes
            self.counter = 0
            self.prompt = ""
            self.content = ""

        def request(self, route, wire, *, before_send=None, deadline_seconds=300, final_guard=None):
            req = json.loads(wire)
            port = 30000 + self.counter
            self.counter += 1
            ip = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]
            row = struct.pack("<6I", 5, ip, socket.htons(11457), ip, socket.htons(port), 321)
            witness = r.capture_socket_witness(
                self.prof,
                self.desc,
                struct.pack("<I", 1) + row,
                client=["127.0.0.1", port],
                server=["127.0.0.1", 11457],
                route=route,
                wire_json=wire,
                connection_nonce=content_hash({"synthetic-v5-connection": self.counter}),
                observed_at=c._now(),
                environment_witness_sha256=self.desc["runtime_environment_witness_sha256"],
            )
            if route == "/apply-template":
                self.prompt = (
                    req["messages"][0]["content"]
                    + "\n"
                    + req["messages"][1]["content"]
                    + native.PURE_GENERATION_PROMPT
                )
                reply = {"prompt": self.prompt}
            elif route == "/tokenize":
                reply = {"tokens": [1, 2, 3]}
            elif route == "/v1/chat/completions":
                assert native._sha_bytes(wire.encode()) in self.approved and before_send is not None
                before_send(witness)
                if publisher_run:
                    assert deadline_seconds == 180 and final_guard is not None
                    final_guard()
                projection = json.loads(req["messages"][1]["content"].split("\n", 1)[1])["context"][
                    "controller_verified_projection"
                ]
                # A deliberate first factual failure ensures no eligible quality draft.
                value = 999 if self.counter == 3 and not publisher_run else projection["value"]
                self.content = canonical_json(
                    {"status": "answered", "answer": value, "missing_field": None}
                )
                sample = native_observation(p, req)
                settings = json.loads(sample["raw_settings_json"])
                settings["generation_prompt"] = native.PURE_GENERATION_PROMPT
                reply = {
                    "model": p["model"]["id"],
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": self.content},
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                    "__verbose": {
                        "generation_settings": settings,
                        "content": self.content,
                        "prompt": self.prompt,
                        "stop_type": "eos",
                        "stop": True,
                        "stopping_word": "",
                        "truncated": False,
                        "tokens": [42, native.PURE_EOS_ID],
                        "tokens_predicted": 2,
                    },
                }
            else:
                assert route == "/detokenize"
                reply = {
                    "content": self.content
                    + (native.PURE_EOS_PIECE if len(req["tokens"]) == 2 else "")
                }
            return canonical_json(reply), witness

    monkeypatch.setattr(c, "ObserverHTTP", SyntheticHTTP)
    monkeypatch.setattr(c, "TraceWindow", SyntheticTrace)
    monkeypatch.setattr(c.sys, "platform", "win32")
    out = tmp_path / "collector-evidence"
    guard_calls = []
    result = c.collect_approved_plan(
        manifest,
        trust,
        attestation,
        owner,
        list(wires),
        records,
        binary=binary,
        gguf=model,
        native_log=tmp_path / "native.log",
        output=out,
        signer=lambda statement: {"statement": statement, "proof": {}},
        windows_acl_reviewed=False,
        resident_guard=(lambda: guard_calls.append(True)) if publisher_run else None,
        continuation_original=original,
        continuation_custody=custody,
        continuation_custody_sha256=custody_sha,
    )
    assert len(guard_calls) == (3 * (110 - start) if publisher_run else 0)
    assert result["settled"] == 110 - start and not result["offline_quality_verified"]
    attempts = [json.loads((out / f"attempt-{i:03}.json").read_text()) for i in range(start, 110)]
    events = [json.loads(line) for line in (out / "journal.jsonl").read_text().splitlines()]
    assert len(events) == 2 * (110 - start)
    if segment:
        assert not (out / "dispatch-000.json").exists() and events[0]["sequence"] == 8
    final = r.verify_structured_native_run(
        manifest,
        trust,
        attestation,
        owner,
        attempts,
        mapping_rows=data[1],
        sealed_references=data[2],
        validation_records=data[3],
        adapter_audit=data[4],
        owner_reviews={},
        journal_events=events,
        run_end_envelope=json.loads((out / "run-end.json").read_text()),
        runtime_proofs=records,
        continuation_original=original,
        continuation_custody=custody,
        continuation_custody_sha256=custody_sha,
    )
    assert (
        final["suite"] == v.SUITE
        and final["passed"] == (110 - start if publisher_run else 109)
        and final["invalid_evidence_answers"] == (0 if publisher_run else 1)
    )
    assert not final["offline_quality_verified"]
    if segment:
        assert (
            final["offline_quality_receipt_draft"] is None
            and final["start"] == 8
            and final["end"] == 110
        )
    elif publisher_run:
        assert final["offline_quality_receipt_draft"]["publisher_release_attested"] is False
        assert final["offline_quality_receipt_draft"]["independently_regraded"] is False
    else:
        assert final["offline_quality_receipt_draft"] is None

    from potbot.evaluation import home_ordinary_v5_cli as cli
    from potbot.evaluation.home_direct_signing import _publish

    paths = {}
    documents = (
        ("manifest", manifest),
        ("registered-trust", trust),
        ("observer-attestation", attestation),
        ("owner-release", owner),
        ("runtime-proofs", records),
        ("mapping", data[1]),
        ("references", data[2]),
        ("validation", data[3]),
        ("adapter-audit", data[4]),
    )
    for name, doc in documents:
        paths[name] = tmp_path / (name + ".json")
        _publish(paths[name], doc)
    monkeypatch.setattr(cli, "_private_directory", lambda *args, **kwargs: None)
    argv = ["verify", "--collector-directory", str(out), "--output", str(tmp_path / "grade.json")]
    for name, path in paths.items():
        argv.extend(["--" + name, str(path)])
    if publisher_run:
        baseline_path = tmp_path / "baseline.json"
        _publish(baseline_path, baseline)
        argv.extend(
            [
                "--publisher-manifest-sha256",
                content_hash(manifest),
                "--publisher-cold-baseline",
                str(baseline_path),
            ]
        )
    if segment:
        original_path = tmp_path / "original.json"
        _publish(original_path, original)
        custody_path = tmp_path / "custody.json"
        _publish(custody_path, custody)
        argv.extend(
            [
                "--resume-original-manifest",
                str(original_path),
                "--resume-custody",
                str(custody_path),
                "--resume-custody-sha256",
                custody_sha,
            ]
        )
    cli.run(cli._parser().parse_args(argv))
    cli_grade = json.loads((tmp_path / "grade.json").read_text())
    if publisher_run and not segment:
        proposal = cli_grade.pop("publisher_catalogue_proposal")
        assert proposal["publisher_release_attested"] is False
        assert proposal["catalogue_inserted"] is False
        assert proposal["proposed_entry"]["case_count"] == 110
    assert cli_grade == final
    if segment:
        from potbot.evaluation.home_publisher_resume import aggregate_verified_grades

        prefix_rows = [
            {
                "index": i,
                "draft_id": original["plan"][i]["draft_id"],
                "grade": "objective_exact_pass",
                "signed_receipt_sha256": content_hash({"fixture_prefix": i}),
            }
            for i in range(8)
        ]
        # This synthetic custody must be re-bound to its synthetic receipt digests;
        # actual after-stop custody is immutable and independently verified.
        # Aggregate against a separately constructed matched fixture.
        fixture_custody = dict(
            custody,
            signed_receipts_sha256=content_hash([x["signed_receipt_sha256"] for x in prefix_rows]),
        )
        fixture_custody_sha = content_hash(fixture_custody)
        from potbot.evaluation.home_publisher_resume import make_segment

        fixture_manifest = dict(
            manifest,
            publisher_segment=make_segment(
                original, list(wires), fixture_custody, fixture_custody_sha
            ),
        )
        prefix = {
            "schema": "potbot.home-v5-native-prefix-grade/1",
            "original_manifest_sha256": content_hash(original),
            "profile_sha256": original["profile_sha256"],
            "journal_sha256": fixture_custody["original_journal_sha256"],
            "signed_receipts_sha256": fixture_custody["signed_receipts_sha256"],
            "start": 0,
            "end": 8,
            "grade_rows": prefix_rows,
            "original_audit_sha256": "a" * 64,
        }
        remaining = dict(
            final,
            manifest_sha256=content_hash(fixture_manifest),
            custody_sha256=fixture_custody_sha,
        )
        aggregate = aggregate_verified_grades(
            original,
            fixture_manifest,
            list(wires),
            fixture_custody,
            fixture_custody_sha,
            prefix,
            content_hash(prefix),
            remaining,
            content_hash(remaining),
        )
        assert aggregate["case_count"] == aggregate["passed"] == 110
        assert aggregate["strict_threshold_met"] and not aggregate["offline_quality_verified"]
        assert not aggregate["catalogue_inserted"] and not aggregate["live_routing_granted"]
        wrong = dict(
            prefix,
            grade_rows=prefix_rows[:-1]
            + [dict(prefix_rows[-1], draft_id=prefix_rows[0]["draft_id"])],
        )
        with pytest.raises(InvalidInputError):
            aggregate_verified_grades(
                original,
                fixture_manifest,
                list(wires),
                fixture_custody,
                fixture_custody_sha,
                wrong,
                content_hash(wrong),
                remaining,
                content_hash(remaining),
            )


def test_unsigned_v5_prepare_cli_writes_separate_public_wires(tmp_path, monkeypatch):
    from potbot.evaluation import home_ordinary_v5_cli as cli
    from potbot.evaluation.home_direct_signing import _publish

    profile, _ = profile_and_proofs(tmp_path)
    _, mapping, refs, validations, audit = cohort(profile)
    paths = {}
    for name, document in (
        ("profile", profile),
        ("mapping", mapping),
        ("references", refs),
        ("validation", validations),
        ("adapter-audit", audit),
    ):
        paths[name] = tmp_path / (name + ".json")
        _publish(paths[name], document)
    monkeypatch.setattr(cli, "_private_directory", lambda *args, **kwargs: None)
    args = cli._parser().parse_args(
        [
            "prepare",
            "--profile",
            str(paths["profile"]),
            "--mapping",
            str(paths["mapping"]),
            "--references",
            str(paths["references"]),
            "--validation",
            str(paths["validation"]),
            "--adapter-audit",
            str(paths["adapter-audit"]),
            "--output",
            str(tmp_path / "manifest.json"),
            "--wires-output",
            str(tmp_path / "wires.json"),
            "--queue-sha256",
            "a" * 64,
            "--sealed-key-sha256",
            "b" * 64,
            "--source-revision",
            "a" * 40,
        ]
    )
    cli.run(args)
    manifest = json.loads(args.output.read_text())
    wires = json.loads(args.wires_output.read_text())
    assert manifest["suite"] == v.SUITE and len(wires) == 110
    assert all(set(wire) == {"draft_id", "wire_json"} for wire in wires)
    assert all("reference_sha256" not in wire["wire_json"] for wire in wires)
    with pytest.raises(InvalidInputError, match="already exists"):
        cli.run(args)


def test_unknown_is_never_formal_model_case():
    host = {
        "schema": SOURCE,
        "operation": "exact_divide",
        "requested_field": "result",
        "kind": "integer",
        "data": {"operation": "exact_divide", "operands": [5, 0]},
    }
    with pytest.raises(InvalidInputError, match="Controller-only unknown"):
        v._host_plan(host)


def test_publisher_session_ephemeral_freeze_is_not_operator_or_release(tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from potbot.evaluation import home_ordinary_v5_publisher as publisher

    profile, proofs, baseline = publisher_profile_and_proofs(tmp_path)
    manifest, wires = manifest_for(cohort(profile))
    key = Ed25519PrivateKey.generate()  # fixture only, no actual custody
    trust, attestation, freeze = publisher.freeze_session(
        manifest, proofs, content_hash(manifest), content_hash(baseline), key
    )
    assert trust["schema"] == f.PUBLISHER_AUTHORITY
    assert "registered_owner_signer_sha256" not in trust
    assert freeze["statement"]["schema"] == f.PUBLISHER_RELEASE
    checked, _, _ = c.validate_public_plan(
        manifest, trust, attestation, freeze, list(wires), proofs
    )
    assert checked["signed_predispatch_bindings_verified"]
    assert checked["offline_quality_verified"] is False
    assert checked["live_routing_granted"] is False
    assert checked["dispatch_authority_granted"] is False
    with pytest.raises(InvalidInputError):
        publisher.freeze_session(manifest, proofs, "0" * 64, content_hash(baseline), key)
    wrong = dict(trust, publisher_scope_sha256="0" * 64)
    with pytest.raises(InvalidInputError):
        f.verify_signed_predispatch_bindings(manifest, wrong, attestation, freeze)
    wrong = dict(trust, evidence_kind="operator_observed_structured_runtime")
    with pytest.raises(InvalidInputError):
        f.verify_signed_predispatch_bindings(manifest, wrong, attestation, freeze)
