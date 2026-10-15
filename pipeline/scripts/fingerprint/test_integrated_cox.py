"""Synthetic end-to-end fixtures for the 19-analysis local fingerprint run."""
import csv
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from datetime import datetime, timedelta, timezone

from scripts.fingerprint.cohort import normalize
from scripts.fingerprint.run import run


def write_csv_gz(path, fields, rows):
    with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def project_fixture(folder, repository, event_sizes, project_index):
    folder.mkdir(parents=True)
    manifest = {
        "repository": repository,
        "exported_at": "2025-01-01T00:00:00Z",
        "snapshot_commit": "synthetic-fixture",
        "scope": {"history": "synthetic test fixture"},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    base = "2016-01-04T00:00:00Z"  # Monday; makes project_week boundaries explicit.
    start = datetime.fromisoformat(base.replace("Z", "+00:00"))
    commits = []

    def add(identity, week, number, day_offset=0):
        stamp = start + timedelta(weeks=week, days=day_offset, hours=12)
        commits.append({
            "commit": f"{repository.replace('/', '-')}-{identity}-{number}",
            "author_name": identity,
            "author_email": f"{identity}@example.test",
            "author_timestamp": stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "message": f"synthetic contribution {number}",
        })

    prefix = f"p{project_index}"
    for i in range(20):
        add(prefix + "-founder", 0, i)
    # One-commit startup contributors remain below the founder's 80% core share.
    for i in range(5):
        add(f"{prefix}-startup-{i}", 2 + i, 0)

    event_weeks = (14, 23, 32, 40)
    for event_index, size in enumerate(event_sizes):
        identity = f"{prefix}-event-{event_index}"
        for i in range(size):
            add(identity, event_weeks[event_index], i, day_offset=(event_index + project_index) % 6)

    # Longitudinal singleton contributors provide annual joining, departure,
    # and activity observations while remaining outside the high-volume core.
    for year in range(2016, 2025):
        stamp = datetime(year, 12, 15, 12, tzinfo=timezone.utc)
        commits.append({
            "commit": f"{repository.replace('/', '-')}-{prefix}-annual-{year}",
            "author_name": f"{prefix}-annual-{year}",
            "author_email": f"{prefix}-annual-{year}@example.test",
            "author_timestamp": stamp.isoformat().replace("+00:00", "Z"),
            "message": f"annual synthetic contribution {year}",
        })

    # Non-events with varied follow-up time make both risk sets and censoring
    # visible to the survival comparison.
    for i, week in enumerate((15, 18, 26, 35, 43)):
        add(f"{prefix}-censor-{i}", week, 0, day_offset=i % 5)

    source_text = "def sample():\n    value = 1  # fixture comment\n    return value\n"
    source_raw = source_text.encode("utf-8")
    readme_raw = ("# Synthetic fixture\n\nA local test-only source snapshot.\n").encode("utf-8")
    blob_dir = folder / "blobs"
    blob_dir.mkdir()
    for filename, raw in (("source.py.gz", source_raw), ("README.md.gz", readme_raw)):
        with gzip.open(blob_dir / filename, "wb") as stream:
            stream.write(raw)
    comment_text = "# fixture comment"
    comment_start = source_raw.index(comment_text.encode("utf-8"))

    write_csv_gz(folder / "commits.csv.gz",
                 ["commit", "author_name", "author_email", "author_timestamp", "message"], commits)
    write_csv_gz(folder / "files.csv.gz",
                 ["path", "size_bytes", "raw_blob", "mode", "language", "encoding", "comment_status"], [
                     {"path": "src/example.py", "size_bytes": len(source_raw), "raw_blob": "blobs/source.py.gz",
                      "mode": "100644", "language": "Python", "encoding": "utf-8", "comment_status": "parsed"},
                     {"path": "README.md", "size_bytes": len(readme_raw), "raw_blob": "blobs/README.md.gz",
                      "mode": "100644", "language": "", "encoding": "utf-8", "comment_status": "unsupported"},
                 ])
    write_csv_gz(folder / "comments.csv.gz",
                 ["path", "source_unit", "start_byte", "end_byte", "start_line", "end_line", "text"], [{
                     "path": "src/example.py", "source_unit": "file", "start_byte": comment_start,
                     "end_byte": comment_start + len(comment_text.encode("utf-8")),
                     "start_line": 2, "end_line": 2, "text": comment_text,
                 }])


def create_demo(root):
    """Create an explicitly synthetic collector-shaped cohort for manual rendering.

    Returns exports, labels, cache, and an isolated output location. No GitHub
    requests or real/demo input repositories are used.
    """
    root = Path(root).resolve()
    inputs = root / "synthetic-input"
    exports = inputs / "exports"
    cache = inputs / "github-cache"
    exports.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    groups = {
        "oss/fixture-a": ("conventional_OSS", [25, 55, 130]),
        "oss/fixture-b": ("conventional_OSS", [35, 80]),
        "oss4sg/fixture-c": ("OSS4SG", [45, 100]),
        "oss4sg/fixture-d": ("OSS4SG", [30, 75, 160]),
    }
    for index, (repository, (_, event_sizes)) in enumerate(groups.items()):
        project_fixture(exports / repository.replace("/", "__"), repository, event_sizes, index)
        cached = {
            "repository": repository,
            "fetched_at": "2025-01-01T00:00:00Z",
            "source": "synthetic-functional-test-fixture",
            "fixture_only": True,
            "counts": {"stars": 100 + index, "forks": 20 + index,
                       "subscribers": 10 + index, "open_issues": 5 + index,
                       "closed_issues": 30 + index, "open_prs": 2 + index,
                       "closed_prs": 40 + index, "merged_prs": 35 + index},
        }
        (cache / (repository.replace("/", "__") + ".json")).write_text(
            json.dumps(cached, indent=2) + "\n", encoding="utf-8")
    labels = inputs / "projects.csv"
    with labels.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["repository", "group", "label_provenance"])
        writer.writeheader()
        for repository, (group, _) in groups.items():
            writer.writerow({"repository": repository, "group": group,
                             "label_provenance": "synthetic functional test fixture"})
    return {"root": root, "exports": exports, "labels": labels, "github_cache": cache,
            "output": root / "run"}


