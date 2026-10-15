import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import collect
import finalize_run
import parallel_run
import test_parallel_run


class FinalizationTests(unittest.TestCase):
    def fixture(self, root, failed=True, corrupt=False):
        source = test_parallel_run.ParallelRunTests().fixture(root)
        run = root / "run"
        meta = parallel_run.prepare(source, run, root / "scratch", 1)
        folder = run / "workers/0"
        folder.mkdir()
        (folder / "status.json").write_text(json.dumps({"worker": 0, "state": "finished"}))
        events = [{"repository": "a/a", "status": "verified_clone_deleted"}]
        if failed:
            events.append({"repository": "b/b", "status": "failed", "error": "repository unavailable"})
        (folder / "events.jsonl").write_text(''.join(json.dumps(e) + '\n' for e in events))
        manifests = {}
        repos = ["a/a"] if failed else ["a/a", "b/b"]
        for repo in repos:
            export = run / "exports" / hashlib.sha256(repo.encode()).hexdigest()[:20]
            export.mkdir()
            manifest = {"repository": repo, "snapshot_commit": "test-snapshot",
                        "collector_sha256": meta["collector_sha256"], "coverage": {},
                        "exports": {name: {"rows": 1} for name in collect.SCHEMAS}}
            (export / "manifest.json").write_text(json.dumps(manifest))
            manifests[str(export)] = manifest
        return run, manifests

    def test_failure_is_indexed_without_claiming_complete(self):
        with tempfile.TemporaryDirectory() as d:
            run, manifests = self.fixture(Path(d))
            with patch.object(collect, "verify_export", side_effect=lambda p: manifests[str(p)]):
                result = finalize_run.finalize(run, 2)
            self.assertEqual((result["exported_repositories"], result["failed"]), (1, 1))
            self.assertTrue(result["collection_attempts_finished"])
            self.assertFalse(result["all_requested_repositories_collected"])
            rows = parallel_run.read_csv(run / "corpus-index.csv")
            self.assertEqual(rows[1]["study_class"], "conflict")
            self.assertEqual(rows[1]["error"], "repository unavailable")

    def test_published_without_cleanup_receipt_is_not_complete(self):
        with tempfile.TemporaryDirectory() as d:
            run, manifests = self.fixture(Path(d), failed=False)
            with patch.object(collect, "verify_export", side_effect=lambda p: manifests[str(p)]):
                result = finalize_run.finalize(run, 2)
            self.assertEqual(result["missing_success_cleanup_receipts"], ["b/b"])
            self.assertFalse(result["all_requested_repositories_collected"])

    def test_external_prior_export_is_indexed_with_original_path(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            run, manifests = self.fixture(root)
            local = next((run / "exports").iterdir())
            original = root / "prior" / local.name
            original.parent.mkdir()
            local.rename(original)
            manifest = manifests.pop(str(local))
            manifest.update(collector_sha256="older-producer", source_url="https://github.com/a/a.git",
                            max_parse_bytes=32 * 1024**2, parse_timeout=60)
            collect.dump(original / "manifest.json", manifest)
            manifests[str(original)] = manifest
            meta = json.loads((run / "run.json").read_text())
            meta["reused_exports"] = {"a/a": {"path": str(original),
                "manifest_sha256": collect.sha256(original / "manifest.json"),
                **{k: manifest[k] for k in ("collector_sha256", "source_url", "max_parse_bytes", "parse_timeout")}}}
            collect.dump(run / "run.json", meta)
            with patch.object(collect, "verify_export", side_effect=lambda p: manifests[str(p)]):
                result = finalize_run.finalize(run)
            self.assertEqual(result["exported_repositories"], 1)
            self.assertEqual(parallel_run.read_csv(run / "corpus-index.csv")[0]["export_path"], str(original))

    def test_finalization_does_not_read_or_verify_export_data(self):
        with tempfile.TemporaryDirectory() as d:
            run, manifests = self.fixture(Path(d))
            with patch.object(collect, "verify_export", side_effect=ValueError("Checksum mismatch")):
                result = finalize_run.finalize(run, 2)
            self.assertEqual(len(result["invalid_exports"]), 0)
            self.assertEqual(result["exported_repositories"], 1)
            self.assertEqual(result["verification"], "disabled_by_user")
            self.assertFalse(result["all_requested_repositories_collected"])


if __name__ == "__main__":
    unittest.main()
