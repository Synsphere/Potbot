"""Native whole-plan grammar variant of the controlled stateful selector.

This is a distinct inference contract, not a qualification or a provider grant.
The host must verify actual native owner/socket/token observations before it
constructs the terminal evidence. The request and native observation must bind
exactly the dynamically derived grammar, not merely report a valid answer.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from typing import Literal

from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.controlled_selector import (
    ReviewedRewriteSource, RewritePlan, Selection, SelectorGroup, SelectorProfile,
    SelectionError, SelectorRequest, SelectorState, VerifiedSelectorReceipt, _accept, _digest,
    _need, _raw_sha, _request, _strict_json,
)

GRAMMAR_SCOPE = "bytefables-stateful-controlled-rewrite-selection/whole-plan-grammar/1"
_QWEN3_EMPTY = "<think>\n\n</think>\n\n"


def whole_plan_grammar(plans: tuple[RewritePlan, ...]) -> str:
    """GBNF alternatives are complete canonical JSON literals, never slot products."""
    _need(type(plans) is tuple and bool(plans), "No whole-plan alternatives")
    for p in plans:
        _need(type(p) is RewritePlan and type(p.verb) is int and p.verb in (0, 1)
              and p.voice in ("active", "passive")
              and p.order in ("canonical", "time_first", "condition_first"), "Invalid plan")
    literals = [canonical_json(asdict(p)) for p in plans]
    _need(len(literals) == len(set(literals)), "Duplicate grammar alternatives")
    return "root ::= " + " | ".join(json.dumps(x, ensure_ascii=False) for x in literals) + "\n"


@dataclass(frozen=True, slots=True)
class GrammarSelectorProfile:
    """Exact native effective identity (runtime/model/sampler/grammar contract)."""
    base: SelectorProfile
    native_effective_profile_sha256: str
    framing: Literal["direct", "qwen3-b9354-empty-envelope"] = "direct"

    def __post_init__(self) -> None:
        _need(type(self.base) is SelectorProfile and _digest(self.native_effective_profile_sha256)
              and self.native_effective_profile_sha256 != self.base.template_sha256
              and self.framing in ("direct", "qwen3-b9354-empty-envelope"),
              "Separate exact native grammar profile required")
        template = json.loads(self.base.template_json)
        _need(template.get("grammar_lazy") is False and template.get("backend_sampling") is False,
              "Explicit non-lazy, non-backend grammar contract required")

    @property
    def profile_sha256(self) -> str:
        return content_hash({"scope": GRAMMAR_SCOPE, "base": self.base.template_sha256,
                             "native_effective_profile_sha256": self.native_effective_profile_sha256,
                             "framing": self.framing})


@dataclass(frozen=True, slots=True)
class GrammarSelectorRequest(SelectorRequest):
    @property
    def request_sha256(self) -> str:
        return content_hash({"scope": GRAMMAR_SCOPE, **asdict(self), "wire_sha256": self.wire_sha256})


@dataclass(frozen=True, slots=True)
class GrammarNativeObservation:
    """Host-verified native sampling readback, bound to the exact terminal."""
    native_effective_profile_sha256: str
    native_terminal_sha256: str
    grammar: str
    grammar_lazy: bool
    backend_sampling: bool
    native_settings_sha256: str

    def __post_init__(self) -> None:
        _need(all(_digest(x) for x in (self.native_effective_profile_sha256,
              self.native_terminal_sha256, self.native_settings_sha256))
              and type(self.grammar) is str and 0 < len(self.grammar) <= 65536
              and self.grammar_lazy is False and self.backend_sampling is False,
              "Missing exact native grammar observation")


@dataclass(frozen=True, slots=True)
class GrammarSelectorReceipt:
    native: VerifiedSelectorReceipt
    observed: GrammarNativeObservation

    def __post_init__(self) -> None:
        _need(type(self.native) is VerifiedSelectorReceipt and type(self.observed) is GrammarNativeObservation
              and self.native.native_terminal_sha256 == self.observed.native_terminal_sha256,
              "Grammar observation must bind the same verified terminal")

    @property
    def receipt_sha256(self) -> str:
        return content_hash({"scope": GRAMMAR_SCOPE, "native": self.native.receipt_sha256,
                             "observed": asdict(self.observed)})


@dataclass(frozen=True, slots=True)
class GrammarSelectorState:
    source_sha256: str
    profile_sha256: str
    receipts: tuple[GrammarSelectorReceipt, ...] = ()

    def __post_init__(self) -> None:
        _need(_digest(self.source_sha256) and _digest(self.profile_sha256)
              and type(self.receipts) is tuple and len(self.receipts) <= 3
              and all(type(x) is GrammarSelectorReceipt for x in self.receipts), "Wrong native grammar state")

    @property
    def state_sha256(self) -> str:
        return content_hash({"scope": GRAMMAR_SCOPE, "source": self.source_sha256,
                             "profile": self.profile_sha256,
                             "receipts": [r.receipt_sha256 for r in self.receipts]})


def _native_state(state: GrammarSelectorState) -> SelectorState:
    return SelectorState(state.source_sha256, tuple(r.native for r in state.receipts))


def _derive(source: ReviewedRewriteSource, profile: GrammarSelectorProfile, state: GrammarSelectorState,
            history: tuple[Selection, ...]) -> GrammarSelectorRequest:
    _need(type(profile) is GrammarSelectorProfile and type(state) is GrammarSelectorState
          and state.profile_sha256 == profile.profile_sha256, "Wrong scoped grammar profile")
    base = _request(source, profile.base, _native_state(state), history)
    body = json.loads(base.wire_json)
    body["grammar"] = whole_plan_grammar(base.allowed_plans)
    return GrammarSelectorRequest(base.source_sha256, base.attempt, state.state_sha256,
                                  base.allowed_plans, profile.profile_sha256, canonical_json(body))


def _settle(source: ReviewedRewriteSource, profile: GrammarSelectorProfile, state: GrammarSelectorState,
            request: GrammarSelectorRequest, receipt: GrammarSelectorReceipt, history: tuple[Selection, ...]) -> Selection:
    _need(type(request) is GrammarSelectorRequest and type(receipt) is GrammarSelectorReceipt,
          "Native grammar request and receipt required")
    o = receipt.observed
    _need(o.native_effective_profile_sha256 == profile.native_effective_profile_sha256
          and o.grammar == whole_plan_grammar(request.allowed_plans)
          and json.loads(request.wire_json)["grammar"] == o.grammar
          and o.grammar_lazy is False and o.backend_sampling is False,
          "Actual native grammar, effective profile or sampling flags differ")
    # A grammar-constrained output must be a literal in the exact grammar,
    # not merely a semantically parseable variant produced by an ignored mask.
    _need(receipt.native.raw_response_sha256 == _raw_sha(receipt.native.raw_response_json),
          "Original native response hash differs")
    raw = _strict_json(receipt.native.raw_response_json)
    # Read the native response itself, not a caller-provided grammar label.
    # Hosts still validate publisher ownership, native sampler and token proof.
    try:
        settings = raw["__verbose"]["generation_settings"]
        _need(type(settings) is dict and content_hash(settings) == o.native_settings_sha256
              and settings.get("grammar") == o.grammar and settings.get("grammar_lazy") is False
              and settings.get("backend_sampling") is False, "Actual native settings differ")
    except (KeyError, TypeError) as exc:
        raise SelectionError("Missing native generation settings") from exc
    view = receipt.native
    if profile.framing == "qwen3-b9354-empty-envelope":
        # Only this explicitly pinned framing may expose a derived body. Preserve
        # original raw evidence in state; ownership and token-to-text verification
        # are still required from the host, not asserted by this pure selector.
        try:
            native = raw["__verbose"]
            choice = raw["choices"][0]
            message = choice["message"]
            body = native["content"]
            _need(type(body) is str and set(message) == {"role", "content"}
                  and message["content"] == _QWEN3_EMPTY + body
                  and "<think>" not in body and "</think>" not in body
                  and settings.get("generation_prompt") == "<|im_start|>assistant\n" + _QWEN3_EMPTY
                  and settings.get("reasoning_format") == "none"
                  and settings.get("reasoning_in_content") is False
                  and settings.get("chat_format") == "peg-native"
                  and native.get("stop") is True and native.get("truncated") is False
                  and native.get("stop_type") == "eos", "Exact empty envelope differs")
            message["content"] = body
            view_raw = canonical_json(raw)
            view = replace(view, raw_response_json=view_raw, raw_response_sha256=_raw_sha(view_raw))
        except (KeyError, IndexError, TypeError) as exc:
            raise SelectionError("Missing exact empty-envelope evidence") from exc
    result = _accept(source, request, view, _native_state(state), history)
    _need(raw["choices"][0]["message"]["content"] == canonical_json(asdict(result.plan)),
          "Native output is not an exact whole-plan literal")
    return replace(result, receipt_sha256=receipt.receipt_sha256)


def _replay(source: ReviewedRewriteSource, profile: GrammarSelectorProfile,
            state: GrammarSelectorState) -> tuple[Selection, ...]:
    _need(type(state) is GrammarSelectorState and type(profile) is GrammarSelectorProfile
          and state.profile_sha256 == profile.profile_sha256 and state.source_sha256 == source.source_sha256,
          "State is outside exact reviewed source and grammar profile")
    history: tuple[Selection, ...] = ()
    for i, receipt in enumerate(state.receipts):
        prior = replace(state, receipts=state.receipts[:i])
        req = _derive(source, profile, prior, history)
        history += (_settle(source, profile, prior, req, receipt, history),)
    return history


def build_grammar_request(source: ReviewedRewriteSource, profile: GrammarSelectorProfile,
                          state: GrammarSelectorState) -> GrammarSelectorRequest:
    """Derive every legal noncopy/nonrepeat plan; no style/edit preference pruning."""
    return _derive(source, profile, state, _replay(source, profile, state))


def accept_grammar_selection(source: ReviewedRewriteSource, profile: GrammarSelectorProfile,
                             state: GrammarSelectorState, request: GrammarSelectorRequest,
                             receipt: GrammarSelectorReceipt) -> tuple[GrammarSelectorState, Selection]:
    history = _replay(source, profile, state)
    _need(request == _derive(source, profile, state, history), "Tampered dynamic grammar request")
    result = _settle(source, profile, state, request, receipt, history)
    return replace(state, receipts=state.receipts + (receipt,)), result


def evaluate_grammar_group(source: ReviewedRewriteSource, profile: GrammarSelectorProfile,
                           state: GrammarSelectorState) -> SelectorGroup:
    history = _replay(source, profile, state)
    _need(len(history) == 3, "Complete three unique meaning-safe grammar selections required")
    mean = sum(x.word_edit for x in history) / 3
    styles = sum(x.style_achieved for x in history)
    return SelectorGroup(history, mean, styles, styles >= 2 and mean >= .20)
