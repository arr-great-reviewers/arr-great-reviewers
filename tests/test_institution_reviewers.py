import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class InstitutionReviewersTest(unittest.TestCase):
    def test_top_reviewers_use_each_cycles_affiliation(self):
        repository = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            def write_json(path, data):
                output = root / path
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps(data), encoding="utf-8")

            rows = (
                ("2026_01", "Earlier Name", "Earlier Lab", 4, 6, "~Reviewer1"),
                ("2026_03", "Current Name", "The Earlier Lab", 2, 4, "~Reviewer1"),
                ("2026_05", "Current Name", "Later Lab", 1, 5, "~Reviewer1"),
                ("2026_01", "Unmapped", "Earlier Lab", 1, 2, None),
                ("2026_01", "Excluded", "Earlier Lab", 1, 2, "~Excluded1"),
                ("2026_01", "Hidden", "Earlier Lab", 1, 2, "~Hidden1"),
            )
            cycles = {}
            mappings = {}
            for cycle, name, institution, recognized, reviewed, reviewer_id in rows:
                cycles.setdefault(cycle, []).append(
                    {
                        "name": name,
                        "institution": institution,
                        "recognized": recognized,
                        "reviewed": reviewed,
                        "percentage": 100 * recognized / reviewed,
                    }
                )
                if reviewer_id:
                    mappings[f"{name}|{institution}"] = {
                        "openreview_profiles": [reviewer_id]
                    }
            for cycle, data in cycles.items():
                write_json(f"data/raw/{cycle}.json", data)
            write_json(
                "data/openreview_profile_mapping.json", {"single_matches": mappings}
            )
            write_json(
                "data/reviewers_database.json",
                {
                    reviewer_id: {
                        "name": name,
                        "institution": institution,
                        "openreview_id": reviewer_id,
                        "total_recognized": recognized,
                        "total_reviewed": reviewed,
                        "recognition_rate": recognized / reviewed,
                    }
                    for reviewer_id, name, institution, recognized, reviewed in (
                        ("~Reviewer1", "Current Name", "Later Lab", 7, 15),
                        ("~Excluded1", "Excluded", "Earlier Lab", 1, 2),
                        ("~Hidden1", "Hidden", "Earlier Lab", 1, 2),
                    )
                },
            )
            write_json(
                "data/metrics/top_institutions_absolute.json",
                [
                    {
                        "institution": institution,
                        "recognized": recognized,
                        "reviewed": reviewed,
                        "reviewer_count": count,
                    }
                    for institution, recognized, reviewed, count in (
                        ("Earlier Lab", 9, 16, 5),
                        ("Later Lab", 1, 5, 1),
                    )
                ],
            )
            subprocess.run(
                [sys.executable, "-m", "src.institution_utils"],
                cwd=root,
                env={
                    **os.environ,
                    "EXCLUDED_REVIEWERS": "~Excluded1",
                    "HIDDEN_AFFILIATIONS": "~Hidden1",
                    "PYTHONPATH": str(repository),
                },
                check=True,
                capture_output=True,
                text=True,
            )
            database = json.loads(
                (root / "data/institutions_database.json").read_text(encoding="utf-8")
            )
            for slug, recognized, reviewed in (
                ("earlier-lab", 6, 10),
                ("later-lab", 1, 5),
            ):
                with self.subTest(institution=slug):
                    self.assertEqual(
                        database[slug]["top_reviewers"],
                        [
                            {
                                "name": "Current Name",
                                "openreview_id": "~Reviewer1",
                                "total_recognized": recognized,
                                "total_reviewed": reviewed,
                                "recognition_rate": recognized / reviewed,
                            }
                        ],
                    )
