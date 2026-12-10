import json
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from typer.testing import CliRunner

from src.map_openreview_profiles import app


class TopReviewerMappingTest(TestCase):
    def setUp(self):
        self.runner = CliRunner()
        workdir = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(workdir))
        self.key = "Zoe Reviewer|Example University, Example University"
        self.top_row = {
            "name": "Zoe Reviewer",
            "institution": "Example University, Example University",
            "recognized": "2",
            "reviewed": "4",
            "percentage": "50",
        }
        tied_row = {**self.top_row, "name": "Ada Reviewer"}
        raw_file = Path("data/raw/2026_08.json")
        raw_file.parent.mkdir(parents=True)
        raw_file.write_text(json.dumps([tied_row, self.top_row]), encoding="utf-8")

        metrics_file = Path("data/metrics/reviewers_2026_08.json")
        metrics_file.parent.mkdir()
        metrics_file.write_text(
            json.dumps([{**self.top_row, "institution": "Example University"}]),
            encoding="utf-8",
        )

    def write_results(self, category, profiles):
        results = {
            "metadata": {
                "total_processed": 1,
                "single_matches": int(category == "single_matches"),
                "multiple_matches": 0,
                "no_matches": int(category == "no_matches"),
            },
            "single_matches": {},
            "multiple_matches": {},
            "no_matches": {},
        }
        results[category][self.key] = {**self.top_row, "openreview_profiles": profiles}
        Path("data/openreview_profile_mapping.json").write_text(
            json.dumps(results), encoding="utf-8"
        )
        return results

    def test_check_uses_original_affiliation(self):
        self.write_results("single_matches", ["~Zoe_Reviewer1"])

        result = self.runner.invoke(
            app, ["check", "--top-n-per-cycle", "1", "--fail-on-missing"]
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("2026_08: Checked 1 | Unmapped: 0", result.output)

    def test_reprocess_uses_original_affiliation_and_keeps_ranking(self):
        results = self.write_results("no_matches", [])

        with patch(
            "src.map_openreview_profiles.reprocess_no_matches", return_value=results
        ) as reprocess:
            result = self.runner.invoke(
                app, ["reprocess-top", "--top-n-per-cycle", "1"]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        reprocess.assert_called_once_with(results, limit_keys={self.key}, workers=8)
