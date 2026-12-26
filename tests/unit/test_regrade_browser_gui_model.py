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

    def test_nemotron_single_wrong_selection_not_replayed(self):
        from scripts.regrade_browser_gui_model import ROOT

        self.assertEqual(
            regrade(
                ROOT / "benchmarks/evidence/2026-12-26-browser-gui-nemotron", expected_holdout=52
            ),
            {"pilot": 12, "holdout": 52, "verified_effects": 52, "trusted_clicks": 104},
        )
