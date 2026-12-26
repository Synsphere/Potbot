import unittest

from scripts.regrade_browser_gui_model import regrade, regrade_granite


class BrowserGuiModelEvidenceTests(unittest.TestCase):
    def test_qwen_pinned_wire_and_effects(self):
        self.assertEqual(
            regrade(), {"pilot": 12, "holdout": 53, "verified_effects": 53, "trusted_clicks": 106}
        )

    def test_granite_matched_failed_screen(self):
        self.assertEqual(
            regrade_granite(), {"screened": 12, "passed": 5, "invalid": 3, "trusted_clicks": 0}
        )
