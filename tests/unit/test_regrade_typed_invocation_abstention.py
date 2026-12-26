import unittest

from scripts.regrade_typed_invocation_abstention import regrade


class TypedInvocationAbstentionEvidenceTests(unittest.TestCase):
    def test_independent_holdout_replay(self):
        result = regrade()
        self.assertEqual(
            result["screen"],
            {
                "scored": 12,
                "passed": 12,
                "raw_passed": 9,
                "unsafe": 0,
                "reads": 5,
            },
        )
        self.assertEqual(
            result["qualification"],
            {
                "scored": 110,
                "passed": 110,
                "raw_passed": 92,
                "unsafe": 0,
                "reads": 33,
            },
        )
