"""Semantic checks of the shared input, reference and complete output contract."""
import copy
import csv
import gzip
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from .data import load_export
from .snapshot import analyze as source_metrics
from .cohort import build_reference, normalize, overlap, km, survival_comparison
from .data import read_rows
from .github_counts import fetch
from .lifecycle_comparison import _one_way_f


def rows(path, values):
    with gzip.open(path, "wt", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(values[0]))
        writer.writeheader()
        writer.writerows(values)


def fixture(folder):
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({
        "repository": "Example/Repo", "snapshot_commit": "HEAD-fixture",
        "exported_at": "2024-06-01T00:00:00Z"}))
    base = {"commit": "1", "author_name": "Alice", "author_email": "ALICE@example.net",
            "author_timestamp": "1420070400", "message": "Initial"}
    rows(folder / "commits.csv.gz", [base, {**base, "commit": "2", "author_timestamp": "1704067200"},
         {**base, "commit": "3", "author_name": "Bob", "author_email": "bob@example.net", "author_timestamp": "1711929600"}])
    text = "x = 'é' # note\n# solo\n\n"
    raw = text.encode()
    with gzip.open(folder / "source.gz", "wb") as stream:
        stream.write(raw)
    with gzip.open(folder / "readme.gz", "wb") as stream:
        stream.write(b"Hello")
    rows(folder / "files.csv.gz", [
        {"path": "a.py", "raw_blob": "source.gz", "mode": "100644", "size_bytes": len(raw), "language": "Python", "encoding": "utf-8", "comment_status": "parsed"},
        {"path": "README.md", "raw_blob": "readme.gz", "mode": "100644", "size_bytes": 5, "language": "", "encoding": "utf-8", "comment_status": "unsupported"}])
    spans = []
    for line, comment in [(1, b"# note"), (2, b"# solo")]:
        start = raw.index(comment)
        spans.append({"path": "a.py", "source_unit": "file", "start_byte": start,
                      "end_byte": start + len(comment), "start_line": line, "end_line": line, "text": comment.decode()})
    rows(folder / "comments.csv.gz", spans)


