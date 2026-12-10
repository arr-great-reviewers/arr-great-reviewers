import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class SiteProfileCleanupTest(unittest.TestCase):
    def test_full_rebuild_prunes_only_obsolete_generated_profiles(self):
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
                "[mappings]\n"
                '"Removed Reviewer|Former University, Former University" = "~Removed_Reviewer1"\n'
                '"Retained Reviewer|Independent Lab, Independent Lab" = "~Retained_Reviewer1"\n',
                encoding="utf-8",
            )
            raw_cycle = root / "data/raw/2026_08.json"
            raw_cycle.parent.mkdir(parents=True)
            base_row = {"recognized": 2, "reviewed": 4, "percentage": 50}
            removed_row = {
                **base_row,
                "name": "Removed Reviewer",
                "institution": "Former University, Former University",
            }
            retained_row = {
                **base_row,
                "name": "Retained Reviewer",
                "institution": "Independent Lab, Independent Lab",
            }
            env = {
                **os.environ,
                "HIDDEN_AFFILIATIONS": "",
                "EXCLUDED_REVIEWERS": "",
                "PYTHONPATH": str(repository),
            }

            def run(module, *args):
                result = subprocess.run(
                    [sys.executable, "-m", module, *args],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            def build_metrics(rows):
                raw_cycle.write_text(json.dumps(rows), encoding="utf-8")
                for module in (
                    "src.reviewer_utils",
                    "src.arr_analysis",
                    "src.institution_utils",
                ):
                    run(module)

            build_metrics([removed_row, retained_row])
            run("src.build_site")
            site = root / "site"
            obsolete = (
                site / "reviewer/Removed_Reviewer1/index.html",
                site / "institution/former-university/index.html",
                site / "institution/former-university-former-university/index.html",
            )
            for path in obsolete:
                self.assertTrue(path.is_file(), path)

            attachment = obsolete[1].parent / "notes.txt"
            attachment.write_text("Local notes", encoding="utf-8")
            custom_page = site / "institution/local-page/index.html"
            custom_page.parent.mkdir()
            custom_page.write_text("<p>Local page</p>", encoding="utf-8")

            # The downloader excludes this row before regenerating the metrics.
            env["EXCLUDED_REVIEWERS"] = "~Removed_Reviewer1"
            build_metrics([retained_row])
            for preview_args in (
                ("--skip-reviewers", "--skip-institutions"),
                ("--single-reviewer", "~Retained_Reviewer1"),
                ("--single-institution", "independent-lab"),
            ):
                with self.subTest(preview=preview_args):
                    run("src.build_site", *preview_args)
                    for path in obsolete:
                        self.assertTrue(path.is_file(), path)
            run("src.build_site")
            for path in obsolete:
                with self.subTest(stale_path=path):
                    self.assertFalse(path.exists(), path)

            self.assertFalse(obsolete[0].parent.exists())
            self.assertEqual(attachment.read_text(encoding="utf-8"), "Local notes")
            self.assertEqual(
                custom_page.read_text(encoding="utf-8"), "<p>Local page</p>"
            )
            self.assertTrue((site / "reviewer/Retained_Reviewer1/index.html").is_file())
            self.assertTrue((site / "institution/independent-lab/index.html").is_file())
            self.assertTrue(
                (
                    site / "institution/independent-lab-independent-lab/index.html"
                ).is_file()
            )
