import json
import unittest

from scripts.fingerprint.stability import analyze


class StabilityTests(unittest.TestCase):
    def record(self, identity, stamp, repo="r"):
        return {"repository": repo, "commit": f"{identity}-{stamp}", "identity": identity,
                "name": identity, "email": "", "timestamp": stamp, "message": ""}

    def test_three_month_window_and_right_censoring(self):
        commits = [
            self.record("a", "2024-01-10T00:00:00Z"),
            self.record("b", "2024-02-10T00:00:00Z"),
            self.record("a", "2024-04-10T00:00:00Z"),
            self.record("b", "2024-04-01T00:00:00Z"),
        ]
        result = analyze(commits, "2024-10-31T23:59:59Z", core_identities={"a"})["repositories"]["r"]
        first = result["rolling_windows"][0]
        self.assertEqual((first["active_identities"], first["joins"], first["departures"]), (2, 2, 0))
        self.assertEqual(first["join_rate"], 1.0)
        self.assertEqual(first["retention_ratio"], 1.0)
        self.assertTrue(first["departure_followup_complete"])
        self.assertEqual(result["annual_activity"]["core"]["commit_count"], 2)
        self.assertEqual(result["annual_activity"]["casual"]["commit_count"], 2)

    def test_inactivity_buffer_controls_departure_and_edges(self):
        commits = [
            self.record("a", "2024-01-01T00:00:00Z"),
            self.record("b", "2024-01-15T00:00:00Z"),
            self.record("a", "2024-02-01T00:00:00Z"),
            self.record("b", "2024-06-01T00:00:00Z"),
        ]
        result = analyze(commits, "2024-10-31T00:00:00Z", departure_months=5)["repositories"]["r"]
        jan = next(row for row in result["rolling_windows"] if row["start"] == "2024-01-01")
        self.assertEqual(jan["departures"], 1)
        self.assertEqual(jan["active_identities"], 2)
        self.assertAlmostEqual(jan["retention_ratio"], 1 / 3)
        expected = ((result["average_join_rate"] - result["average_departure_rate"])
                    / (result["average_join_rate"] + result["average_departure_rate"]))
        self.assertAlmostEqual(result["average_retention_ratio"], expected)

    def test_window_end_is_exclusive_for_new_identities(self):
        commits = [
            self.record("a", "2024-01-01T00:00:00Z"),
            self.record("b", "2024-04-01T00:00:00Z"),
        ]
        result = analyze(commits, "2024-10-31T23:59:59Z")["repositories"]["r"]
        jan = next(row for row in result["rolling_windows"] if row["start"] == "2024-01-01")
        feb = next(row for row in result["rolling_windows"] if row["start"] == "2024-02-01")
        self.assertEqual((jan["active_identities"], jan["joins"]), (1, 1))
        self.assertEqual((feb["active_identities"], feb["joins"]), (1, 1))
        self.assertNotIn("2024-08-01", [row["start"] for row in result["rolling_windows"]])
        aug = next(row for row in result["rolling_windows"] if row["start"] == "2024-07-01")
        self.assertFalse(aug["departure_followup_complete"])
        self.assertIsNone(aug["retention_ratio"])

    def test_empty_and_insufficient_history_are_json_safe(self):
        empty = analyze([], "2024-01-01T00:00:00Z")
        self.assertEqual(empty["repositories"], {})
        json.dumps(empty, allow_nan=False)
        short = analyze([self.record("a", "2024-01-01T00:00:00Z")], "2024-03-01T00:00:00Z")
        row = short["repositories"]["r"]
        self.assertEqual(row["unavailable_reason"], "history_insufficient_for_window")
        self.assertIsNone(row["average_join_rate"])
        self.assertIsNone(row["quadrant"])
        json.dumps(short, allow_nan=False)

    def test_quadrant_boundaries_and_weekends(self):
        commits = []
        for month in range(1, 7):
            commits.append(self.record("a", f"2024-{month:02d}-06T00:00:00Z"))
            commits.append(self.record("b", f"2024-{month:02d}-07T00:00:00Z"))
        result = analyze(commits, "2024-12-31T23:59:59Z", thresholds={"join": 0.1, "leave": 0.9},
                         core_identities={"a"})["repositories"]["r"]
        self.assertEqual(result["quadrant"], "attractive")
        self.assertTrue(result["sticky"])
        self.assertTrue(result["magnetic"])
        self.assertEqual(result["annual_activity"]["core"]["weekend_commit_count"], 2)
        self.assertEqual(result["annual_activity"]["casual"]["weekend_commit_count"], 2)

    def test_paper_lifecycle_stages_and_leap_aligned_day_of_year(self):
        commits = [self.record("a", "2017-01-01T00:00:00Z"),
                   self.record("a", "2023-03-01T00:00:00Z"),
                   self.record("a", "2024-03-01T00:00:00Z")]
        result = analyze(commits, "2024-12-31T23:59:59Z", core_identities={"a"})["repositories"]["r"]
        self.assertEqual([stage["stage"] for stage in result["lifecycle"]], ["early", "middle", "late"])
        self.assertTrue(all(stage["eligible"] for stage in result["lifecycle"]))
        counts = result["annual_activity"]["core"]["day_of_year_commit_counts"]
        self.assertEqual(counts[60], 2)  # March 1 aligns in leap and non-leap years.
        self.assertEqual(len(counts), 366)

    def test_lifecycle_unavailable_reason_for_immature_stage_windows(self):
        commits = [self.record("a", "2017-01-01T00:00:00Z"),
                   self.record("a", "2024-12-31T00:00:00Z")]
        result = analyze(commits, "2024-12-31T23:59:59Z", departure_months=30,
                         core_identities={"a"})["repositories"]["r"]
        late = result["lifecycle"][-1]
        self.assertTrue(late["eligible"])
        self.assertGreater(late["window_count"], 0)
        self.assertGreater(late["active_window_count"], 0)
        self.assertEqual(late["mature_window_count"], 0)
        self.assertEqual(late["unavailable_reason"], "insufficient_departure_followup")


if __name__ == "__main__":
    unittest.main()
