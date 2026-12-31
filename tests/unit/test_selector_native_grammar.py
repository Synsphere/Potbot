"""Synthetic native grammar contract tests; no model calls or qualification."""

import hashlib
import json
import unittest
from dataclasses import replace
from itertools import permutations

from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.controlled_selector import (
    ReviewedRewriteSource,
    RewritePlan,
    SelectionError,
    SelectorProfile,
    SelectorState,
    TypedRewriteFrame,
    VerifiedSelectorReceipt,
    _word_edit,
    accept_selection,
    build_request,
    legal_plans,
    render,
    source_commitments,
)
from potbot.models.selector_native_grammar import (
    GrammarNativeObservation,
    GrammarSelectorProfile,
    GrammarSelectorReceipt,
    GrammarSelectorState,
    accept_grammar_selection,
    build_grammar_request,
    evaluate_grammar_group,
    observed_grammar_choice_counts,
    whole_plan_grammar,
)


def setup():
    f = TypedRewriteFrame(
        "the guide",
        "inspect",
        "bronze clasps",
        "all",
        None,
        "must",
        "before",
        "the gallery opens",
        "if",
        "the monitor is green",
    )
    s = ReviewedRewriteSource(f, *source_commitments(f))
    t = {
        "model": "synthetic-only",
        "grammar": "",
        "grammar_lazy": False,
        "backend_sampling": False,
        "stream": False,
        "cache_prompt": False,
        "temperature": 0.7,
    }
    p = GrammarSelectorProfile(SelectorProfile(canonical_json(t), content_hash(t)), "d" * 64)
    return s, p, GrammarSelectorState(s.source_sha256, p.profile_sha256)


def receipt(req, plan, p, answer=None):
    settings = {
        "grammar": json.loads(req.wire_json)["grammar"],
        "grammar_lazy": False,
        "backend_sampling": False,
    }
    raw = canonical_json(
        {
            "__verbose": {"generation_settings": settings},
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": answer
                        if answer is not None
                        else canonical_json(
                            {"verb": plan.verb, "voice": plan.voice, "order": plan.order}
                        ),
                    },
                }
            ],
        }
    )
    n = VerifiedSelectorReceipt(
        req.source_sha256,
        req.attempt,
        req.request_sha256,
        req.wire_sha256,
        "%032x" % (req.attempt + 1),
        "a" * 64,
        "b" * 64,
        "c" * 64,
        raw,
        hashlib.sha256(raw.encode()).hexdigest(),
    )
    o = GrammarNativeObservation(
        p.native_effective_profile_sha256,
        n.native_terminal_sha256,
        json.loads(req.wire_json)["grammar"],
        False,
        False,
        content_hash(settings),
    )
    return GrammarSelectorReceipt(n, o)


