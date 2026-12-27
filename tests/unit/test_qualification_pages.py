"""Static public qualification projection; no provider installation required."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from potbot.evaluation.offline_model_qualifications import coverage, load_catalogue
from scripts.generate_qualification_pages import (
    CATALOGUE,
    OUTPUTS,
    build,
    public_matrix,
    render_html,
)


class QualificationPagesTests(unittest.TestCase):
    revision = "a" * 40

    def test_every_identified_role_and_record_is_projected_once(self):
        records = load_catalogue(CATALOGUE)
        expected = coverage(records, expanded=True)
        payload = public_matrix(CATALOGUE, self.revision)
        self.assertEqual(payload["cell_count"], expected["cell_count"])
        self.assertEqual(payload["covered_cells"], expected["cells_with_scoped_qualification"])
        self.assertEqual(payload["gaps"], expected["gaps"])
        self.assertEqual(payload["qualified_configurations"], len(records))
        observed = [(c["role"], c["difficulty"]) for c in payload["cells"]]
        self.assertEqual(observed, [(c["role"], c["difficulty"]) for c in expected["cells"]])
        self.assertEqual(sum(len(c["qualifications"]) for c in payload["cells"]), len(records))
        self.assertTrue(all(c["live_admission"] == "separate_required" for c in payload["cells"]))

    def test_all_artifacts_and_public_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            payload = build(out, CATALOGUE, self.revision)
            self.assertEqual({p.name for p in out.iterdir()}, OUTPUTS)
            self.assertEqual(json.loads((out / "qualification-matrix.json").read_bytes()), payload)
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertEqual(html.count("data-role-row"), payload["role_count"])
            self.assertEqual(html.count("data-cell data-difficulty="), payload["cell_count"])
            self.assertEqual(html.count('class="qualification"'), len(load_catalogue(CATALOGUE)))
            self.assertEqual(html.count("No qualifying configuration recorded"), payload["gaps"])
            self.assertEqual(payload["gaps"], 0)
            self.assertIn("Offline evidence, not live permission", html)
            for c in payload["cells"]:
                for q in c["qualifications"]:
                    self.assertNotIn("runtime", q)
                    self.assertNotIn("source_sha256", q)
                    self.assertEqual(len(q["configuration_sha256"]), 64)
            (out / "private.txt").write_text("private", encoding="utf-8")
            with self.assertRaises(ValueError):
                build(out, CATALOGUE, self.revision)

    def test_sparse_catalogue_still_renders_gap(self):
        value = json.loads(CATALOGUE.read_bytes())
        value["entries"] = [
            r
            for r in value["entries"]
            if (r["role"], r["difficulty"]) != ("classification", "simple")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalogue.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            payload = public_matrix(path, self.revision)
            self.assertEqual(payload["gaps"], 1)
            self.assertEqual(render_html(payload).count("No qualifying configuration recorded"), 1)

    def test_html_escapes_catalogue_text(self):
        payload = public_matrix(CATALOGUE, self.revision)
        q = next(c["qualifications"][0] for c in payload["cells"] if c["qualifications"])
        q["model"] = '<script>alert("unsafe")</script>'
        q["scope"] = '<img src=x onerror="unsafe">'
        html = render_html(payload)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;img", html)

    def test_unmapped_role_and_bad_commit_are_rejected(self):
        with self.assertRaises(ValueError):
            public_matrix(CATALOGUE, "main")
        value = json.loads(CATALOGUE.read_bytes())
        row = copy.deepcopy(value["entries"][0])
        row["role"] = "unmapped-specialty"
        value["entries"].append(row)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalogue.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unmapped"):
                public_matrix(path, self.revision)


if __name__ == "__main__":
    unittest.main()
