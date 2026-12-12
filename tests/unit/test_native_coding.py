"""Native function exchanges using synthetic SSE and a disposable in-memory controller."""

import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller import coding_loop
from potbot.domain.coding_actions import admit, read_batch
from potbot.domain.errors import OperationCancelledError, ScopeDeniedError, StateMismatchError
from potbot.domain.model_proposals import ControllerIdentity
from potbot.domain.serialization import canonical_json
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.native_coding import NativeRoute, matched, prepare, propose
from potbot.models.providers.coding_stream import MAX_STREAM, decode
from potbot.models.providers.contracts import ProviderAPIError, ProviderSelection

PROVIDERS = {
    "responses": "openai",
    "chat_completions": "openai",
    "messages": "anthropic",
    "gemini": "gemini",
}
ALLOWED = ("read_files", "repo_state", "apply_patch")
READS = [
    ("Call_A", "read_files", {"paths": ["caf\u00e9.py"], "start": 1, "count": 2}),
    ("Call_B", "repo_state", {}),
]
PATCH = [("Call_C", "apply_patch", {"path": "caf\u00e9.py", "old": "return 1", "new": "return 2"})]


def event(**fields):
    return ("data: " + canonical_json(fields) + "\r\n\r\n").encode()


def stream(protocol, actions=READS):
    counts = {"input_tokens": 32, "output_tokens": 18}
    if protocol == "responses":
        response = dict(id="r", model="demo", status="in_progress")
        yield event(type="response.created", response=response)
        output = []
        for i, (cid, tool, args) in enumerate(actions):
            item = dict(id=f"fc{i}", type="function_call", name=tool, call_id=cid, arguments="")
            yield event(type="response.output_item.added", item=item, output_index=i)
            text = canonical_json(args)
            for part in (text[:1], text[1:]):
                yield event(
                    type="response.function_call_arguments.delta",
                    item_id=item["id"],
                    output_index=i,
                    delta=part,
                )
            yield event(
                type="response.function_call_arguments.done",
                item_id=item["id"],
                output_index=i,
                arguments=text,
            )
            item.update(arguments=text, status="completed")
            output.append(item)
            yield event(type="response.output_item.done", item=item, output_index=i)
        yield event(
            type="response.completed",
            response=dict(response, status="completed", output=output, usage=counts),
        )
    elif protocol == "messages":
        yield event(
            type="message_start", message=dict(id="r", model="demo", usage={"input_tokens": 32})
        )
        for i, (cid, tool, args) in enumerate(actions):
            yield event(
                type="content_block_start",
                index=i,
                content_block=dict(type="tool_use", name=tool, id=cid, input={}),
            )
            text = canonical_json(args)
            for part in (text[:1], text[1:]):
                yield event(
                    type="content_block_delta",
                    index=i,
                    delta=dict(type="input_json_delta", partial_json=part),
                )
            yield event(type="content_block_stop", index=i)
        yield event(
            type="message_delta", delta=dict(stop_reason="tool_use"), usage={"output_tokens": 18}
        )
        yield event(type="message_stop")
    elif protocol == "chat_completions":
        for i, (cid, tool, _args) in enumerate(actions):
            piece = dict(index=i, id=cid, type="function", function=dict(name=tool, arguments="{"))
            yield event(
                model="demo", id="r", choices=[dict(index=0, delta=dict(tool_calls=[piece]))]
            )
        for i in reversed(range(len(actions))):
            piece = dict(index=i, function=dict(arguments=canonical_json(actions[i][2])[1:]))
            yield event(
                model="demo", id="r", choices=[dict(index=0, delta=dict(tool_calls=[piece]))]
            )
        yield event(
            model="demo", id="r", choices=[dict(index=0, delta={}, finish_reason="tool_calls")]
        )
        yield event(
            model="demo", id="r", choices=[], usage=dict(prompt_tokens=32, completion_tokens=18)
        )
        yield b"data: [DONE]\n\n"
    else:
        parts = [
            dict(functionCall=dict(name=tool, id=cid, args=args), thoughtSignature="opaque")
            for cid, tool, args in actions
        ]
        yield event(
            modelVersion="demo", responseId="r", candidates=[dict(content=dict(parts=parts))]
        )
        yield event(
            modelVersion="demo",
            responseId="r",
            candidates=[dict(finishReason="STOP")],
            usageMetadata=dict(promptTokenCount=32, candidatesTokenCount=18),
        )


