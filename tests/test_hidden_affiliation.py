import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src.reviewer_utils import HIDDEN_AFFILIATION


class HiddenAffiliationTest(unittest.TestCase):
    def test_published_mapping_hides_manual_and_automatic_affiliations(self):
        repository = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "templates").symlink_to(
                repository / "templates", target_is_directory=True
            )
            config = root / "config"
            config.mkdir()
            (config / "data_sources.toml").write_text("[sources]\n", encoding="utf-8")
            (config / "manual_openreview_mappings.toml").write_text(
                '[mappings]\n"Manual Reviewer|Manual University" = "~Manual_Reviewer1"\n',
                encoding="utf-8",
            )
            mapping = {
                "single_matches": {
                    "Automatic Reviewer|Automatic University": {
                        "name": "Automatic Reviewer",
                        "institution": "Automatic University",
                        "openreview_profiles": ["~Automatic_Reviewer1"],
                    },
                    "Visible Reviewer|Visible University": {
                        "name": "Visible Reviewer",
                        "institution": "Visible University",
                        "openreview_profiles": ["~Visible_Reviewer1"],
                    },
                },
                "no_matches": {
                    "Manual Reviewer|Manual University": {
                        "name": "Manual Reviewer",
                        "institution": "Manual University",
                        "openreview_profiles": [],
                    },
                },
            }
            mapping_path = Path("data/openreview_profile_mapping.json")
            (root / "data/raw").mkdir(parents=True)
            (root / "data/raw/2026_01.json").write_text("[]", encoding="utf-8")
            (root / mapping_path).write_text(json.dumps(mapping), encoding="utf-8")
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "src.build_site",
                    "--skip-reviewers",
                    "--skip-institutions",
                ],
                cwd=root,
                env={
                    **os.environ,
                    "HIDDEN_AFFILIATIONS": "~Manual_Reviewer1 ~Automatic_Reviewer1",
                    "EXCLUDED_REVIEWERS": "",
                    "PYTHONPATH": str(repository),
                },
                check=True,
                capture_output=True,
                text=True,
            )
            published = json.loads(
                (root / "site" / mapping_path).read_text(encoding="utf-8")
            )
            for category, name, institution in (
                ("single_matches", "Automatic Reviewer", "Automatic University"),
                ("no_matches", "Manual Reviewer", "Manual University"),
            ):
                with self.subTest(category=category):
                    self.assertNotIn(f"{name}|{institution}", published[category])
                    self.assertEqual(
                        published[category][f"{name}|{HIDDEN_AFFILIATION}"][
                            "institution"
                        ],
                        HIDDEN_AFFILIATION,
                    )
            visible_key = "Visible Reviewer|Visible University"
            self.assertEqual(
                published["single_matches"][visible_key],
                mapping["single_matches"][visible_key],
            )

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
