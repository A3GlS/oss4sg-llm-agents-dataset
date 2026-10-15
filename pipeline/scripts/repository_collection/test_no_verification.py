"""The production collection path must never invoke the offline verifier."""
from pathlib import Path
import unittest
from unittest.mock import patch

import collect
import test_collect


class NoVerificationTests(unittest.TestCase):
    def test_extract_save_cleanup_and_reuse_without_verification(self):
        fixture = test_collect.LifecycleTests()
        fixture.setUp()
        try:
            with patch.object(collect, "verify_export", side_effect=AssertionError("Unexpected verification")):
                result = fixture.collect()
                self.assertEqual(result["status"], "exported_clone_deleted")
                self.assertEqual(fixture.collect()["status"], "already_exported")
                self.assertEqual(list(fixture.scratch.iterdir()), [])
                self.assertEqual(test_collect.table(result["path"], "comments.csv.gz")[0]["text"], "# clinic comment")
                self.assertTrue((Path(result["path"]) / "manifest.json").exists())
        finally:
            fixture.tearDown()


if __name__ == "__main__":
    unittest.main()