class NativeGrammarTests(unittest.TestCase):
    def test_complete_literal_grammar_has_no_recombination(self):
        plans = (RewritePlan(1, "active", "canonical"), RewritePlan(0, "passive", "time_first"))
        rule = whole_plan_grammar(plans)
        literals = [json.loads(x) for x in rule.removeprefix("root ::= ").strip().split(" | ")]
        self.assertEqual(
            [json.loads(x) for x in literals],
            [
                {"verb": 1, "voice": "active", "order": "canonical"},
                {"verb": 0, "voice": "passive", "order": "time_first"},
            ],
        )
        self.assertNotIn(
            canonical_json({"verb": 1, "voice": "passive", "order": "time_first"}), literals
        )
        for bad in ((), plans + plans, (RewritePlan(True, "active", "canonical"),)):
            with self.assertRaises(SelectionError):
                whole_plan_grammar(bad)

    def test_state_chain_excludes_source_and_previous_only(self):
        s, p, st = setup()
        seen = {s.text}
        wanted = (
            RewritePlan(1, "active", "canonical"),
            RewritePlan(0, "active", "condition_first"),
            RewritePlan(1, "passive", "time_first"),
        )
        for plan in wanted:
            req = build_grammar_request(s, p, st)
            self.assertEqual(
                req.allowed_plans,
                tuple(q for q in legal_plans(s.frame) if render(s.frame, q) not in seen),
            )
            self.assertEqual(
                json.loads(req.wire_json)["grammar"], whole_plan_grammar(req.allowed_plans)
            )
            for q in legal_plans(s.frame):
                if render(s.frame, q) in seen:
                    with self.assertRaises(SelectionError):
                        accept_grammar_selection(s, p, st, req, receipt(req, q, p))
            st, selection = accept_grammar_selection(s, p, st, req, receipt(req, plan, p))
            seen.add(selection.text)
        self.assertTrue(evaluate_grammar_group(s, p, st).passed)
        with self.assertRaises(SelectionError):
            build_grammar_request(s, p, st)

    def test_native_readback_required_verbatim(self):
        s, p, st = setup()
        req = build_grammar_request(s, p, st)
        r = receipt(req, req.allowed_plans[0], p)
        for bad in (r.observed.grammar + " ", 'root ::= "x"\n'):
            with self.assertRaises(SelectionError):
                accept_grammar_selection(
                    s, p, st, req, replace(r, observed=replace(r.observed, grammar=bad))
                )
        for kwargs in ({"grammar": ""}, {"grammar_lazy": True}, {"backend_sampling": True}):
            with self.assertRaises(SelectionError):
                replace(r.observed, **kwargs)
        with self.assertRaises(SelectionError):
            accept_grammar_selection(
                s,
                p,
                st,
                req,
                replace(r, observed=replace(r.observed, native_effective_profile_sha256="f" * 64)),
            )
        with self.assertRaises(SelectionError):
            replace(r, observed=replace(r.observed, native_terminal_sha256="f" * 64))
        with self.assertRaises(SelectionError):
            accept_grammar_selection(s, p, st, req, r.native)
        # Even matching separate observation evidence cannot replace actual raw readback.
        for changed in ({}, {"grammar": "", "grammar_lazy": False, "backend_sampling": False}):
            raw = json.loads(r.native.raw_response_json)
            raw["__verbose"]["generation_settings"] = changed
            text = canonical_json(raw)
            n = replace(
                r.native,
                raw_response_json=text,
                raw_response_sha256=hashlib.sha256(text.encode()).hexdigest(),
            )
            with self.assertRaises(SelectionError):
                accept_grammar_selection(s, p, st, req, replace(r, native=n))
        with self.assertRaises(SelectionError):
            accept_grammar_selection(
                s,
                p,
                st,
                req,
                receipt(
                    req,
                    req.allowed_plans[0],
                    p,
                    answer=" "
                    + canonical_json(
                        {
                            "verb": req.allowed_plans[0].verb,
                            "voice": req.allowed_plans[0].voice,
                            "order": req.allowed_plans[0].order,
                        }
                    ),
                ),
            )

    def test_profile_and_history_cannot_transfer(self):
        s, p, st = setup()
        req = build_grammar_request(s, p, st)
        r = receipt(req, req.allowed_plans[0], p)
        self.assertNotEqual(req.profile_sha256, p.base.template_sha256)
        old = SelectorState(s.source_sha256)
        old_req = build_request(s, p.base, old)
        self.assertEqual(json.loads(old_req.wire_json)["grammar"], "")
        with self.assertRaises(SelectionError):
            accept_selection(s, p.base, old, req, r.native)
        with self.assertRaises(SelectionError):
            build_grammar_request(s, p, old)
        with self.assertRaises(SelectionError):
            build_grammar_request(s, replace(p, native_effective_profile_sha256="f" * 64), st)
        st, _ = accept_grammar_selection(s, p, st, req, r)
        bad = replace(r, observed=replace(r.observed, grammar=r.observed.grammar + " "))
        with self.assertRaises(SelectionError):
            build_grammar_request(s, p, replace(st, receipts=(bad,)))
        changed = replace(s.frame, actor="the curator")
        with self.assertRaises(SelectionError):
            build_grammar_request(
                ReviewedRewriteSource(changed, *source_commitments(changed)), p, st
            )

    def test_empty_envelope_is_exact_distinct_profile(self):
        s, p, st = setup()
        q = replace(p, framing="qwen3-b9354-empty-envelope")
        state = GrammarSelectorState(s.source_sha256, q.profile_sha256)
        req = build_grammar_request(s, q, state)
        r = receipt(req, req.allowed_plans[0], q)
        raw = json.loads(r.native.raw_response_json)
        wrapper = "<think>\n\n</think>\n\n"
        msg = raw["choices"][0]["message"]
        native = raw["__verbose"]
        native.update(content=msg["content"], stop=True, truncated=False, stop_type="eos")
        msg["content"] = wrapper + native["content"]
        settings = native["generation_settings"]
        settings.update(
            generation_prompt="<|im_start|>assistant\n" + wrapper,
            reasoning_format="none",
            reasoning_in_content=False,
            chat_format="peg-native",
        )
        body = canonical_json(raw)
        r = replace(
            r,
            native=replace(
                r.native,
                raw_response_json=body,
                raw_response_sha256=hashlib.sha256(body.encode()).hexdigest(),
            ),
            observed=replace(r.observed, native_settings_sha256=content_hash(settings)),
        )
        new, selection = accept_grammar_selection(s, q, state, req, r)
        self.assertEqual(new.receipts[0].native.raw_response_json, body)
        self.assertEqual(selection.plan, req.allowed_plans[0])
        with self.assertRaises(SelectionError):
            build_grammar_request(s, p, new)
        msg["content"] = "<think>other</think>" + native["content"]
        bad = canonical_json(raw)
        with self.assertRaises(SelectionError):
            accept_grammar_selection(
                s,
                q,
                state,
                req,
                replace(
                    r,
                    native=replace(
                        r.native,
                        raw_response_json=bad,
                        raw_response_sha256=hashlib.sha256(bad.encode()).hexdigest(),
                    ),
                ),
            )

    def test_style_not_filtered(self):
        s, p, st = setup()
        for q in (
            RewritePlan(0, "passive", "canonical"),
            RewritePlan(1, "active", "canonical"),
            RewritePlan(0, "active", "time_first"),
        ):
            req = build_grammar_request(s, p, st)
            self.assertIn(q, req.allowed_plans)
            st, _ = accept_grammar_selection(s, p, st, req, receipt(req, q, p))
        self.assertFalse(evaluate_grammar_group(s, p, st).passed)


