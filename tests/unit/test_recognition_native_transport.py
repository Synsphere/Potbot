"""Synthetic structural proof tests for the exact benchmark-only envelope."""

import hashlib
import json
import unittest

from potbot.domain.serialization import canonical_json
from potbot.evaluation import recognition_native_transport as t


def sha(x):
    return hashlib.sha256(x.encode()).hexdigest()


def fixture():
    messages = [
        {"role": "system", "content": t.SYSTEM},
        {"role": "user", "content": "Synthetic checklist"},
    ]
    wire = canonical_json(
        {
            "model": t.MODEL,
            "messages": messages,
            "temperature": 0,
            "seed": 839,
            "max_tokens": 128,
            "stream": False,
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False},
            "grammar": t.GRAMMAR,
            "grammar_lazy": False,
            "backend_sampling": False,
            "verbose": True,
            "reasoning_format": "none",
            "return_tokens": True,
        }
    )
    row = {"case_id": "a" * 64, "index": 0, "wire": wire, "wire_sha256": sha(wire)}
    prompt = (
        f"<|im_start|>system\n{t.SYSTEM}<|im_end|>\n<|im_start|>user\nSynthetic checklist<|im_end|>\n"
        + t.GENERATION_PROMPT
    )
    trace = (
        "print_info: EOS token = 248046 '<|im_end|>'\ntokenizer.ggml.eos_token_id u32 = 248046\n"
    )
    trace += "".join(f"print_info: EOG token = {k} '{v}'\n" for k, v in t.EOG.items())
    owner = {"binary_sha256": t.BINARY_SHA256, "birth": 1.0, "pid": 123}
    ready = {
        "phase": "owner-ready",
        "owner": owner,
        "startup_tokenizer_trace": trace,
        "startup_tokenizer_eog_proof": t._startup_trace(trace),
        "time": "2026-12-29T00:00:00+00:00",
    }
    common = {"intent_id": "1" * 32, "index": 0}
    intent = {
        "phase": "intent",
        **common,
        "case_id": row["case_id"],
        "wire_sha256": row["wire_sha256"],
        "plan_sha256": "b" * 64,
        "owner": owner,
        "prompt_sha256": sha(prompt),
        "prompt_token_ids": [11, 12],
        "time": "2026-12-29T00:00:01+00:00",
    }
    body = t.CHOICES[0]
    ids = [1, 2, t.EOS_ID]
    usage = {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}
    reply = {
        "model": t.MODEL,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": t.WRAPPER + body},
            }
        ],
        "__verbose": {
            "content": body,
            "generation_settings": {
                "grammar": t.GRAMMAR,
                "grammar_lazy": False,
                "backend_sampling": False,
                "seed": 839,
                "temperature": 0.0,
                "generation_prompt": t.GENERATION_PROMPT,
            },
            "prompt": prompt,
            "stop_type": "eos",
            "stop": True,
            "stopping_word": "",
            "truncated": False,
            "tokens": ids,
            "tokens_predicted": 3,
        },
        "usage": usage,
    }
    raw = canonical_json(reply)
    raw_return = {
        "phase": "raw-return",
        **common,
        "status": 200,
        "raw": raw,
        "raw_sha256": sha(raw),
        "time": "2026-12-29T00:00:02+00:00",
    }
    terminal = {
        "phase": "terminal",
        **common,
        "case_id": row["case_id"],
        "wire_sha256": row["wire_sha256"],
        "owner": owner,
        "answer": body,
        "usage": usage,
        "actual_native_token_ids": ids,
        "actual_prompt_sha256": sha(prompt),
        "actual_grammar": t.GRAMMAR,
        "raw_sha256": sha(raw),
        "transport_helper_sha256": t.TRANSPORT_HELPER_SHA256,
        "full_decode": {
            "request_token_ids": ids,
            "raw_response_json": canonical_json({"content": body + t.EOS_PIECE}),
        },
        "body_decode": {
            "request_token_ids": ids[:-1],
            "raw_response_json": canonical_json({"content": body}),
        },
        "time": "2026-12-29T00:00:03+00:00",
    }
    return dict(
        profile_sha256=t.PROFILE_SHA256,
        plan_sha256="b" * 64,
        row=row,
        owner_ready=ready,
        intent=intent,
        raw_return=raw_return,
        terminal=terminal,
    )


