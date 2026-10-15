import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import collect
import parallel_run as runner


class ParallelRunTests(unittest.TestCase):
    def fixture(self, root):
        source = root / "input"
        source.mkdir()
        members = []
        for repo, dataset, lines, label in [("a/a", "huang", [2], "OSS4SG"),
                                             ("b/b", "huang", [3], "conflict"),
                                             ("c/c", "huang", [], "conventional_OSS"),
                                             ("d/d", "dpga", [], "registry")]:
            members.append({"repository": repo, "dataset": dataset, "source_line": "2", "project_id": "",
                            "original_row_json": json.dumps({"oss4sg_source_lines_json": json.dumps(lines),
                                                             "study_class": label})})
        collect.write_table(source / "memberships.csv", members, list(members[0]))
        collect.write_table(source / "queue.csv", [{"repository": r["repository"],
                            "url": "https://github.com/" + r["repository"] + ".git", "priority": "0"}
                           for r in members], ["repository", "url", "priority"])
        (source / "sources.json").write_text('{}')
        return source

    def test_source_scope_shards_and_conflict_preservation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            meta = runner.prepare(self.fixture(root), root / "run", root / "scratch", 5)
            self.assertEqual(meta["repositories"], 2)
            self.assertEqual(meta["conflicting_labels"], ["b/b"])
            shards = [runner.read_csv(root / "run" / f"shard-{i}.csv") for i in range(5)]
            self.assertEqual(sorted(r["repository"] for shard in shards for r in shard), ["a/a", "b/b"])
            self.assertEqual(sum(s["repositories"] for s in meta["shards"].values()), 2)

    def test_worker_failure_continues_and_is_durable(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            runner.prepare(self.fixture(root), root / "run", root / "scratch", 1)
            with patch.object(runner, "check_quotas"), patch.object(collect, "collect", side_effect=[
                    RuntimeError("unavailable repository"), {"status": "verified_clone_deleted", "path": "export"}]):
                self.assertEqual(runner.worker(root / "run", 0), 1)
            status = json.loads((root / "run/workers/0/status.json").read_text())
            self.assertEqual((status["completed"], status["failed"], status["state"]), (1, 1, "finished"))
            events = [json.loads(x) for x in (root / "run/workers/0/events.jsonl").read_text().splitlines()]
            self.assertEqual([x["status"] for x in events], ["failed", "verified_clone_deleted"])

    def test_changed_shard_rejected_before_collection(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            runner.prepare(self.fixture(root), root / "run", root / "scratch", 1)
            with (root / "run/shard-0.csv").open("a") as handle:
                handle.write("extra")
            with patch.object(collect, "collect") as collector, self.assertRaisesRegex(ValueError, "changed"):
                runner.worker(root / "run", 0)
            collector.assert_not_called()

    def test_report_handles_partial_event_and_ignores_staging(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            runner.prepare(self.fixture(root), root / "run", root / "scratch", 1)
            folder = root / "run/workers/0"
            folder.mkdir()
            (folder / "events.jsonl").write_text(json.dumps({"repository": "a/a", "status": "failed"}) + '\n{"unfinished":')
            partial = root / "run/exports/.partial-a"
            partial.mkdir()
            (partial / "manifest.json").write_text('{}')
            summary = runner.report(root / "run")
            self.assertEqual((summary["published_exports"], summary["failed"], summary["remaining"]), (0, 1, 1))
            self.assertFalse(summary["finished"])

    def test_sequential_numeric_size_order_unknown_last(self):
        with tempfile.TemporaryDirectory() as d:
            sizes = Path(d) / "sizes.csv"
            rows = [{"repository": r, "size_kb": size, "metadata_status": "ok", "resolved_repository": r}
                    for r, size in [("a", "100"), ("b", "9"), ("c", ""), ("d", "0")]]
            collect.write_table(sizes, rows, list(rows[0]))
            ordered = runner.order_by_size([{"repository": r} for r in "abcd"], sizes)
            self.assertEqual([r["repository"] for r in ordered], ["d", "b", "a", "c"])
            with self.assertRaisesRegex(ValueError, "exactly"):
                runner.order_by_size([{"repository": "a"}], sizes)

    def test_interrupted_receipt_preserved_and_restart_parseable(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            run = root / "run"
            runner.prepare(self.fixture(root), run, root / "scratch", 1)
            folder = run / "workers/0"
            folder.mkdir()
            (folder / "events.jsonl").write_bytes(b'{"repository":')
            with patch.object(runner, "check_quotas"), patch.object(collect, "collect", return_value={"status": "already_verified"}):
                self.assertEqual(runner.worker(run, 0), 0)
            self.assertEqual(next(folder.glob("interrupted-event-*.bin")).read_bytes(), b'{"repository":')
            events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
            self.assertEqual(len(events), 2)
            runner.report(run)

    def test_prior_export_provenance_and_corruption_checks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = self.fixture(root)
            old = root / "old"
            meta = runner.prepare(source, old, root / "scratch-old", 1)
            # Model a previously frozen producer; retain the original hash in its manifest.
            meta["collector_sha256"] = "old-collector"
            runner.atomic_json(old / "run.json", meta)
            folder = old / "exports" / collect.hashlib.sha256(b"a/a").hexdigest()[:20]
            folder.mkdir()
            manifest = {"repository": "a/a", "source_url": "https://github.com/a/a.git",
                        "collector_sha256": "old-collector", "max_parse_bytes": 32 * 1024**2,
                        "parse_timeout": 60, "coverage": {},
                        "exports": {name: {"rows": 1} for name in collect.SCHEMAS}}
            collect.dump(folder / "manifest.json", manifest)
            receipts = old / "workers/0"
            receipts.mkdir()
            (receipts / "events.jsonl").write_text(json.dumps({"repository": "a/a", "status": "verified_clone_deleted"}) + "\n")
            with patch.object(collect, "verify_export", return_value=manifest) as verifier:
                new_meta = runner.prepare(source, root / "new", root / "scratch-new", 1, reuse_run=old)
                self.assertEqual(verifier.call_count, 0)
                self.assertEqual(new_meta["reused_exports"]["a/a"]["collector_sha256"], "old-collector")
                with patch.object(runner, "check_quotas"), patch.object(collect, "collect", return_value={"status": "verified_clone_deleted"}) as collector:
                    runner.worker(root / "new", 0)
                    self.assertEqual(collector.call_count, 1)
                    self.assertEqual(collector.call_args.args[0], "b/b")
                self.assertEqual(verifier.call_count, 0)
                self.assertEqual(runner.report(root / "new")["published_exports"], 1)
            with patch.object(collect, "verify_export", side_effect=ValueError("corrupt bytes")):
                self.assertEqual(runner.check_reused(new_meta, "a/a")["repository"], "a/a")
            with (folder / "manifest.json").open("a") as handle:
                handle.write(" ")
            with self.assertRaisesRegex(ValueError, "manifest changed"):
                runner.check_reused(new_meta, "a/a")

    def test_machine_readable_quota_parsing(self):
        text = ('mmlsquota:group:HEADER:version:filesystemName:blockUsage:blockQuota:blockLimit:blockInDoubt:filesetname:\n'
                'mmlsquota:group:0:1:global:100:1000:1200:0:project:\n')
        row = runner.quota_row(text, "project")
        self.assertEqual((row["blockUsage"], row["blockQuota"]), ("100", "1000"))


if __name__ == "__main__":
    unittest.main()