class PresentationTests(unittest.TestCase):
    def test_render_modes_preserve_complete_choices_and_distinct_identity(self):
        source, base, state = setup()
        original = build_grammar_request(source, base, state)
        modes = ("render-aware", "style-priority-render-aware", "feasibility-preserving")
        identities = {base.profile_sha256}
        for mode in modes:
            p = replace(base, presentation=mode)
            self.assertNotIn(p.profile_sha256, identities)
            identities.add(p.profile_sha256)
            with self.assertRaises(SelectionError):
                build_grammar_request(source, p, state)
            st = GrammarSelectorState(source.source_sha256, p.profile_sha256)
            request = build_grammar_request(source, p, st)
            payload = json.loads(request.wire_json)
            self.assertEqual(payload["grammar"], whole_plan_grammar(request.allowed_plans))
            for plan in request.allowed_plans:
                self.assertIn(
                    canonical_json(
                        {
                            "plan": {"verb": plan.verb, "voice": plan.voice, "order": plan.order},
                            "rendered": render(source.frame, plan),
                        }
                    ),
                    payload["messages"][1]["content"],
                )
            if mode != "feasibility-preserving":
                self.assertEqual(request.allowed_plans, original.allowed_plans)
                self.assertIn("No further filtering is applied.", payload["messages"][1]["content"])
            else:
                self.assertIn("at least one completion", payload["messages"][1]["content"])

    def test_feasibility_retains_every_viable_prefix_and_rejects_nonviable(self):
        source, base, _ = setup()
        frames = (
            source.frame,
            replace(source.frame, modal="must not"),
            replace(source.frame, modal="will", condition_relation="only if"),
        )
        p = replace(base, presentation="feasibility-preserving")
        singleton = 0
        multi = 0
        excluded = 0
        for frame in frames:
            src = ReviewedRewriteSource(frame, *source_commitments(frame))
            allowed = [x for x in legal_plans(frame) if render(frame, x) != src.text]
            edits = {x: _word_edit(src.text, render(frame, x)) for x in allowed}
            good = []
            for x, y, z in permutations(allowed, 3):
                styles = (
                    x.voice == "active" and x.order == "canonical" and x.verb != 0,
                    y.order in ("time_first", "condition_first"),
                    z.voice == "passive"
                    if frame.modal != "must not"
                    else z.order in ("time_first", "condition_first") and z.order != y.order,
                )
                if sum(styles) >= 2 and sum(edits[q] for q in (x, y, z)) / 3 >= 0.20:
                    good.append((x, y, z))

            def walk(st, prefix, src=src, allowed=allowed, good=good):
                nonlocal singleton, multi, excluded
                i = len(prefix)
                req = build_grammar_request(src, p, st)
                expect = tuple(
                    x for x in allowed if any(t[:i] == prefix and t[i] == x for t in good)
                )
                self.assertEqual(req.allowed_plans, expect)
                if len(expect) == 1:
                    singleton += 1
                else:
                    multi += 1
                for x in allowed:
                    if x not in expect and x not in prefix:
                        with self.assertRaises(SelectionError):
                            accept_grammar_selection(src, p, st, req, receipt(req, x, p))
                        excluded += 1
                        break
                for x in expect if i < 2 else expect[:1]:
                    nxt, _ = accept_grammar_selection(src, p, st, req, receipt(req, x, p))
                    if i < 2:
                        walk(nxt, prefix + (x,))
                    else:
                        self.assertTrue(evaluate_grammar_group(src, p, nxt).passed)
                        counts = observed_grammar_choice_counts(src, p, nxt)
                        self.assertEqual(counts[-1], len(expect))
                        self.assertEqual(len(counts), 3)

            walk(GrammarSelectorState(src.source_sha256, p.profile_sha256), ())
        self.assertGreater(singleton, 0)
        self.assertGreater(multi, 0)
        self.assertGreater(excluded, 0)
