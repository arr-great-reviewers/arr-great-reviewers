import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src.reviewer_utils import HIDDEN_AFFILIATION


class HiddenAffiliationTest(unittest.TestCase):
    def test_hidden_affiliation_takes_precedence_over_display_override(self):
        repository = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = root / "data/raw"
            raw.mkdir(parents=True)
            config = root / "config"
            config.mkdir()
            (config / "manual_openreview_mappings.toml").write_text(
                """
[mappings]
"Hidden Reviewer|Original University" = "~Hidden_Reviewer1"
"Visible Reviewer|Original University" = "~Visible_Reviewer1"

[institution_overrides]
"~Hidden_Reviewer1" = "Hidden Override University"
"~Visible_Reviewer1" = "Visible Override University"
""",
                encoding="utf-8",
            )
            (raw / "2026_01.json").write_text(
                json.dumps(
                    [
                        {
                            "name": name,
                            "institution": institution,
                            "recognized": 1,
                            "reviewed": 2,
                            "percentage": 50,
                        }
                        for name, institution in (
                            ("Hidden Reviewer", HIDDEN_AFFILIATION),
                            ("Visible Reviewer", "Original University"),
                        )
                    ]
                ),
                encoding="utf-8",
            )
            env = {
                **os.environ,
                "HIDDEN_AFFILIATIONS": "~Hidden_Reviewer1",
                "EXCLUDED_REVIEWERS": "",
                "PYTHONPATH": str(repository),
            }
            for module in ("src.arr_analysis", "src.reviewer_utils"):
                subprocess.run(
                    [sys.executable, "-m", module],
                    cwd=root,
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                )

            expected = {
                "Hidden Reviewer": HIDDEN_AFFILIATION,
                "Visible Reviewer": "Visible Override University",
            }
            for path in (
                "data/metrics/top_people_absolute.json",
                "data/reviewers_database.json",
            ):
                with self.subTest(path=path):
                    rows = json.loads((root / path).read_text(encoding="utf-8"))
                    if isinstance(rows, dict):
                        rows = rows.values()
                    self.assertEqual(
                        {row["name"]: row["institution"] for row in rows},
                        expected,
                    )
