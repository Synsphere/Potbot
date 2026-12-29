"""Synthetic native grammar contract tests; no model calls or qualification."""
from dataclasses import replace
import json
import hashlib
import unittest

from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.controlled_selector import (
    ReviewedRewriteSource, RewritePlan, SelectionError, SelectorProfile, SelectorState,
    TypedRewriteFrame, VerifiedSelectorReceipt, accept_selection, build_request,
    legal_plans, render, source_commitments,
)
from potbot.models.selector_native_grammar import (
    GrammarNativeObservation, GrammarSelectorProfile, GrammarSelectorReceipt,
    GrammarSelectorState, accept_grammar_selection, build_grammar_request,
    evaluate_grammar_group, whole_plan_grammar,
)


def setup():
    f=TypedRewriteFrame("the guide","inspect","bronze clasps","all",None,"must",
         "before","the gallery opens","if","the monitor is green")
    s=ReviewedRewriteSource(f,*source_commitments(f))
    t={"model":"synthetic-only","grammar":"","grammar_lazy":False,"backend_sampling":False,
       "stream":False,"cache_prompt":False,"temperature":.7}
    p=GrammarSelectorProfile(SelectorProfile(canonical_json(t),content_hash(t)),"d"*64)
    return s,p,GrammarSelectorState(s.source_sha256,p.profile_sha256)


def receipt(req,plan,p,answer=None):
    settings={"grammar":json.loads(req.wire_json)["grammar"],"grammar_lazy":False,"backend_sampling":False}
    raw=canonical_json({"__verbose":{"generation_settings":settings},"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant",
       "content":answer if answer is not None else canonical_json({"verb":plan.verb,"voice":plan.voice,"order":plan.order})}}]})
    n=VerifiedSelectorReceipt(req.source_sha256,req.attempt,req.request_sha256,req.wire_sha256,
        "%032x"%(req.attempt+1),"a"*64,"b"*64,"c"*64,raw,hashlib.sha256(raw.encode()).hexdigest())
    o=GrammarNativeObservation(p.native_effective_profile_sha256,n.native_terminal_sha256,
        json.loads(req.wire_json)["grammar"],False,False,content_hash(settings))
    return GrammarSelectorReceipt(n,o)


