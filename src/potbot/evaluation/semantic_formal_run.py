"""Connect the formal semantic holdout to the existing journalled v4 runner.

No dispatch on import. A caller must obtain explicit inference authorization,
provide the exact trusted runtime, and perform resource admission for each case.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import asdict
from pathlib import Path

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.advanced_semantic_probes import REPEAT
from potbot.evaluation.agentic_model_bench import Generation
from potbot.evaluation.agentic_qualification_policy import require
from potbot.evaluation.fork_benchmark import SYSTEM, _packet, _terminal
from potbot.evaluation.paraphrase_benchmark import _run
from potbot.evaluation.semantic_comparison import checked
from potbot.evaluation.semantic_formal_qualification import FORMAL, validated_holdout
from potbot.models.model_io_adapters import adapt_input, adapt_output, contract_from_shape


def grader_sha256():
    """Pin the exact grader/adapter implementation, not a mutable version label."""
    from potbot.evaluation import (
        advanced_semantic_probes,
        agentic_model_bench,
        benchmark_journal,
        fork_benchmark,
        paraphrase_benchmark,
        paraphrase_probes,
        paraphrase_review,
        routing_probes,
        semantic_comparison,
        semantic_formal_qualification,
        semantic_probes,
    )
    from potbot.models import model_io_adapters

    modules = [
        Path(__file__),
        *(
            Path(x.__file__)
            for x in (
                advanced_semantic_probes,
                paraphrase_probes,
                paraphrase_review,
                semantic_formal_qualification,
                semantic_probes,
                model_io_adapters,
                paraphrase_benchmark,
                semantic_comparison,
                benchmark_journal,
                fork_benchmark,
                routing_probes,
                agentic_model_bench,
            )
        ),
    ]
    return content_hash([[p.name, hashlib.sha256(p.read_bytes()).hexdigest()] for p in modules])


def sampling_for(scope, cases):
    if scope["suite"] != REPEAT:
        return {}
    rows = {}
    for cid in cases:
        trial = cid.rsplit("-", 1)[-1]
        require(trial in ("0", "1", "2"), "Repeat case IDs must end in trial 0, 1 or 2")
        rows[cid] = {"temperature": 0.7, "seed": 4200 + int(trial)}
    return rows


def run_suite(scope):
    return (
        REPEAT
        if scope["suite"] == REPEAT
        else FORMAL
        + "/"
        + scope["suite"]
        + "/"
        + scope["mode"]
        + "/"
        + (scope["unit"] or "default")
    )


def expected_run(trust, cases, target):
    scope = trust["scope"]
    require(
        scope["grader_sha256"] == grader_sha256(), "Grader/adapter source differs from frozen scope"
    )
    sampling = sampling_for(scope, cases)
    require(
        scope["sampling_sha256"] == content_hash(sampling), "Sampling differs from frozen scope"
    )
    suite, profile, tier = run_suite(scope), scope["profile"], scope["tier"]
    refs = [asdict(case) for case in cases.values()]
    fixture_digest = content_hash(refs)
    identity = content_hash([suite, asdict(target), tier, "holdout", profile, fixture_digest])
    if sampling:
        identity = content_hash([identity, sampling, False, False])
    frozen, packets, contracts, identities = [], {}, {}, {}
    for cid, case in cases.items():
        contract = contract_from_shape({case.answer_key: ""})
        adapted = adapt_input(profile, target.model, SYSTEM, case.prompt, contract)
        packet = _packet(target, adapted.user, adapted.system)
        packets[cid] = {
            "case_id": cid,
            "prompt_sha256": packet.identity,
            "system": packet.system,
            "user": packet.user,
            **({"sampling": sampling[cid]} if cid in sampling else {}),
        }
        contracts[cid] = contract
        identities[cid] = {"case_id": cid, "profile": profile, "plan_sha256": identity}
        frozen.append({"id": cid, "reference": asdict(case), "input_sha256": adapted.digest})
    manifest = {
        "suite": suite,
        "plan_sha256": identity,
        "target": json.loads(canonical_json(asdict(target))),
        "profile": profile,
        "role": "synthesis",
        "difficulty": tier,
        "split": "holdout",
        "fixture": suite,
        "cases": frozen,
        "suite_sha256": content_hash(frozen),
        "execution_pin": content_hash(trust),
        **({"sampling": sampling} if sampling else {}),
    }
    return json.loads(canonical_json(manifest)), packets, contracts, identities


def run_formal(
    trust,
    holdout,
    author_proof,
    gold_proof,
    directory,
    generate,
    *,
    confirm_inference=False,
    max_new_cases=None,
    can_start=None,
    sampling_generate=None,
):
    """Use the existing v4 durable runner on a separately authenticated holdout."""
    require(
        confirm_inference is True and callable(can_start),
        "Formal inference and resource admission required",
    )
    require(
        max_new_cases is None or type(max_new_cases) is int and max_new_cases > 0,
        "Bad checkpoint limit",
    )
    trust, scope, target, cases, _ = validated_holdout(trust, holdout, author_proof, gold_proof)
    expected_run(trust, cases, target)
    if scope["suite"] == REPEAT:
        require(
            target.backend == "loopback_openai" and callable(sampling_generate),
            "Repeated generation needs explicit sampled transport",
        )
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / "active.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        return _run(
            target,
            scope["tier"],
            "holdout",
            scope["profile"],
            directory,
            generate,
            cases,
            max_new_cases,
            content_hash(trust),
            can_start,
            run_suite(scope),
            sampling_generate,
            False,
            False,
        )
    finally:
        lock.unlink()


def verified_answers(trust, cases, target, manifest, report, journal):
    expected, packets, contracts, identities = expected_run(trust, cases, target)
    require(manifest == expected, "Run manifest differs from authenticated qualification plan")
    refs, grades = checked(manifest, report)
    require(set(refs) == set(cases), "Missing frozen references")
    require(isinstance(journal, list), "Expected committed journal records")
    requested, terminal, held = set(), {}, set()
    for row in journal:
        require(isinstance(row, dict) and row.get("case_id") in cases, "Unknown journal cell")
        cid = row["case_id"]
        require(
            row.get("cell_key") == content_hash(identities[cid])
            and row.get("request_sha256") == content_hash(packets[cid])
            and all(row.get(k) == v for k, v in identities[cid].items()),
            "Journal identity/request differs",
        )
        phase = row.get("phase")
        if phase == "possibly_dispatched":
            require(
                cid not in requested and all(row.get(k) == v for k, v in packets[cid].items()),
                "Duplicate or different dispatch",
            )
            requested.add(cid)
        elif phase == "dispatch_requires_reconciliation":
            require(
                cid in requested and cid not in terminal and cid not in held, "Bad held dispatch"
            )
            held.add(cid)
        elif phase == "terminal":
            require(
                cid in requested and cid not in terminal and cid not in held,
                "Replayed/ambiguous terminal",
            )
            response = row.get("response")
            require(
                isinstance(response, dict) and response.get("model") == target.model,
                "Wrong response identity",
            )
            choices = response.get("choices")
            require(
                isinstance(choices, list)
                and len(choices) == 1
                and isinstance(choices[0], dict)
                and isinstance(choices[0].get("message"), dict),
                "Malformed terminal receipt",
            )
            generation = response.get("generation")
            require(isinstance(generation, dict), "Missing measured generation")
            gen = Generation(**generation)
            require(
                _terminal(target, gen)
                and gen.origin == "measured"
                and type(row.get("elapsed_ms")) in (int, float)
                and math.isfinite(row["elapsed_ms"])
                and row["elapsed_ms"] >= 0
                and gen.text == row.get("raw") == choices[0]["message"].get("content")
                and choices[0].get("finish_reason") == gen.finish_reason,
                "Terminal result lacks confirmed measured identity",
            )
            if target.backend == "loopback_ollama_v1":
                require(
                    isinstance(gen.ollama_deployment, dict)
                    and gen.ollama_deployment.get("manifest_revision") == target.revision,
                    "Native Ollama measurement lacks matching revision",
                )
            terminal[cid] = gen
        else:
            require(False, "Unknown journal phase")
    require(set(terminal) == set(grades), "Report omits or invents terminal receipts")
    held.update(requested - set(terminal))
    require(
        report.get("held_cases") == sorted(held)
        and report.get("remaining") == len(cases) - len(requested),
        "Report hold/remaining mismatch",
    )
    adapted = {}
    for cid, gen in terminal.items():
        value = adapt_output(
            trust["scope"]["profile"], gen.text, contracts[cid], finish_reason=gen.finish_reason
        )
        grade = grades[cid]
        require(
            value == grade.get("adapted") and cases[cid].outcome(value) == grade["outcome"],
            "Report adapted response or verdict differs from raw terminal",
        )
        if gen.finish_reason == "stop":
            adapted[cid] = value
    return adapted
