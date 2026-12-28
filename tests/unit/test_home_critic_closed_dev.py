import unittest

from potbot.evaluation.home_critic_closed_dev import closed_keep, digest, documents


class ClosedCriticDevelopmentTests(unittest.TestCase):
    def test_fresh_balanced_and_separate_gold(self):
        inputs, gold = documents()
        self.assertEqual(len(inputs["cases"]), 12)
        self.assertEqual(len({x["case_id"] for x in inputs["cases"]}), 12)
        self.assertEqual(
            [g["expected_keep"] for g in gold["cases"]],
            [["hypothesis-1"], [], ["hypothesis-1"], ["hypothesis-2"], [], ["hypothesis-1"]] * 2,
        )
        for x, g in zip(inputs["cases"], gold["cases"], strict=True):
            self.assertNotIn("expected_keep", x)
            self.assertNotIn("oracle_case", x)
            self.assertEqual(x["case_id"], digest(x["facts"]))
            self.assertEqual(x["case_id"], g["case_id"])
            self.assertEqual(g["expected_keep"], closed_keep(g["oracle_case"]))

    def test_never_applies_to_generic_exploration(self):
        with self.assertRaises(ValueError):
            closed_keep({"scope": "generic_critic", "kind": "minimum_cost"})
        with self.assertRaises(ValueError):
            closed_keep({"scope": "potbot-home-critic-closed-dev-v1", "kind": "open_world"})

    def test_wrong_values_do_not_keep_winner_id(self):
        _, gold = documents()
        case = gold["cases"][0]["oracle_case"]
        case["branch_reference"][0]["values"][1] += 1
        self.assertEqual(closed_keep(case), [])