class NativeGrammarTests(unittest.TestCase):
    def test_complete_literal_grammar_has_no_recombination(self):
        plans=(RewritePlan(1,"active","canonical"),RewritePlan(0,"passive","time_first"))
        rule=whole_plan_grammar(plans)
        literals=[json.loads(x) for x in rule.removeprefix("root ::= ").strip().split(" | ")]
        self.assertEqual([json.loads(x) for x in literals],
            [{"verb":1,"voice":"active","order":"canonical"},{"verb":0,"voice":"passive","order":"time_first"}])
        self.assertNotIn(canonical_json({"verb":1,"voice":"passive","order":"time_first"}),literals)
        for bad in ((),plans+plans,(RewritePlan(True,"active","canonical"),)):
            with self.assertRaises(SelectionError): whole_plan_grammar(bad)

    def test_state_chain_excludes_source_and_previous_only(self):
        s,p,st=setup(); seen={s.text}
        wanted=(RewritePlan(1,"active","canonical"),RewritePlan(0,"active","condition_first"),RewritePlan(1,"passive","time_first"))
        for plan in wanted:
            req=build_grammar_request(s,p,st)
            self.assertEqual(req.allowed_plans,tuple(q for q in legal_plans(s.frame) if render(s.frame,q) not in seen))
            self.assertEqual(json.loads(req.wire_json)["grammar"],whole_plan_grammar(req.allowed_plans))
            for q in legal_plans(s.frame):
                if render(s.frame,q) in seen:
                    with self.assertRaises(SelectionError): accept_grammar_selection(s,p,st,req,receipt(req,q,p))
            st,selection=accept_grammar_selection(s,p,st,req,receipt(req,plan,p)); seen.add(selection.text)
        self.assertTrue(evaluate_grammar_group(s,p,st).passed)
        with self.assertRaises(SelectionError): build_grammar_request(s,p,st)

    def test_native_readback_required_verbatim(self):
        s,p,st=setup(); req=build_grammar_request(s,p,st); r=receipt(req,req.allowed_plans[0],p)
        for bad in (r.observed.grammar+" ","root ::= \"x\"\n"):
            with self.assertRaises(SelectionError): accept_grammar_selection(s,p,st,req,replace(r,observed=replace(r.observed,grammar=bad)))
        for kwargs in ({"grammar":""},{"grammar_lazy":True},{"backend_sampling":True}):
            with self.assertRaises(SelectionError): replace(r.observed,**kwargs)
        with self.assertRaises(SelectionError): accept_grammar_selection(s,p,st,req,replace(r,observed=replace(r.observed,native_effective_profile_sha256="f"*64)))
        with self.assertRaises(SelectionError): replace(r,observed=replace(r.observed,native_terminal_sha256="f"*64))
        with self.assertRaises(SelectionError): accept_grammar_selection(s,p,st,req,r.native)
        # Even matching separate observation evidence cannot replace actual raw readback.
        for changed in ({}, {"grammar":"","grammar_lazy":False,"backend_sampling":False}):
            raw=json.loads(r.native.raw_response_json)
            raw["__verbose"]["generation_settings"]=changed
            text=canonical_json(raw)
            n=replace(r.native,raw_response_json=text,raw_response_sha256=hashlib.sha256(text.encode()).hexdigest())
            with self.assertRaises(SelectionError): accept_grammar_selection(s,p,st,req,replace(r,native=n))
        with self.assertRaises(SelectionError): accept_grammar_selection(s,p,st,req,receipt(req,req.allowed_plans[0],p,answer=" "+canonical_json({"verb":req.allowed_plans[0].verb,"voice":req.allowed_plans[0].voice,"order":req.allowed_plans[0].order})))

    def test_profile_and_history_cannot_transfer(self):
        s,p,st=setup(); req=build_grammar_request(s,p,st); r=receipt(req,req.allowed_plans[0],p)
        self.assertNotEqual(req.profile_sha256,p.base.template_sha256)
        old=SelectorState(s.source_sha256)
        old_req=build_request(s,p.base,old)
        self.assertEqual(json.loads(old_req.wire_json)["grammar"],"")
        with self.assertRaises(SelectionError): accept_selection(s,p.base,old,req,r.native)
        with self.assertRaises(SelectionError): build_grammar_request(s,p,old)
        with self.assertRaises(SelectionError): build_grammar_request(s,replace(p,native_effective_profile_sha256="f"*64),st)
        st,_=accept_grammar_selection(s,p,st,req,r)
        bad=replace(r,observed=replace(r.observed,grammar=r.observed.grammar+" "))
        with self.assertRaises(SelectionError): build_grammar_request(s,p,replace(st,receipts=(bad,)))
        changed=replace(s.frame,actor="the curator")
        with self.assertRaises(SelectionError): build_grammar_request(ReviewedRewriteSource(changed,*source_commitments(changed)),p,st)

    def test_empty_envelope_is_exact_distinct_profile(self):
        s,p,st=setup(); q=replace(p,framing="qwen3-b9354-empty-envelope")
        state=GrammarSelectorState(s.source_sha256,q.profile_sha256)
        req=build_grammar_request(s,q,state); r=receipt(req,req.allowed_plans[0],q)
        raw=json.loads(r.native.raw_response_json)
        wrapper="<think>\n\n</think>\n\n"; msg=raw["choices"][0]["message"]
        native=raw["__verbose"]; native.update(content=msg["content"],stop=True,truncated=False,stop_type="eos")
        msg["content"]=wrapper+native["content"]
        settings=native["generation_settings"]; settings.update(generation_prompt="<|im_start|>assistant\n"+wrapper,
            reasoning_format="none",reasoning_in_content=False,chat_format="peg-native")
        body=canonical_json(raw)
        r=replace(r,native=replace(r.native,raw_response_json=body,raw_response_sha256=hashlib.sha256(body.encode()).hexdigest()),
                  observed=replace(r.observed,native_settings_sha256=content_hash(settings)))
        new,selection=accept_grammar_selection(s,q,state,req,r)
        self.assertEqual(new.receipts[0].native.raw_response_json,body)
        self.assertEqual(selection.plan,req.allowed_plans[0])
        with self.assertRaises(SelectionError):build_grammar_request(s,p,new)
        msg["content"]="<think>other</think>"+native["content"]
        bad=canonical_json(raw)
        with self.assertRaises(SelectionError):accept_grammar_selection(s,q,state,req,replace(r,native=replace(r.native,raw_response_json=bad,raw_response_sha256=hashlib.sha256(bad.encode()).hexdigest())))

    def test_style_not_filtered(self):
        s,p,st=setup()
        for q in (RewritePlan(0,"passive","canonical"),RewritePlan(1,"active","canonical"),RewritePlan(0,"active","time_first")):
            req=build_grammar_request(s,p,st); self.assertIn(q,req.allowed_plans)
            st,_=accept_grammar_selection(s,p,st,req,receipt(req,q,p))
        self.assertFalse(evaluate_grammar_group(s,p,st).passed)