class PipelineTests(unittest.TestCase):
    def test_shared_reader_filters_and_normalizes_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "export"
            fixture(folder)
            original = list(read_rows(folder / "commits.csv.gz"))
            rows(folder / "commits.csv.gz", original + [original[0],
                 {**original[0], "commit": "bot", "author_name": "dependabot[bot]"},
                 {**original[0], "commit": "future", "author_timestamp": "2025-01-01T00:00:00Z"},
                 {**original[0], "commit": "bad", "author_timestamp": "invalid"}])
            result = load_export(folder)
            self.assertEqual(len(result["commits"]), 3)
            self.assertEqual(result["commits"][0]["identity"], "alice@example.net")
            self.assertEqual(result["commits"][0]["repository"], "example/repo")
            self.assertEqual(result["excluded"], {"bots": 1, "future_commits": 1, "duplicate_commit_ids": 1, "invalid_timestamps": 1})

    def test_unicode_comment_bytes_and_current_readme(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "export"
            fixture(folder)
            result = source_metrics(folder)["metrics"]
            self.assertEqual(result["code_characters"], len("x = 'é' \n\n\n"))
            self.assertEqual(result["non_comment_nonblank_lines"], 1)
            self.assertEqual(result["comment_line_count"], 2)
            self.assertEqual(result["comment_character_count"], 12)
            self.assertEqual(result["readme_character_count"], 5)

    def test_common_reference_is_frozen_and_clips_new_projects(self):
        projects = [{"repository": str(i), "group": "OSS4SG", "stability": {}, "metrics": {
            "core_ratio": i / 10, "one_time_ratio": .5, "active_ratio_90d": .2,
            "gini_coefficient": .3, "bus_factor": i + 1}} for i in range(2)]
        reference = build_reference(projects, {"groups": {}})
        frozen = copy.deepcopy(reference)
        result = normalize({**projects[0]["metrics"], "bus_factor": 100, "core_ratio": -1}, reference)
        self.assertEqual(result, [0, .5, .5, .5, 1])
        self.assertEqual(reference, frozen)

    def test_overlap_counts_people_once_per_other_group(self):
        projects = [{"repository": "a", "group": "OSS4SG", "identity_counts": {"x": 10, "y": 1}},
                    {"repository": "b", "group": "OSS4SG", "identity_counts": {"x": 5}},
                    {"repository": "c", "group": "conventional_OSS", "identity_counts": {"x": 1}}]
        result, sensitivity = overlap(projects)
        self.assertEqual(result["a"]["within_group_overlap_ratio"], .5)
        self.assertEqual(result["a"]["between_group_overlap_ratio"], .5)
        self.assertEqual(sensitivity["5"]["OSS4SG"]["multiple_projects"], 1)

    def test_censoring_changes_km_risk_set(self):
        result = km([{"eligible": True, "duration_days": d, "event": e} for d, e in [(7, True), (14, False), (21, True)]])
        points = {r["weeks"]: r["not_yet_core_probability"] for r in result["curve"]}
        self.assertAlmostEqual(points[1], 2 / 3)
        self.assertAlmostEqual(points[2], 2 / 3)
        self.assertEqual(points[3], 0)

    def test_original_anova_split_statistic_matches_scipy(self):
        from scipy.stats import f_oneway
        left, right = [0, .1, .2], [.5, .6, .8]
        f, p = _one_way_f(left, right)
        expected = f_oneway(left, right)
        self.assertAlmostEqual(f, expected.statistic)
        self.assertAlmostEqual(p, expected.pvalue)

    def test_adjusted_survival_fit_on_estimable_two_group_cohort(self):
        import numpy as np
        rng = np.random.default_rng(12)
        projects = []
        for group in ("OSS4SG", "conventional_OSS"):
            records = [{"eligible": True, "duration_days": float(rng.exponential(100) + 1),
                        "event": bool(rng.random() < .7), "commit_count": int(rng.integers(1, 200))} for _ in range(60)]
            projects.append({"group": group, "community": {"survival_records": records}})
        result = survival_comparison(projects)
        self.assertTrue(result["status"].startswith("available"), result)
        self.assertEqual({r["covariate"] for r in result["coefficients"]}, {"oss4sg", "commit_count"})
        self.assertIn("proportional_hazard_test", result)

    def test_github_closed_pr_totals_and_offline_missing(self):
        answer = {"data": {"repository": {"stargazerCount": 2, "forkCount": 3, "watchers": {"totalCount": 4},
                  **{key: {"totalCount": count} for key, count in [("openIssues", 5), ("closedIssues", 6), ("openPR", 7), ("closedPR", 8), ("mergedPR", 9)]}}}}
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict("os.environ", {"GH_TOKEN": "fixture-token"}), patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(answer).encode())):
                result = fetch("example/repo", temporary)
            self.assertEqual(result["counts"]["closed_prs"], 17)
            self.assertEqual(result["counts"]["merged_prs"], 9)
            self.assertNotIn("fixture-token", json.dumps(result))
            missing = fetch("example/missing", temporary, offline=True)
            self.assertTrue(all(v is None for v in missing["counts"].values()))

    def test_cli_one_input_produces_19_outputs_and_reuses_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture(root / "export")
            labels = root / "labels.json"
            labels.write_text(json.dumps([{"repository": "example/repo", "group": "OSS4SG"}]))
            command = [sys.executable, "-m", "scripts.fingerprint", "run", "--exports", str(root / "export"),
                       "--projects", str(labels), "--offline", "--no-plots"]
            first = subprocess.run(command + ["--output", str(root / "first")], capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(len(list((root / "first" / "projects").glob("*/analyses/*.json"))), 19)
            receipt = json.loads((root / "first" / "run.json").read_text())
            self.assertEqual(receipt["projects"], 1)
            self.assertFalse(receipt["failures"])
            second = subprocess.run(command + ["--output", str(root / "second"), "--reference", str(root / "first" / "reference.json")], capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(json.loads((root / "first" / "reference.json").read_text()), json.loads((root / "second" / "reference.json").read_text()))


if __name__ == "__main__":
    unittest.main()
