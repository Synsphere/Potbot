"""Reusable, bounded stateful typed rewrite selection.

The model chooses a lexical/voice/order plan, never the facts. A caller must
supply a source frame and an independently established review binding covering
its exact renderings. This module checks that binding's identity, not its
provenance. It does not infer facts from prose, attest model quality, admit a
runtime, or grant a provider. A host must independently verify actual native
owner/socket/token receipts before passing them to the state API.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from itertools import product
from typing import Any, Literal

from potbot.domain.serialization import canonical_json, content_hash

SCOPE = "bytefables-stateful-controlled-rewrite-selection/1"
SYSTEM = (
    "You are a meaning-preserving rewrite plan selector. Follow the user instruction "
    "exactly. Return only the requested JSON object, not prose."
)
Voice = Literal["active", "passive"]
Order = Literal["canonical", "time_first", "condition_first"]
LEXICON = {
    "inspect": (("inspect", "inspected"), ("examine", "examined")),
    "repair": (("repair", "repaired"), ("fix", "fixed")),
    "close": (("close", "closed"), ("shut", "shut")),
    "collect": (("collect", "collected"), ("gather", "gathered")),
    "move": (("move", "moved"), ("relocate", "relocated")),
    "discard": (("discard", "discarded"), ("dispose of", "disposed of")),
    "copy": (("copy", "copied"), ("duplicate", "duplicated")),
    "classify": (("classify", "classified"), ("categorise", "categorised")),
    "count": (("count", "counted"), ("tally", "tallied")),
    "complete": (("complete", "completed"), ("finish", "finished")),
    "notify": (("notify", "notified"), ("inform", "informed")),
    "supply": (("supply", "supplied"), ("provide", "provided")),
}
BASE_STYLES = (
    "Direct and clear. Prefer a concise active construction, with a lexical choice different from the canonical source when natural.",
    "Emphasise the temporal or conditional context; prefer a different clause placement and a recognisably different phrasing.",
    "Choose another natural construction, such as explicit passive voice with the original agent, when it remains readable. Avoid repeating earlier selections.",
)
STYLES = (
    "Direct and concise: prefer the active canonical construction with the alternative lexical verb.",
    "Emphasise context: place the time or condition clause first, rather than canonical order.",
    "Choose explicit passive voice retaining the original actor if permitted; if only active is allowed, prefer a different contextual clause first than the previous choice.",
)
_PHRASE = re.compile(r"[a-z][a-z0-9 -]{0,95}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_DAYS = frozenset(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))
_NESTED = frozenset(("if", "unless", "only", "before", "after", "must", "may", "will"))


class SelectionError(ValueError):
    """A structurally unsupported, changed or excluded selection."""


def _need(ok: bool, message: str) -> None:
    if not ok:
        raise SelectionError(message)


def _raw_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _normal(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _strict_json(raw: str) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, value in items:
            _need(k not in out, "Duplicate JSON field")
            out[k] = value
        return out

    def invalid(_: str) -> None:
        raise SelectionError("Nonfinite JSON")

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    except (TypeError, ValueError) as exc:
        raise SelectionError("Invalid JSON") from exc


def _phrase(value: str) -> None:
    _need(type(value) is str and _PHRASE.fullmatch(value) is not None, "Unsupported typed phrase")
    _need(value == value.strip() and "  " not in value, "Unsupported spacing")
    _need(not set(value.split()) & _NESTED, "Nested relation or modality is not supported")


@dataclass(frozen=True, slots=True)
class TypedRewriteFrame:
    actor: str
    action: str
    object: str
    quantifier: str
    quantity: int | None
    modal: str
    time_relation: str
    time_value: str
    condition_relation: str
    condition_text: str

    def __post_init__(self) -> None:
        _need(
            all(
                type(x) is str
                for x in (
                    self.actor,
                    self.action,
                    self.object,
                    self.quantifier,
                    self.modal,
                    self.time_relation,
                    self.time_value,
                    self.condition_relation,
                    self.condition_text,
                )
            ),
            "Typed text fields must be strings",
        )
        for value in (self.actor, self.object, self.condition_text):
            _phrase(value)
        if self.time_value not in _DAYS:
            _phrase(self.time_value)
        _need(self.actor.startswith("the ") and self.action in LEXICON, "Unsupported actor/action")
        _need(self.time_relation in ("before", "by", "after", "at"), "Unsupported time relation")
        _need(self.condition_relation in ("if", "only if", "unless"), "Unsupported condition")
        _need(
            self.quantifier in ("all", "exactly", "at least", "at most")
            and (
                self.quantity is None
                if self.quantifier == "all"
                else type(self.quantity) is int and 1 <= self.quantity <= 99
            ),
            "Unsupported quantity contract",
        )
        # Avoid the independently identified modal/quantifier scope ambiguities.
        # A trusted upstream review must still cover every specific rendering.
        _need(
            (self.modal == "must" and self.quantifier == "all")
            or (self.modal == "may" and self.quantifier == "at most")
            or self.modal == "will"
            or (self.modal == "must not" and self.condition_relation != "only if"),
            "Unsupported modal/quantity/condition combination",
        )


@dataclass(frozen=True, slots=True)
class RewritePlan:
    verb: int
    voice: Voice
    order: Order

    @classmethod
    def parse(cls, raw: str) -> RewritePlan:
        _need(type(raw) is str and 0 < len(raw) <= 256, "Bounded JSON plan required")
        value = _strict_json(raw)
        _need(
            type(value) is dict and set(value) == {"verb", "voice", "order"}, "Invalid plan fields"
        )
        _need(type(value["verb"]) is int, "Verb index must be an integer")
        _need(value["voice"] in ("active", "passive"), "Invalid voice")
        _need(value["order"] in ("canonical", "time_first", "condition_first"), "Invalid order")
        return cls(value["verb"], value["voice"], value["order"])


SOURCE_PLAN = RewritePlan(0, "active", "canonical")


def legal_plans(frame: TypedRewriteFrame) -> tuple[RewritePlan, ...]:
    orders: tuple[Order, ...] = ("canonical", "time_first")
    if frame.condition_relation != "only if":
        orders += ("condition_first",)
    voices: tuple[Voice, ...] = ("active",) if frame.modal == "must not" else ("active", "passive")
    return tuple(
        RewritePlan(i, voice, order)
        for i, voice, order in product(range(len(LEXICON[frame.action])), voices, orders)
    )


def render(frame: TypedRewriteFrame, plan: RewritePlan) -> str:
    _need(type(plan.verb) is int and plan in legal_plans(frame), "Illegal whole-plan combination")
    verb, past = LEXICON[frame.action][plan.verb]
    quantity = frame.quantifier + ("" if frame.quantity is None else f" {frame.quantity}")
    obj = quantity + " " + frame.object
    clause = (
        f"{frame.actor} {frame.modal} {verb} {obj}"
        if plan.voice == "active"
        else f"{obj} {frame.modal} be {past} by {frame.actor}"
    )
    timing = f"{frame.time_relation} {frame.time_value}"
    condition = f"{frame.condition_relation} {frame.condition_text}"
    if plan.order == "canonical":
        text = f"{clause} {timing} {condition}"
    elif plan.order == "time_first":
        text = f"{timing}, {clause} {condition}"
    else:
        text = f"{condition}, {clause} {timing}"
    return text[:1].upper() + text[1:] + "."


def source_commitments(frame: TypedRewriteFrame) -> tuple[str, str]:
    source = render(frame, SOURCE_PLAN)
    rendered = [render(frame, plan) for plan in legal_plans(frame)]
    _need(
        len(rendered) >= 6 and len({_normal(x) for x in rendered}) == len(rendered),
        "Ambiguous or insufficient renderings",
    )
    return content_hash({"frame": asdict(frame), "source": source}), content_hash(rendered)


@dataclass(frozen=True, slots=True)
class ReviewedRewriteSource:
    """Exact upstream review identity. Hashes alone do not authenticate review."""

    frame: TypedRewriteFrame
    source_sha256: str
    renderings_sha256: str

    def __post_init__(self) -> None:
        _need(
            (self.source_sha256, self.renderings_sha256) == source_commitments(self.frame),
            "Source or complete reviewed rendering set differs",
        )

    @property
    def text(self) -> str:
        return render(self.frame, SOURCE_PLAN)


@dataclass(frozen=True, slots=True)
class SelectorProfile:
    """Pinned grammar-empty native request template plus dynamic-message contract."""

    template_json: str
    template_sha256: str

    def __post_init__(self) -> None:
        _need(
            type(self.template_json) is str and 0 < len(self.template_json) <= 65536,
            "Bounded native template required",
        )
        template = _strict_json(self.template_json)
        _need(
            type(template) is dict
            and self.template_json == canonical_json(template)
            and self.template_sha256 == content_hash(template)
            and not ({"messages", "seed"} & set(template))
            and template.get("grammar") == ""
            and template.get("stream") is False
            and template.get("cache_prompt") is False
            and template.get("temperature") == 0.7,
            "Selector profile requires exact grammar-empty, nonstream native sampling template",
        )

    def body(self, prompt: str, seed: int) -> str:
        template = _strict_json(self.template_json)
        return canonical_json(
            {
                **template,
                "seed": seed,
                "messages": [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": prompt},
                ],
            }
        )


@dataclass(frozen=True, slots=True)
class SelectorRequest:
    source_sha256: str
    attempt: int
    prior_state_sha256: str
    allowed_plans: tuple[RewritePlan, ...]
    profile_sha256: str
    wire_json: str

    @property
    def wire_sha256(self) -> str:
        return _raw_sha(self.wire_json)

    @property
    def request_sha256(self) -> str:
        return content_hash({"scope": SCOPE, **asdict(self), "wire_sha256": self.wire_sha256})


@dataclass(frozen=True, slots=True)
class VerifiedSelectorReceipt:
    """Host-owned terminal evidence after separate native owner/token verification."""

    source_sha256: str
    attempt: int
    request_sha256: str
    wire_sha256: str
    intent_id: str
    owner_identity_sha256: str
    token_proof_sha256: str
    native_terminal_sha256: str
    raw_response_json: str
    raw_response_sha256: str

    def __post_init__(self) -> None:
        _need(
            type(self.attempt) is int
            and 0 <= self.attempt < 3
            and all(
                _digest(x)
                for x in (
                    self.source_sha256,
                    self.request_sha256,
                    self.wire_sha256,
                    self.owner_identity_sha256,
                    self.token_proof_sha256,
                    self.native_terminal_sha256,
                    self.raw_response_sha256,
                )
            )
            and type(self.intent_id) is str
            and re.fullmatch(r"[a-f0-9]{32}", self.intent_id) is not None
            and type(self.raw_response_json) is str
            and 0 < len(self.raw_response_json) <= 2 * 1024 * 1024,
            "Malformed verified native receipt",
        )

    @property
    def receipt_sha256(self) -> str:
        return content_hash(asdict(self))


@dataclass(frozen=True, slots=True)
class SelectorState:
    """Immutable per-family native receipt chain. Never trust caller plan history."""

    source_sha256: str
    receipts: tuple[VerifiedSelectorReceipt, ...] = ()

    def __post_init__(self) -> None:
        _need(
            _digest(self.source_sha256)
            and type(self.receipts) is tuple
            and len(self.receipts) <= 3
            and all(isinstance(r, VerifiedSelectorReceipt) for r in self.receipts),
            "Invalid immutable selector state",
        )

    @property
    def state_sha256(self) -> str:
        return content_hash(
            {
                "scope": SCOPE,
                "source_sha256": self.source_sha256,
                "receipt_sha256": [r.receipt_sha256 for r in self.receipts],
            }
        )


@dataclass(frozen=True, slots=True)
class Selection:
    plan: RewritePlan
    text: str
    word_edit: float
    style_achieved: bool
    receipt_sha256: str


@dataclass(frozen=True, slots=True)
class SelectorGroup:
    selections: tuple[Selection, ...]
    mean_word_edit: float
    style_passes: int
    passed: bool


def _word_edit(source: str, text: str) -> float:
    a = re.findall(r"[a-z0-9]+", _normal(source))
    b = re.findall(r"[a-z0-9]+", _normal(text))
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1] / max(1, len(a), len(b))


def _style(
    frame: TypedRewriteFrame, attempt: int, plan: RewritePlan, history: tuple[Selection, ...]
) -> bool:
    if attempt == 0:
        return plan.voice == "active" and plan.order == "canonical" and plan.verb != 0
    if attempt == 1:
        return plan.order in ("time_first", "condition_first")
    if any(p.voice == "passive" for p in legal_plans(frame)):
        return plan.voice == "passive"
    return plan.order in ("time_first", "condition_first") and plan.order != history[-1].plan.order


def _request(
    source: ReviewedRewriteSource,
    profile: SelectorProfile,
    state: SelectorState,
    history: tuple[Selection, ...],
) -> SelectorRequest:
    _need(
        state.source_sha256 == source.source_sha256 and len(state.receipts) == len(history) < 3,
        "Incorrect family or attempt state",
    )
    excluded = {_normal(source.text), *(_normal(x.text) for x in history)}
    choices = tuple(
        p for p in legal_plans(source.frame) if _normal(render(source.frame, p)) not in excluded
    )
    _need(bool(choices), "No eligible plan remains")
    i = len(history)
    all_plans = legal_plans(source.frame)
    lexical = [
        {"verb": k, "active_verb": q[0], "passive_participle": q[1]}
        for k, q in enumerate(LEXICON[source.frame.action])
    ]
    payload = {
        "source": source.text,
        "frame": asdict(source.frame),
        "lexical_options": lexical,
        "voice_options": sorted({p.voice for p in all_plans}),
        "order_options": sorted({p.order for p in all_plans}),
        "previous_plans": [asdict(x.plan) for x in history],
        "style": BASE_STYLES[i],
    }
    prompt = (
        "Select a meaning-preserving rewrite plan for the typed source. "
        "Only the permitted verb, voice and order may change; all typed facts remain exact. "
        "Return exactly one JSON object with keys verb (integer), voice (one permitted value), and order "
        "(one permitted value). Do not return prose or additional fields. "
        "Avoid duplicate prior plans and exact copying. Choose a natural reading for the requested style.\n"
        + canonical_json(payload)
        + "\n"
        + STYLES[i]
        + "\nAllowed complete plan objects for this turn (choose freely among them, exactly once): "
        + canonical_json([asdict(p) for p in choices])
        + "\nThe source copy and previous accepted rendered choices are excluded. No further filtering is applied."
    )
    return SelectorRequest(
        source.source_sha256,
        i,
        state.state_sha256,
        choices,
        profile.template_sha256,
        profile.body(prompt, 4200 + i),
    )


def _accept(
    source: ReviewedRewriteSource,
    request: SelectorRequest,
    receipt: VerifiedSelectorReceipt,
    state: SelectorState,
    history: tuple[Selection, ...],
) -> Selection:
    _need(
        receipt.source_sha256 == request.source_sha256 == source.source_sha256
        and receipt.attempt == request.attempt
        and receipt.request_sha256 == request.request_sha256
        and receipt.wire_sha256 == request.wire_sha256
        and receipt.raw_response_sha256 == _raw_sha(receipt.raw_response_json)
        and _digest(receipt.owner_identity_sha256)
        and _digest(receipt.token_proof_sha256)
        and _digest(receipt.native_terminal_sha256)
        and re.fullmatch(r"[a-f0-9]{32}", receipt.intent_id) is not None
        and receipt.intent_id not in {r.intent_id for r in state.receipts},
        "Native verified receipt differs or repeats an existing intent",
    )
    raw = _strict_json(receipt.raw_response_json)
    try:
        choices = raw["choices"]
        _need(
            type(choices) is list
            and len(choices) == 1
            and choices[0]["index"] == 0
            and choices[0]["finish_reason"] == "stop"
            and choices[0]["message"]["role"] == "assistant",
            "Unsupported native terminal",
        )
        plan = RewritePlan.parse(choices[0]["message"]["content"])
    except (KeyError, TypeError, IndexError) as exc:
        raise SelectionError("Invalid native reply shape") from exc
    _need(plan in request.allowed_plans, "Plan is not an eligible whole triple")
    text = render(source.frame, plan)
    _need(
        _normal(text) not in {_normal(source.text), *(_normal(x.text) for x in history)},
        "Source copy or repeated render",
    )
    return Selection(
        plan,
        text,
        _word_edit(source.text, text),
        _style(source.frame, request.attempt, plan, history),
        receipt.receipt_sha256,
    )


def _replay(
    source: ReviewedRewriteSource, profile: SelectorProfile, state: SelectorState
) -> tuple[Selection, ...]:
    _need(
        state.source_sha256 == source.source_sha256 and len(state.receipts) <= 3,
        "State is outside the reviewed source family",
    )
    history: tuple[Selection, ...] = ()
    for i, receipt in enumerate(state.receipts):
        previous = SelectorState(source.source_sha256, state.receipts[:i])
        request = _request(source, profile, previous, history)
        history += (_accept(source, request, receipt, previous, history),)
    return history


def build_request(
    source: ReviewedRewriteSource, profile: SelectorProfile, state: SelectorState
) -> SelectorRequest:
    """Pure dynamic exact wire; no external dispatch or fallback."""
    return _request(source, profile, state, _replay(source, profile, state))


def accept_selection(
    source: ReviewedRewriteSource,
    profile: SelectorProfile,
    state: SelectorState,
    request: SelectorRequest,
    receipt: VerifiedSelectorReceipt,
) -> tuple[SelectorState, Selection]:
    """Only one eligible whole triple can extend the immutable family state."""
    history = _replay(source, profile, state)
    _need(request == _request(source, profile, state, history), "Tampered dynamic request")
    result = _accept(source, request, receipt, state, history)
    return SelectorState(state.source_sha256, state.receipts + (receipt,)), result


def evaluate_group(
    source: ReviewedRewriteSource, profile: SelectorProfile, state: SelectorState
) -> SelectorGroup:
    """No style/edit eligibility filter: only measured model choices are graded."""
    history = _replay(source, profile, state)
    _need(len(history) == 3, "Complete three unique, meaning-safe attempts required")
    mean = sum(x.word_edit for x in history) / 3
    styles = sum(x.style_achieved for x in history)
    return SelectorGroup(history, mean, styles, styles >= 2 and mean >= 0.20)
