"""Focused hand-calculated checks for community fingerprint metrics."""
import unittest
from scripts.fingerprint.community import analyze


def c(identity, day, commit):
    return {"repository": "org/repo", "commit": commit, "identity": identity,
            "name": identity, "email": "", "timestamp": day, "message": ""}


class CommunityTests(unittest.TestCase):
    def test_scalar_metrics(self):
        rows = [c("a", "2024-01-01T00:00:00Z", "1"),
                c("a", "2024-01-02T00:00:00Z", "2"),
                c("b", "2024-01-03T00:00:00Z", "3"),
                c("c", "2024-01-04T00:00:00Z", "4"),
                c("d", "2024-05-01T00:00:00Z", "5"),
                c("e", "2024-05-02T00:00:00Z", "6")]
        m = analyze(rows, "2024-05-02T00:00:00Z")["metrics"]
        self.assertEqual(m["commit_count"], 6)
        self.assertEqual(m["contributor_count"], 5)
        self.assertEqual(m["core_contributor_count"], 4)
        self.assertEqual(m["one_time_ratio"], 0.8)
        self.assertEqual(m["bus_factor"], 2)
        self.assertAlmostEqual(m["gini_coefficient"], 0.13333333333333333)
        self.assertEqual(m["active_contributor_count_90d"], 2)

    def test_startup_core_transition_and_censoring(self):
        rows = [c("a", "2024-01-01T00:00:00Z", str(i)) for i in range(1, 9)]
        rows += [c("b", "2024-04-01T00:00:00Z", "b1"),
                 c("b", "2024-04-02T00:00:00Z", "b2"),
                 c("c", "2024-04-08T00:00:00Z", "c1")]
        result = analyze(rows, "2024-04-15T00:00:00Z")
        records = {row["identity"]: row for row in result["survival_records"]}
        self.assertTrue(records["a"]["baseline_core"])
        self.assertFalse(records["a"]["eligible"])
        self.assertTrue(records["b"]["event"])
        self.assertTrue(records["b"]["eligible"])
        self.assertFalse(records["c"]["event"])
        self.assertGreater(records["c"]["duration_days"], 0)
        self.assertEqual(sum(r["new_core_contributor_count"] for r in result["weekly_transitions"]), 1)

    def test_ties_cutoff_and_empty(self):
        tied = [c("z", "2024-01-01T00:00:00Z", "z"),
                c("a", "2024-01-02T00:00:00Z", "a"),
                c("late", "2024-02-02T00:00:00Z", "later")]
        result = analyze(tied, "2024-02-01T00:00:00Z")
        self.assertEqual(result["metrics"]["commit_count"], 2)
        self.assertEqual(result["metrics"]["core_contributor_count"], 2)
        empty = analyze([], "2024-02-01T00:00:00Z")
        self.assertEqual(empty["metrics"]["gini_coefficient"], 0)
        self.assertEqual(empty["metrics"]["bus_factor"], 0)
        self.assertEqual(empty["weekly_transitions"], [])
        self.assertEqual(empty["survival_records"], [])

    def test_startup_core_is_excluded_even_after_leaving_and_reentering(self):
        rows = [c("early", "2024-01-01T00:00:00Z", f"e{i}") for i in range(8)]
        rows += [c("other", "2024-01-02T00:00:00Z", "o0")]
        # By week 13, other displaces early from the current 80% core set.
        rows += [c("other", "2024-03-25T00:00:00Z", f"o{i}") for i in range(1, 40)]
        # Early later re-enters the current core set, but was a startup core entrant.
        rows += [c("early", "2024-04-01T00:00:00Z", f"late{i}") for i in range(200)]
        result = analyze(rows, "2024-04-15T00:00:00Z")
        early_record = next(r for r in result["survival_records"] if r["identity"] == "early")
        self.assertTrue(early_record["baseline_core"])
        self.assertFalse(early_record["eligible"])
        self.assertFalse(early_record["event"])
        self.assertEqual(sum(r["new_core_contributor_count"] for r in result["weekly_transitions"]), 1)
        transitioned = [identity for row in result["weekly_transitions"] for identity in row["new_core_identities"]]
        self.assertNotIn("early", transitioned)

    def test_weekly_event_time_and_zero_event_weeks_through_cutoff(self):
        rows = [c("base", "2024-01-01T00:00:00Z", f"b{i}") for i in range(8)]
        # First contribution arrives after the calendar week begins, then is
        # assessed at that week's end rather than backdated to week_start.
        rows += [c("new", "2024-03-28T12:00:00Z", f"n{i}") for i in range(40)]
        result = analyze(rows, "2024-04-22T00:00:00Z")
        record = next(r for r in result["survival_records"] if r["identity"] == "new")
        self.assertTrue(record["event"])
        self.assertGreaterEqual(record["event_time"], record["first_seen"])
        self.assertGreaterEqual(record["duration_days"], 0)
        last_week = result["weekly_transitions"][-1]
        self.assertEqual(last_week["week_start"], "2024-04-22T00:00:00Z")
        self.assertTrue(last_week["eligible_week"])
        self.assertGreater(last_week["prior_week_contributor_count"], 0)
        self.assertEqual(last_week["new_core_contributor_count"], 0)
        self.assertEqual(last_week["transition_rate"], 0)


if __name__ == "__main__":
    unittest.main()
