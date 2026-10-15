import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from .context import compare, extend_reference
from .run import repository_link
from .checks import assess
from .test_pipeline import fixture
from .run import project_analysis
from .cohort import summaries
from .data import load_index
from types import SimpleNamespace


class ContextTests(unittest.TestCase):
    def test_repository_links_are_canonical_and_reject_non_repository_inputs(self):
        expected = ("example/repo", "https://github.com/example/repo.git")
        for value in ("Example/Repo", "https://github.com/Example/Repo/", "https://www.github.com/Example/Repo.git"):
            self.assertEqual(repository_link(value), expected)
        for value in ("https://evil.test/a/b", "https://github.com/a/b/tree/main", "https://secret@github.com/a/b", "a/..", "a/b;touch x", "https://github.com/a/b?token=secret"):
            with self.assertRaises(ValueError): repository_link(value)

    def test_current_maturity_is_frozen_reference_relative_and_excludes_self_from_peers(self):
        members=[]
        for i,age in enumerate((100,200,300,400)):
            members.append({"repository":str(i),"group":"OSS4SG","metrics":{"project_age_days":age,"commit_count":i+1},"stability":{},"community":{"survival_records":[]}})
        reference=extend_reference({"repositories":[p["repository"] for p in members]},members)
        before=copy.deepcopy(reference)
        candidate={"repository":"new","metrics":{"project_age_days":150,"commit_count":2}}
        result=compare(candidate,reference)
        self.assertEqual(result["maturity"]["phase"],"early")
        self.assertEqual(result["maturity"]["thresholds"]["early_max_days"],175)
        self.assertEqual(result["metric_comparisons"]["commit_count"]["groups"]["OSS4SG"]["percentile"],37.5)
        candidate["metrics"]["project_age_days"]=10000
        self.assertEqual(compare(candidate,reference)["maturity"]["phase"],"late")
        own=compare(members[0],reference)
        self.assertTrue(own["excluded_self"])
        self.assertEqual(own["metric_comparisons"]["commit_count"]["groups"]["OSS4SG"]["n"],3)
        self.assertEqual(reference,before)

    def test_arithmetic_checks_detect_inconsistent_numbers_without_raw_reads(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);fixture(root/"export")
            args=SimpleNamespace(cutoff=None,include_bots=False,join_threshold=.182,leave_threshold=.164,github_cache=None,refresh_github=False,offline=True)
            p=project_analysis(root/"export",{},root,args)
            self.assertEqual(p["checks"]["status"],"passed")
            p["metrics"]["commit_count"]+=1
            with patch("gzip.open",side_effect=AssertionError("must not reread raw files")):
                result=assess(p)
            self.assertEqual(result["status"],"failed")
            self.assertIn("commit_count_matches_identity_totals",result["failed_checks"])

    def test_cli_bad_link_fails_before_collection(self):
        with tempfile.TemporaryDirectory() as temporary:
            result=subprocess.run([sys.executable,"-m","scripts.fingerprint","run","--repository","https://evil.test/a/b","--output",temporary],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertFalse((Path(temporary)/"exports").exists())

    def test_summary_arithmetic_effect_direction_and_finite_pairing(self):
        projects=[{"group":"A","metrics":{"x":3,"y":7}}, {"group":"A","metrics":{"x":7,"y":3}},
                  {"group":"B","metrics":{"x":1,"y":9}}, {"group":"B","metrics":{"x":1,"y":9}},
                  {"group":"A","metrics":{"x":float('nan'),"y":None}}]
        result=summaries(projects)
        self.assertEqual(result["groups"]["A"]["x"],{"n":2,"mean":5,"median":5,"q1":4.,"q3":6.,"min":3,"max":7})
        comparison=next(r for r in result["comparisons"] if r["metric"]=="x")
        self.assertEqual(comparison["cliffs_delta_a_minus_b"],1)
        self.assertEqual(comparison["n_a"],2)
        corr=result["spearman"][0]
        self.assertAlmostEqual(corr["rho"],-1)
        self.assertEqual(corr["n"],4)

    def test_collapsed_age_quartiles_are_middle_not_early(self):
        reference={"repositories":[],"maturity":{"OSS4SG":{"n":2,"early_max_days":100,"late_min_days":100}}}
        result=compare({"repository":"new","metrics":{"project_age_days":100}},reference)
        self.assertEqual(result["maturity"]["phase"],"middle")

    def test_index_uses_saved_paths_relative_to_index_and_skips_unattempted(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"index.csv"
            path.write_text('repository,collection_status,export_path\na/b,exported,exports/abc\nc/d,failed,\ne/f,unattempted_or_interrupted,\n')
            self.assertEqual(load_index(path),[Path(temporary).resolve()/"exports/abc"])

    def test_render_uses_derived_results_when_original_export_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);fixture(root/"export")
            output=root/"report"
            command=[sys.executable,"-m","scripts.fingerprint","run","--exports",str(root/"export"),"--output",str(output),"--offline","--no-plots"]
            first=subprocess.run(command,capture_output=True,text=True)
            self.assertEqual(first.returncode,0,first.stderr)
            (root/"export").rename(root/"unavailable-export")
            rendered=subprocess.run([sys.executable,"-m","scripts.fingerprint","render","--output",str(output)],capture_output=True,text=True)
            self.assertEqual(rendered.returncode,0,rendered.stderr)
            self.assertTrue((output/"index.html").exists())
            self.assertTrue((output/"methods.html").exists())
            self.assertEqual(len(list((output/"figures").glob('*.svg'))),8)
            for path in (output/"projects").glob('*/index.html'):
                self.assertEqual(path.read_text().count('Full result and method →'),19)


if __name__=="__main__": unittest.main()