def setup_route(protocol="responses"):
    sel = ProviderSelection(PROVIDERS[protocol], "demo", protocol)
    policy = HostedPolicy(
        True,
        (
            RateRule(sel.provider, sel.model, 0, 0, ("coding",), protocol),
            RateRule("ollama", "local", 0, 0, ("coding",), ollama_manifest_sha256="a" * 64),
        ),
    )
    b = dict(
        workspace="w",
        revision="r",
        digest="d",
        sandbox="s",
        tracked=False,
        editable=["caf\u00e9.py"],
        checks=["unittest"],
        goal="Fix the return value",
        acceptance="Checks pass",
        native=sel.to_dict(),
        native_policy=policy.fingerprint,
        model="local",
        pin="a" * 64,
    )
    route = NativeRoute(sel, lambda p: True, lambda p, c: stream(protocol))
    return route, policy, b, ControllerIdentity(*(uuid4() for _ in range(6)))


@pytest.mark.parametrize("protocol", PROVIDERS)
def test_fragmented_round_trip_matches_results_by_id(protocol):
    route, policy, b, identity = setup_route(protocol)
    data = b"".join(stream(protocol))
    route = replace(route, send=lambda *a: (bytes([byte]) for byte in data))
    state = {"turn": 0}
    raw, usage = propose(
        route,
        policy,
        b,
        state,
        "{}",
        identity,
        ALLOWED,
        lambda: False,
        lambda: pytest.fail("unexpected fallback"),
    )
    assert usage["total_tokens"] == 50
    calls = admit(json.loads(raw), identity, ALLOWED)
    assert [c.tool for c in calls] == ["read_files", "repo_state"]
    results = read_batch(
        calls, {"caf\u00e9.py": "hello"}, dict(revision="r", dirty=[], changed=[]), []
    )
    state.update(turn=1, feedback=results[::-1])
    packet = prepare(route, policy, b, state, "{}", identity, ALLOWED)
    body = json.loads(packet.payload)
    assert b"Call_A" in packet.payload and b"Call_B" in packet.payload
    assert b"apply_patch" in packet.payload and b"run_commands" not in packet.payload
    if protocol == "responses":
        assert body["store"] is False
        outputs = [(x["call_id"], x["output"]) for x in body["input"][-2:]]
    elif protocol == "chat_completions":
        outputs = [(x["tool_call_id"], x["content"]) for x in body["messages"][-2:]]
    elif protocol == "messages":
        outputs = [(x["tool_use_id"], x["content"]) for x in body["messages"][-1]["content"]]
    else:
        assert body["contents"][-2]["parts"][0]["thoughtSignature"] == "opaque"
        outputs = [
            (x["functionResponse"]["id"], canonical_json(x["functionResponse"]["response"]))
            for x in body["contents"][-1]["parts"]
        ]
    assert [x[0] for x in outputs] == ["Call_A", "Call_B"]
    assert "hello" in outputs[0][1] and "revision" in outputs[1][1]
    rows = state["native_calls"]["calls"]
    for bad in (results[:1], results[:1] * 2, [dict(results[0], tool="repo_state"), results[1]]):
        with pytest.raises(StateMismatchError):
            matched(rows, bad)
    with pytest.raises(StateMismatchError):
        prepare(route, policy, b, dict(state, turn=2), "{}", identity, ALLOWED)


@pytest.mark.parametrize("protocol", PROVIDERS)
def test_no_partial_or_unapproved_actions(protocol):
    route, _, _, identity = setup_route(protocol)
    chunks = list(stream(protocol))
    for bad in (
        chunks[:-1],
        chunks + chunks,
        [b"".join(chunks).replace(b"usage", b"missing")],
        [b"x" * (MAX_STREAM + 1)],
        [b"".join(chunks).replace(b"demo", b"other")],
        [b"".join(chunks).replace(b"Call_B", b"Call_A")],
        list(stream(protocol, READS + PATCH)),
        list(stream(protocol, [("X", "shell", {})])),
        list(stream(protocol, [("X", "repo_state", {"id": "inject"})])),
    ):
        with pytest.raises(ProviderAPIError):
            decode(route.selection, iter(bad), identity, ALLOWED)


