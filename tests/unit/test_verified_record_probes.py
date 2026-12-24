import json
import unittest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import ModelTarget
from potbot.evaluation.model_adapter_benchmark import AdapterPlan, document_extraction_case
from potbot.evaluation.verified_record_probes import verified_record_case
from potbot.models.model_io_adapters import (
    AnswerContract,
    adapt_input,
    adapt_output,
    graph_profile_supported,
)


class VerifiedRecordTests(unittest.TestCase):
    def test_diverse_disjoint_frozen_cases(self):
        for level in ("simple", "standard", "complex"):
            cases = [verified_record_case(level, i) for i in range(576)]
            self.assertEqual(len({c.prompt for c in cases}), 576)
            self.assertEqual(len({next(iter(c.structured.values())) for c in cases}), 576)
            self.assertTrue(all(c.accepts(json.dumps(c.structured)) for c in cases))
            self.assertNotEqual(cases[0].prompt, document_extraction_case(level, 0).prompt)
            self.assertTrue(
                set(c.prompt for c in cases[:563]).isdisjoint(c.prompt for c in cases[564:])
            )
            self.assertEqual(cases, [verified_record_case(level, i) for i in range(576)])
        self.assertIn("REVOKED", verified_record_case("complex", 0).prompt)
        self.assertIn("-OTHER", verified_record_case("complex", 0).prompt)

    def test_plan_scopes_profile_to_extraction_fixture(self):
        target = ModelTarget(
            "example",
            "example",
            "loopback_openai",
            ("synthesis",),
            "rev",
            base_url="http://127.0.0.1:8000/v1",
            max_output_tokens=64,
        )
        plan = AdapterPlan(
            target,
            "extraction",
            "complex",
            "semantic-record-v1",
            fixture="verified_record_v2",
        )
        self.assertEqual(len(plan.cases), 12)
        with self.assertRaises(InvalidInputError):
            AdapterPlan(target, "reasoning", "complex", "semantic-record-v1")
        with self.assertRaises(InvalidInputError):
            AdapterPlan(
                target,
                "reasoning",
                "complex",
                "raw-v1",
                fixture="verified_record_v2",
            )

    def test_strict_semantic_profile(self):
        c = AnswerContract("object", (("approved_quantity", "integer"), ("request_id", "string")))
        packet = adapt_input("semantic-record-v1", "example", "system", "original document", c)
        self.assertEqual(packet.user, "original document")
        self.assertIn('"approved_quantity":"integer"', packet.system)
        self.assertFalse(packet.native_json)
        self.assertFalse(graph_profile_supported("semantic-record-v1", "critic"))
        valid = '{"approved_quantity":7,"request_id":"ID"}'
        self.assertIsNotNone(adapt_output("semantic-record-v1", valid, c, finish_reason="stop"))
        for bad in (
            '{"approved_quantity":"7","request_id":"ID"}',
            '{"approved_quantity":7.0,"request_id":"ID"}',
            '{"approved_quantity":true,"request_id":"ID"}',
            '{"approved_quantity":7,"request_id":"ID","extra":0}',
            '{"approved_quantity":7,"approved_quantity":7,"request_id":"ID"}',
            "extra " + valid,
            "```json\n" + valid + "\n```",
        ):
            self.assertIsNone(adapt_output("semantic-record-v1", bad, c, finish_reason="stop"))
        self.assertIsNone(adapt_output("semantic-record-v1", valid, c, finish_reason="length"))
        with self.assertRaises(InvalidInputError):
            adapt_input(
                "semantic-record-v1", "example", "system", "task", AnswerContract("integer")
            )


if __name__ == "__main__":
    unittest.main()