class RecognitionTransportTests(unittest.TestCase):
    def test_actual_contract_structural_only(self):
        f = fixture()
        original = f["raw_return"]["raw"]
        self.assertEqual(t.verify_exact_recognition_receipts(**f), t.CHOICES[0])
        self.assertEqual(f["raw_return"]["raw"], original)

    def mutate_reply(self, mutation):
        f = fixture()
        reply = json.loads(f["raw_return"]["raw"])
        mutation(reply)
        raw = canonical_json(reply)
        f["raw_return"].update(raw=raw, raw_sha256=sha(raw))
        f["terminal"]["raw_sha256"] = sha(raw)
        with self.assertRaises(ValueError):
            t.verify_exact_recognition_receipts(**f)

    def test_never_strip_arbitrary_wrappers(self):
        for prefix in ("", " ", "<think>real reasoning</think>\n", t.WRAPPER + t.WRAPPER):
            with self.subTest(prefix=prefix):
                self.mutate_reply(
                    lambda r, prefix=prefix: r["choices"][0]["message"].update(
                        content=prefix + t.CHOICES[0]
                    )
                )
        self.mutate_reply(lambda r: r["choices"][0]["message"].update(extra="hidden"))
        self.mutate_reply(lambda r: r["__verbose"].update(content='{"choice":"A","extra":true}'))

    def test_grammar_and_terminal_eos_fail_closed(self):
        self.mutate_reply(lambda r: r["__verbose"]["generation_settings"].update(grammar=""))
        self.mutate_reply(
            lambda r: r["__verbose"]["generation_settings"].update(backend_sampling=True)
        )
        self.mutate_reply(lambda r: r["__verbose"].update(tokens=[t.EOS_ID, 1, t.EOS_ID]))
        self.mutate_reply(lambda r: r["__verbose"].update(stop_type="limit"))

    def test_full_body_and_scope_binding(self):
        for mutate in (
            lambda f: f.update(profile_sha256="0" * 64),
            lambda f: f["terminal"]["full_decode"].update(request_token_ids=[1, 2]),
            lambda f: f["terminal"]["body_decode"].update(
                raw_response_json=canonical_json({"content": t.WRAPPER + t.CHOICES[0]})
            ),
            lambda f: f["terminal"]["body_decode"].update(request_token_ids=[True, 2]),
            lambda f: f["terminal"].update(
                owner={"pid": 999, "binary_sha256": t.BINARY_SHA256, "birth": 1.0}
            ),
            lambda f: f["intent"].update(plan_sha256="0" * 64),
            lambda f: f["owner_ready"].update(startup_tokenizer_trace="fabricated"),
        ):
            f = fixture()
            mutate(f)
            with self.assertRaises(ValueError):
                t.verify_exact_recognition_receipts(**f)

    def test_latest_stricter_advisory_never_promotes_recognition(self):
        from potbot.evaluation.offline_model_qualifications import coverage, load_catalogue

        cells = {
            (c["role"], c["difficulty"]): c
            for c in coverage(load_catalogue(), expanded=True)["cells"]
        }
        cell = cells["semantic_paraphrase_recognition", "standard"]
        self.assertEqual(cell["status"], "advisory_only")
        self.assertFalse(cell["qualifications"])
        self.assertFalse(cell["production_qualified"])
        evidence = cell["development_evidence"]
        self.assertEqual(
            (evidence["correct"], evidence["scored"], evidence["false_equivalent"]), (9, 12, 3)
        )
        self.assertFalse(evidence["qualification"])
        self.assertEqual(
            cells["semantic_paraphrase_recognition", "simple"]["development_evidence"]["correct"], 6
        )

    def test_duplicate_raw_key(self):
        f = fixture()
        raw = f["raw_return"]["raw"].replace('"model":', '"model":"qwen3.5:2b","model":', 1)
        f["raw_return"].update(raw=raw, raw_sha256=sha(raw))
        f["terminal"]["raw_sha256"] = sha(raw)
        with self.assertRaises(ValueError):
            t.verify_exact_recognition_receipts(**f)


if __name__ == "__main__":
    unittest.main()