@pytest.mark.parametrize(
    "reason",
    [
        "disclosure",
        "operator",
        "price",
        "role",
        "policy",
        "protocol",
        "size",
        "functions",
        "time",
        "scope",
        "unavailable",
        "lazy",
    ],
)
def test_refusal_before_dispatch_uses_only_pinned_local(reason):
    route, policy, b, identity = setup_route()

    def lazy():
        raise ProviderAPIError("offline", dispatched=False)
        yield

    def send(*args):
        if reason == "lazy":
            return lazy()
        if reason == "unavailable":
            raise ProviderAPIError("offline", dispatched=False)
        pytest.fail("unexpected disclosure")

    route = replace(route, send=send, approve=lambda p: reason != "operator")
    if reason == "disclosure":
        policy = replace(policy, allow_prompt_disclosure=False)
    if reason in {"price", "role", "protocol"}:
        change = {
            "price": dict(output_microunits_per_million=1),
            "role": dict(roles=("reasoning",)),
            "protocol": dict(protocol="chat_completions"),
        }[reason]
        policy = replace(policy, rules=(replace(policy.rules[0], **change), policy.rules[1]))
    if reason == "size":
        policy = replace(policy, max_prompt_bytes=300)
    if reason == "scope":
        b.pop("native")
    if reason == "functions":
        route = replace(route, max_functions=1)
    if reason == "time":
        route = replace(route, timeout=301)
    b["native_policy"] = policy.fingerprint if reason != "policy" else "old"

    def run():
        return propose(
            route,
            policy,
            b,
            {"turn": 0},
            "{}",
            identity,
            ALLOWED,
            lambda: False,
            lambda: ("local", {}),
        )

    assert run()[0] == "local"
    b["pin"] = "b" * 64
    with pytest.raises(ScopeDeniedError):
        run()


def test_no_retry_on_ambiguous_dispatch_cancellation_or_provider_limit():
    route, policy, b, identity = setup_route()

    def run(r, cancel=lambda: False):
        return propose(
            r,
            policy,
            b,
            {"turn": 0},
            "{}",
            identity,
            ALLOWED,
            cancel,
            lambda: pytest.fail("second dispatch"),
        )

    def lost(*a):
        raise ProviderAPIError("lost", dispatched=True)

    with pytest.raises(ProviderAPIError):
        run(replace(route, send=lost))

    def partial(*args):
        yield next(stream("responses"))
        raise ProviderAPIError("lost", dispatched=False)

    with pytest.raises(ProviderAPIError):
        run(replace(route, send=partial))
    with pytest.raises(OperationCancelledError):
        run(route, lambda: True)
    with pytest.raises(ProviderAPIError):
        run(replace(route, send=lambda *a: iter([b"data: {}\n\n"])))
    raw, usage = run(replace(route, output_limit=10))
    assert not raw and usage["reason"] == "limit" and usage["total_tokens"] == 50


def test_controller_read_then_verified_edit(monkeypatch):
    route, policy, b, identity = setup_route()
    approved = []

    def approve(p):
        approved.append(p)
        return True

    def send(p, cancelled):
        assert p is approved[-1]
        return stream("responses", READS if len(approved) == 1 else PATCH)

    route = replace(route, approve=approve, send=send)
    ledger = SimpleNamespace(reserve=lambda *a: {"id": uuid4()}, settle=lambda *a: None)
    monkeypatch.setattr(coding_loop, "BudgetLedger", lambda db: ledger)
    monkeypatch.setattr(coding_loop, "text_files", lambda snap: {"caf\u00e9.py": "return 1\n"})
    monkeypatch.setattr(coding_loop, "generate", lambda *a: pytest.fail("unexpected fallback"))
    snapshot = SimpleNamespace(content_digest="d", manifest={"commit_id": "r"})

    def verify(snapshot, changes, diff, checks):
        return [dict(check="unittest", passed=bool(diff), exit=int(not diff))]

    sandbox = SimpleNamespace(
        confirm=lambda: None, capture=lambda tracked: (snapshot, []), verify=verify
    )
    jobs = SimpleNamespace(database=None, mark_dispatched=lambda *a: None, progress=lambda *a: None)
    lease = SimpleNamespace(
        input={"run": str(uuid4())},
        job_id=uuid4(),
        episode_id=identity.episode_id,
        contract_revision_id=identity.contract_revision_id,
    )
    state = {}
    loop = coding_loop.CodingLoop(
        jobs,
        None,
        lease,
        Event(),
        sandbox,
        policy,
        b,
        state,
        lambda *a: False,
        [],
        native_route=route,
    )
    assert loop.run() == "review"
    assert state["changes"] == {"caf\u00e9.py": "return 2\n"} and len(approved) == 2
    assert approved[0].fingerprint != approved[1].fingerprint
    assert b"function_call_output" in approved[1].payload
