"""Model-free reusable typed selector API tests, no native admission claims."""

from __future__ import annotations

import hashlib
import json
import unittest
from dataclasses import replace

from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.controlled_selector import (
    ReviewedRewriteSource,
    RewritePlan,
    SelectionError,
    SelectorProfile,
    SelectorState,
    TypedRewriteFrame,
    VerifiedSelectorReceipt,
    accept_selection,
    build_request,
    evaluate_group,
    legal_plans,
    render,
    source_commitments,
)


def source(frame=None):
    if frame is None:
        frame = TypedRewriteFrame(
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
    return ReviewedRewriteSource(frame, *source_commitments(frame))


def profile():
    t = {
        "model": "synthetic-only",
        "grammar": "",
        "stream": False,
        "cache_prompt": False,
        "temperature": 0.7,
    }
    return SelectorProfile(canonical_json(t), content_hash(t))


def receipt(request, plan, *, intent=None):
    answer = canonical_json({"verb": plan.verb, "voice": plan.voice, "order": plan.order})
    raw = canonical_json(
        {
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": answer},
                }
            ]
        }
    )
    return VerifiedSelectorReceipt(
        request.source_sha256,
        request.attempt,
        request.request_sha256,
        request.wire_sha256,
        intent or ("%032x" % (request.attempt + 1)),
        "a" * 64,
        "b" * 64,
        "c" * 64,
        raw,
        hashlib.sha256(raw.encode()).hexdigest(),
    )


class ControlledSelectorTests(unittest.TestCase):
    def test_reviewed_exact_source_and_safe_scope(self):
        s = source()
        with self.assertRaises(SelectionError):
            ReviewedRewriteSource(s.frame, s.source_sha256, "0" * 64)
        with self.assertRaises(SelectionError):
            replace(s.frame, modal="must", quantifier="exactly", quantity=4)
        with self.assertRaises(SelectionError):
            replace(s.frame, modal="may", quantifier="exactly", quantity=4)
        with self.assertRaises(SelectionError):
            replace(s.frame, condition_text="the monitor is green unless it breaks")
        n = source(replace(s.frame, modal="must not", quantifier="at least", quantity=6))
        self.assertTrue(all(p.voice == "active" for p in legal_plans(n.frame)))
        with self.assertRaises(SelectionError):
            render(n.frame, RewritePlan(1, "passive", "time_first"))

    def test_no_source_copy_or_duplicate_and_state_replay(self):
        s, p = source(), profile()
        state = SelectorState(s.source_sha256)
        req = build_request(s, p, state)
        copy = RewritePlan(0, "active", "canonical")
        self.assertNotIn(copy, req.allowed_plans)
        self.assertEqual(json.loads(req.wire_json)["grammar"], "")
        with self.assertRaises(SelectionError):
            accept_selection(s, p, state, req, receipt(req, copy))
        chosen = RewritePlan(1, "active", "canonical")
        state, result = accept_selection(s, p, state, req, receipt(req, chosen))
        self.assertEqual(result.text, render(s.frame, chosen))
        second = build_request(s, p, state)
        self.assertNotIn(chosen, second.allowed_plans)
        self.assertEqual(len(second.allowed_plans), len(req.allowed_plans) - 1)
        with self.assertRaises(SelectionError):
            accept_selection(s, p, state, second, receipt(second, chosen))
        with self.assertRaises(SelectionError):
            accept_selection(
                s,
                p,
                state,
                second,
                receipt(second, second.allowed_plans[0], intent=state.receipts[0].intent_id),
            )

    def test_changed_prior_receipt_request_source_and_profile_fail_closed(self):
        s, p = source(), profile()
        initial = SelectorState(s.source_sha256)
        req = build_request(s, p, initial)
        state, _ = accept_selection(s, p, initial, req, receipt(req, req.allowed_plans[0]))
        second = build_request(s, p, state)
        wrong = replace(state.receipts[0], wire_sha256="0" * 64)
        with self.assertRaises(SelectionError):
            build_request(s, p, SelectorState(s.source_sha256, (wrong,)))
        with self.assertRaises(SelectionError):
            accept_selection(
                s,
                p,
                state,
                replace(
                    second,
                    allowed_plans=second.allowed_plans + (RewritePlan(0, "active", "canonical"),),
                ),
                receipt(second, second.allowed_plans[0]),
            )
        changed = source(replace(s.frame, actor="the conservator"))
        with self.assertRaises(SelectionError):
            build_request(changed, p, state)
        template = json.loads(p.template_json)
        template["grammar"] = 'root ::= "x"'
        with self.assertRaises(SelectionError):
            SelectorProfile(canonical_json(template), content_hash(template))

    def test_strict_json_extra_keys_and_bool_verb(self):
        for raw in (
            '{"verb": true,"voice":"active","order":"canonical"}',
            '{"verb":0,"verb":1,"voice":"active","order":"canonical"}',
            '{"verb":0,"voice":"active","order":"canonical","actor":"changed"}',
            'prose {"verb":1,"voice":"passive","order":"time_first"}',
        ):
            with self.subTest(raw=raw), self.assertRaises(SelectionError):
                RewritePlan.parse(raw)

    def test_eligible_choices_never_filter_style_and_edit(self):
        s, p = source(), profile()
        state = SelectorState(s.source_sha256)
        desired = (
            RewritePlan(1, "active", "canonical"),
            RewritePlan(0, "active", "condition_first"),
            RewritePlan(1, "passive", "time_first"),
        )
        rendered = {s.text}
        for selected in desired:
            req = build_request(s, p, state)
            self.assertEqual(
                req.allowed_plans,
                tuple(q for q in legal_plans(s.frame) if render(s.frame, q) not in rendered),
            )
            state, result = accept_selection(s, p, state, req, receipt(req, selected))
            rendered.add(result.text)
        outcome = evaluate_group(s, p, state)
        self.assertEqual(outcome.style_passes, 3)
        self.assertGreaterEqual(outcome.mean_word_edit, 0.20)
        self.assertTrue(outcome.passed)
        with self.assertRaises(SelectionError):
            build_request(s, p, state)

    def test_nonstrict_style_choices_remain_available_but_fail(self):
        s, p = source(), profile()
        state = SelectorState(s.source_sha256)
        for q in (
            RewritePlan(0, "passive", "canonical"),
            RewritePlan(1, "active", "canonical"),
            RewritePlan(0, "active", "time_first"),
        ):
            req = build_request(s, p, state)
            self.assertIn(q, req.allowed_plans)
            state, _ = accept_selection(s, p, state, req, receipt(req, q))
        result = evaluate_group(s, p, state)
        self.assertFalse(result.passed)
        self.assertLess(result.style_passes, 2)


if __name__ == "__main__":
    unittest.main()
