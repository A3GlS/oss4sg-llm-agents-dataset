import unittest

from scripts.fingerprint.lifecycle_comparison import compare


class LifecycleComparisonTests(unittest.TestCase):
    def project(self, group, value, stage="early", eligible=True):
        return {"group": group, "stability": {"lifecycle": [{
            "stage": stage, "eligible": eligible, "average_retention_ratio": value,
        }]}}

    def test_stage_rankings_use_local_anova_and_group_statistics(self):
        projects = [self.project("OSS", value) for value in (0.0, 0.02, 0.01)]
        projects += [self.project("OSS4SG", value) for value in (0.8, 0.82, 0.81)]
        result = compare(projects)
        early = result["stages"]["early"]
        self.assertEqual(early["groups"]["OSS"]["rank"], 1)
        self.assertEqual(early["groups"]["OSS4SG"]["rank"], 2)
        self.assertEqual(early["groups"]["OSS"]["n"], 3)
        self.assertAlmostEqual(early["groups"]["OSS"]["iqr"], 0.01)
        self.assertEqual(early["clusters"], [["OSS"], ["OSS4SG"]])
        self.assertIn("not canonical Scott-Knott ESD", result["method"])

    def test_nonsignificant_groups_share_rank_and_ineligible_values_are_omitted(self):
        projects = [self.project("A", 0.2), self.project("A", 0.21),
                    self.project("B", 0.2), self.project("B", 0.21),
                    self.project("C", 0.99, eligible=False)]
        result = compare(projects)
        early = result["stages"]["early"]
        self.assertEqual(early["groups"]["A"]["rank"], early["groups"]["B"]["rank"])
        self.assertNotIn("C", early["groups"])
        self.assertEqual(result["stages"]["middle"]["status"], "unavailable")

    def test_empty_inputs_are_json_serializable(self):
        import json
        result = compare([])
        self.assertEqual(result["stages"]["late"]["status"], "unavailable")
        json.dumps(result, allow_nan=False)

    def test_original_splitter_accepts_distinct_constant_groups(self):
        projects = [self.project("A", 0.2), self.project("A", 0.2),
                    self.project("B", 0.8), self.project("B", 0.8)]
        result = compare(projects)["stages"]["early"]
        self.assertEqual(result["clusters"], [["A"], ["B"]])

    def test_all_six_ecosystem_stage_groups_are_ranked_jointly(self):
        projects = []
        for stage_index, stage in enumerate(("early", "middle", "late")):
            for group_index, group in enumerate(("A", "B")):
                mean = (stage_index * 2 + group_index) / 5
                projects.extend([self.project(group, mean, stage), self.project(group, mean + .01, stage)])
        result = compare(projects)
        self.assertEqual(len(result["joint_ranking"]["ranks"]), 6)
        self.assertGreater(result["stages"]["late"]["groups"]["A"]["rank"], result["stages"]["early"]["groups"]["A"]["rank"])

    def test_equal_means_have_deterministic_source_group_order(self):
        projects = [self.project("Z", 0.4), self.project("A", 0.4)]
        result = compare(projects)
        self.assertEqual(result["joint_ranking"]["clusters"], [["early::A", "early::Z"]])


if __name__ == "__main__":
    unittest.main()