class IntegratedCoxTests(unittest.TestCase):
    def test_synthetic_collector_exports_produce_all_contracts_and_estimable_cox(self):
        with tempfile.TemporaryDirectory(prefix="fingerprint-cox-") as temporary:
            root = Path(temporary)
            demo = create_demo(root)
            groups = {
                "oss/fixture-a": ("conventional_OSS", [25, 55, 130]),
                "oss/fixture-b": ("conventional_OSS", [35, 80]),
                "oss4sg/fixture-c": ("OSS4SG", [45, 100]),
                "oss4sg/fixture-d": ("OSS4SG", [30, 75, 160]),
            }
            output = demo["output"]
            args = SimpleNamespace(
                output=str(output), exports=str(demo["exports"]), index=None,
                projects=str(demo["labels"]), labels=None,
                cutoff="2025-01-01T00:00:00Z", collect=False, scratch=None, collector_python=None,
                github_cache=str(demo["github_cache"]), refresh_github=False, offline=True,
                include_bots=False, reference=None, join_threshold=0.182, leave_threshold=0.164,
                no_plots=True,
            )
            self.assertEqual(run(args), 0)

            receipt = json.loads((output / "run.json").read_text())
            self.assertEqual(receipt["status"], "completed")
            self.assertEqual(receipt["projects"], 4)
            self.assertEqual(receipt["analyses_per_project"], 19)
            comparison = json.loads((output / "survival-comparison.json").read_text())
            self.assertIn(comparison["status"], {"available", "available_with_warnings"})
            self.assertGreaterEqual(comparison["events"], 2)
            self.assertTrue(comparison["coefficients"])
            for repository in groups:
                key = hashlib.sha256(repository.encode()).hexdigest()[:20]
                project = json.loads((output / "projects" / key / "project.json").read_text())
                self.assertEqual(len(project["analyses"]), 19)
                analyses = [json.loads((output / "projects" / key / "analyses" / f"{i:02d}.json").read_text())
                            for i in range(1, 20)]
                self.assertTrue(all(item["status"] == "available" for item in analyses[:18]),
                                [item["status"] for item in analyses])
                self.assertEqual(analyses[18]["status"], "proxy")
                self.assertGreater(project["metrics"]["code_characters"], 0)
                self.assertGreater(project["metrics"]["readme_character_count"], 0)
                self.assertIsNotNone(project["metrics"]["stars_per_code_character"])
                self.assertIsNotNone(project["metrics"]["commit_count_per_code_character"])
                self.assertTrue(project["github"].get("fixture_only"))
                first = datetime.fromisoformat(project["stability"]["first_commit"].replace("Z", "+00:00"))
                last = datetime.fromisoformat(project["stability"]["last_commit"].replace("Z", "+00:00"))
                self.assertGreaterEqual((last - first).days, int(7 * 365.25))
                self.assertTrue(all(row["average_retention_ratio"] is not None
                                    for row in project["stability"]["lifecycle"]))
                self.assertTrue(all(row["eligible"] and row["window_count"] > 0
                                    for row in project["stability"]["lifecycle"]))
                self.assertTrue(all(row["average_join_rate"] is not None and
                                    row["average_departure_rate"] is not None
                                    for row in project["stability"]["lifecycle"]))
                weeks = project["community"]["weekly_transitions"]
                self.assertTrue(any(w["eligible_week"] and w["new_core_contributor_count"] == 0 for w in weeks))
            reference = json.loads((output / "reference.json").read_text())
            for repository in groups:
                key = hashlib.sha256(repository.encode()).hexdigest()[:20]
                project = json.loads((output / "projects" / key / "project.json").read_text())
                radar = normalize(project["metrics"], reference)
                self.assertEqual(len(radar), 5)
                self.assertTrue(all(value is not None and 0 <= value <= 1 for value in radar))


if __name__ == "__main__":
    unittest.main()
