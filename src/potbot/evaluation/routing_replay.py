"""Compare routing strategies on retained development calls, with bounded model residency.

Load times are per-destination estimates from separate warm-ups. Never promote a
route from development evidence or silently turn missing measurements into zero.
"""

import json
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    ModelTarget,
    Observation,
    RoleCase,
    RoutingTargets,
    _hash_text,
    _unique_json_fields,
    _wilson_lower,
    prompt_for_case,
    rubric_score,
)
from potbot.evaluation.agentic_ollama_measurements import validate_ollama_deployment_binding
from potbot.evaluation.selector_profiles import profile_packets


def _choice(text: str) -> str | None:
    try:
        obj = json.loads(text, object_pairs_hook=_unique_json_fields)
    except (ValueError, RecursionError, InvalidInputError):
        return None
    if isinstance(obj, dict) and set(obj) == {"model_id"} and isinstance(obj["model_id"], str):
        return str(obj["model_id"])
    return None


def _difficulty(c: RoleCase) -> str:
    return str((c.context or {}).get("difficulty", "standard"))


def replay_routes(
    models: Sequence[ModelTarget],
    history: Sequence[RoleCase],
    answers: Sequence[Observation],
    questions: Sequence[RoleCase],
    calls: Sequence[Observation],
    *,
    load_ms: Mapping[str, int],
    targets: RoutingTargets | None = None,
    resident: str | tuple[str, ...] | None = None,
    capacity: int = 1,
    eviction: Literal["lru", "cheapest_reload"] = "lru",
) -> dict[str, Any]:
    """Replay in question order. Supply generic worker history and one direct,
    plain and profiled call per model and question. The profile panel order must
    match the recording. Every strategy starts in the same residency state.

    Supply initial models from least to most recently used. A switch counts
    any change of active model, including a cache hit. Charge load time only
    on misses. Threshold routing prefers a resident within the smallest
    eligible tier. Evict the least recently used model by default. With
    cheapest_reload, evict the fastest to reload, breaking ties by age.
    The fixed diagnostic route stays identical across capacities.
    """
    if resident is None:
        initial: tuple[str, ...] = ()
    elif isinstance(resident, str):
        initial = (resident,)
    elif isinstance(resident, tuple):
        initial = resident
    else:
        raise InvalidInputError("Invalid initial residency")
    targets = targets if targets is not None else RoutingTargets()
    ids = [m.id for m in models]
    tiers = {"micro": 0, "small": 1, "large": 2}
    all_cases = (*history, *questions)
    if (
        not questions
        or not history
        or len(set(ids)) != len(ids)
        or len(ids) < 2
        or len({c.id for c in all_cases}) != len(all_cases)
        or len({c.task.strip() for c in all_cases}) != len(all_cases)
        or len({c.role for c in all_cases}) != 1
        or any(c.grader == "json_shape" or c.split != "development" for c in all_cases)
        or any(m.tier not in tiers or "triage" not in m.roles for m in models)
        or set(load_ms) != set(ids)
        or any(type(x) is not int or x < 0 for x in load_ms.values())
        or eviction not in ("lru", "cheapest_reload")
        or type(capacity) is not int
        or not 1 <= capacity <= len(ids)
        or len(initial) > capacity
        or any(n not in ids for n in initial)
        or len(set(initial)) != len(initial)
        or len(calls) != 3 * len(questions) * len(ids)
        or len(answers) != len(history) * len(ids)
        or len({r.trial for r in calls}) != 1
        or len({r.trial for r in answers}) != 1
    ):
        raise InvalidInputError("Incomplete development panel or load measurements")
    for r in (*answers, *calls):
        validate_ollama_deployment_binding(r)
        if any(
            type(v) is not int or v < 0 for v in (r.elapsed_ms, r.input_tokens, r.output_tokens)
        ):
            raise InvalidInputError("Missing elapsed time or token count")
    lookup = {(r.model_id, r.input_sha256): r for r in calls}
    profiles: dict[str, dict[str, Any]] = {}
    eligible: dict[str, list[str]] = {}
    indexed: dict[tuple[str, str, str], Observation] = {}
    for q in questions:
        d = _difficulty(q)
        prior = [c for c in history if _difficulty(c) == d]
        keys = {c.id for c in prior}
        samples = [r for r in answers if r.case_id in keys]
        plain, profile = profile_packets(q, models, prior, samples)
        if d not in profiles:
            minimum = targets.target(d)
            scores = (profile.context or {})["prior_results"]["correct_answers"]
            bounds = {n: _wilson_lower(scores[n], len(prior)) for n in ids}
            sizes = {}
            # A missing reading disables that tie-break for the entire panel.
            memory = [
                field
                for field in ("loaded_model_size_bytes", "loaded_model_vram_bytes")
                if all(getattr(r.ollama_deployment, field, None) is not None for r in samples)
            ]
            for m in models:
                group = [r for r in samples if r.model_id == m.id]
                sizes[m.id] = (
                    tiers[m.tier],
                    tuple(
                        max(getattr(r.ollama_deployment, field) for r in group) for field in memory
                    ),
                    sum((r.input_tokens or 0) + (r.output_tokens or 0) for r in group),
                    sum(r.elapsed_ms or 0 for r in group),
                    m.id,
                )
            ranked = sorted(ids, key=lambda n: sizes[n])
            admitted = [n for n in ranked if bounds[n] >= minimum / 100]
            eligible[d] = [n for n in admitted if sizes[n][0] == sizes[admitted[0]][0]]
            profiles[d] = dict(
                target_percent=minimum,
                samples=len(prior),
                correct=scores,
                lower_95=bounds,
                threshold=admitted[0] if admitted else None,
                diagnostic=max(ranked, key=lambda n: scores[n]),
            )
        for m in models:
            for label, packet in zip(
                ("direct", "plain", "profile"), (q, plain, profile), strict=True
            ):
                row = lookup.pop((m.id, packet.input_digest), None)
                if (
                    row is None
                    or row.status != "completed"
                    or row.model_identity != "matched"
                    or row.split != "development"
                    or row.case_id != q.id
                    or row.role != packet.role
                    or row.grader != packet.grader
                    or row.variant != "generic"
                    or row.returned_model != m.model
                    or (row.model, row.revision, row.backend, row.tier)
                    != (m.model, m.revision, m.backend, m.tier)
                    or row.prompt_sha256 != prompt_for_case(m.model, packet, "generic").identity
                    or row.response is None
                    or _hash_text(row.response) != row.output_sha256
                    or row.score != rubric_score(packet, row.response, variant="generic")
                ):
                    raise InvalidInputError("Missing or mismatched paired observation")
                indexed[q.id, m.id, label] = row

    def simulate(mode: str, model: str | None = None) -> dict[str, Any]:
        cache = list(initial)
        totals = dict(
            correct=0,
            answered=0,
            invalid=0,
            withheld=0,
            loads=0,
            evictions=0,
            switches=0,
            load_ms=0,
            call_ms=0,
            tokens=0,
        )
        choices: list[str | None] = []
        for case in questions:
            used = []
            if mode in {"plain", "profile"}:
                assert model is not None
                selector = indexed[case.id, model, mode]
                used.append(selector)
                worker = _choice(selector.response or "")
            elif mode == "threshold":
                candidates = eligible[_difficulty(case)]
                worker = next(
                    (n for n in candidates if n in cache), candidates[0] if candidates else None
                )
            elif mode == "direct":
                worker = model
            else:
                worker = profiles[_difficulty(case)][mode]
            if worker is not None and worker in ids:
                answer = indexed[case.id, worker, "direct"]
                used.append(answer)
                totals["answered"] += 1
                totals["correct"] += int(answer.score == 1)
                choices.append(worker)
            else:
                totals["withheld" if mode == "threshold" else "invalid"] += 1
                choices.append(None)
            for call in used:
                name = call.model_id
                if cache and cache[-1] != name:
                    totals["switches"] += 1
                if name in cache:
                    cache.remove(name)
                else:
                    totals["loads"] += 1
                    totals["load_ms"] += load_ms[name]
                    if len(cache) == capacity:
                        victim = (
                            cache[0] if eviction == "lru" else min(cache, key=load_ms.__getitem__)
                        )
                        cache.remove(victim)
                        totals["evictions"] += 1
                cache.append(name)
                totals["call_ms"] += call.elapsed_ms or 0
                totals["tokens"] += (call.input_tokens or 0) + (call.output_tokens or 0)
        return dict(
            **totals,
            estimated_ms=totals["load_ms"] + totals["call_ms"],
            choices=choices,
            final_residents=cache,
        )

    return dict(
        development_only=True,
        automatically_promoted=False,
        initial_model=initial[-1] if initial else None,
        initial_residents=list(initial),
        capacity=capacity,
        eviction=eviction,
        load_ms=dict(load_ms),
        questions=[c.id for c in questions],
        profiles=profiles,
        threshold=simulate("threshold"),
        diagnostic=simulate("diagnostic"),
        strategies={m: {k: simulate(k, m) for k in ("direct", "plain", "profile")} for m in ids},
    )
