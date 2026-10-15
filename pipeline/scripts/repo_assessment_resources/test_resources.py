import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import contextlib
import io

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("assessment_validate", ROOT / "validate.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
pspec = importlib.util.spec_from_file_location("assessment_prompts", ROOT / "prompts.py")
prompts = importlib.util.module_from_spec(pspec)
pspec.loader.exec_module(prompts)

class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", "https://github.com/example/fixture.git"], check=True)
        for path, text in {"README.md": "A test project.\nExample intended beneficiaries.\n",
                           "LICENSE": "MIT License\nPermission is hereby granted, free of charge\n",
                           "main.py": "def service():\n    return 'fixture'\n"}.items():
            (self.repo / path).write_text(text)
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
        self.commit = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"]).decode().strip()
        self.form = json.loads((ROOT / "survey-template.json").read_text())
        self.form['oss4sg']['status'] = 'no'
        self.form['sdg_assessment']['status'] = 'no'
        self.form["repository"] = {"url": "https://github.com/example/fixture", "commit": self.commit, "name": "fixture"}
        self.form["coverage"].update(tracked_file_count=3, inspected_paths=["README.md", "LICENSE", "main.py"])
        for field in ("oss", "oss4sg", "sdg_assessment"):
            self.form[field]["rationale"] = "Synthetic fixture explanation for correspondence testing only."
        self.form["purpose"]["summary"] = "Synthetic fixture, no semantic accuracy claim."
        self.form["coverage"]["unread_reason"] = "Only cited fixture line ranges were inspected."
        self.form["coverage"]["limitations"] = ["Synthetic source correspondence fixture, not classifier truth."]
        self.form["evidence"] = [
            {"id": "E1", "path": "LICENSE", "start_line": 1, "end_line": 2,
             "quote": "MIT License", "claim": "Fixture license label"},
            {"id": "E2", "path": "README.md", "start_line": 1, "end_line": 2,
             "quote": "Example intended beneficiaries.", "claim": "Fixture purpose"},
            {"id": "E3", "path": "main.py", "start_line": 1, "end_line": 2,
             "quote": "    return 'fixture'", "claim": "Fixture implementation"},
        ]
    def tearDown(self): self.temp.cleanup()
    def check(self, form=None, **kwargs):
        return module.validate_assessment(form or self.form, repo_root=self.repo,
                                          expected_commit=self.commit,
                                          expected_url=self.form["repository"]["url"],
                                          **kwargs)
    def test_valid_fixture_correspondence(self): self.assertEqual(self.check(), [])
    def test_quote_fabrication(self):
        self.form["evidence"][0]["quote"] = "No such license line"
        self.assertTrue(any("verbatim" in x for x in self.check()))
    def test_wrong_line_range(self):
        self.form["evidence"][0]["start_line"] = 99
        self.assertTrue(self.check())
    def test_traversal(self):
        for path in ("../LICENSE", "/etc/passwd", "a/../LICENSE", "a\\LICENSE", "./LICENSE"):
            form = copy.deepcopy(self.form); form["evidence"][0]["path"] = path
            self.assertTrue(self.check(form), path)
    def test_untracked_path(self):
        self.form["evidence"][0]["path"] = "not-in-git"
        self.form["coverage"]["inspected_paths"].append("not-in-git")
        self.assertTrue(self.check())
    def test_modified_worktree_not_accepted_as_source(self):
        (self.repo / "LICENSE").write_text("Made-up license\n")
        self.form["evidence"][0]["quote"] = "Made-up license"
        self.assertTrue(self.check())
    def test_identity_commit(self):
        self.form["repository"]["commit"] = "0" * 40
        self.assertTrue(self.check())
    def test_count(self):
        self.form["coverage"]["tracked_file_count"] = 9
        self.assertTrue(self.check())
    def test_unknown_evidence_id(self):
        self.form["oss4sg"]["evidence_ids"] = ["E99"]
        self.assertTrue(self.check())
    def test_duplicate_evidence_id(self):
        self.form["evidence"][1]["id"] = "E1"
        self.assertTrue(self.check())
    def test_positive_requires_eligible_oss(self):
        self.form["oss4sg"].update(status="yes", evidence_ids=["E2", "E3"])
        self.assertTrue(self.check())
    def test_target_id_registry(self):
        self.form["sdg_assessment"]["targets"] = [{"target_id": "3.99", "status": "no", "rationale": "fixture", "evidence_ids": []}]
        self.assertTrue(self.check())
    def test_goal_target_consistency(self):
        self.form["sdg_assessment"]["goals"] = [3]
        self.assertTrue(self.check())
    def test_supported_target_requires_evidence(self):
        self.form["sdg_assessment"].update(status="yes", goals=[3], targets=[{"target_id": "3.8", "status": "yes", "rationale": "fixture", "evidence_ids": []}])
        self.assertTrue(self.check())
    def test_human_validation_not_invented(self):
        self.form["review"]["human_validation"] = "verified"
        self.assertTrue(self.check())
    def test_actual_read_receipts(self):
        self.assertTrue(self.check(observed_paths={"README.md"}))
        self.assertEqual(self.check(observed_paths={"README.md", "LICENSE", "main.py"}), [])
    def test_extra_keys_and_bool_counts(self):
        for key, value in [("unexpected", "yes"), ("tracked_file_count", True)]:
            form = copy.deepcopy(self.form); form["coverage"][key] = value
            self.assertTrue(self.check(form))
    def test_resource_cardinality_and_prompt_parity(self):
        goals = json.loads((ROOT / "sdg_targets.json").read_text())["goals"]
        self.assertEqual(len(goals), 17)
        self.assertEqual(sum(len(g["targets"]) for g in goals), 169)
        rendered = [prompts.render_prompt("https://github.com/example/{literal}", variant, self.commit) for variant in prompts.VARIANTS]
        self.assertEqual(len({p["system"] for p in rendered}), 1)
        for p in rendered: self.assertIn("example/{literal}", p["task"])
        self.assertEqual(len({p["task"] for p in rendered}), 3)
    def test_wrong_checkout_origin(self):
        subprocess.run(["git", "-C", str(self.repo), "remote", "set-url", "origin", "https://github.com/example/other"], check=True)
        self.assertTrue(any("origin" in x for x in self.check()))
    def test_initialized_full_draft_is_not_a_completed_assessment(self):
        destination = self.repo.parent / (self.repo.name + "-draft.json")
        try:
            result = module.initialize_draft("https://github.com/example/fixture", self.repo, destination, self.commit)
            form = json.loads(destination.read_text())
            self.assertFalse(result["ready_to_submit"])
            self.assertEqual(form["repository"]["commit"], self.commit)
            self.assertEqual(form["coverage"]["tracked_file_count"], 3)
            self.assertEqual(set(form), set(self.form))
            self.assertTrue(module.validate_assessment(form))
            with self.assertRaises(ValueError): module.initialize_draft("https://github.com/example/fixture", self.repo, destination)
        finally: destination.unlink(missing_ok=True)
    def test_init_rejects_identity_mismatch(self):
        with self.assertRaises(ValueError): module.initialize_draft("https://github.com/example/other", self.repo, self.repo / "unused")
        with self.assertRaises(ValueError): module.initialize_draft("https://github.com/example/fixture", self.repo, self.repo / "unused", "0" * 40)
    def test_schema_description_lists_actual_full_contract(self):
        guide = module.schema_contract()
        self.assertIn("$.evidence[].quote: string", guide)
        self.assertIn("$.sdg_assessment.targets[].target_id", guide)
        self.assertIn('"supported_inference"', guide)
        self.assertIn("$.coverage.limitations: array", guide)
        self.assertLess(len(guide), 7500)
    def test_guest_cli_reports_errors_and_exit_status(self):
        target = self.repo / "draft.json"
        target.write_text(json.dumps(self.form))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = module.main([str(target), "--repo-root", str(self.repo), "--expected-commit", self.commit])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out.getvalue())["valid"])
        self.form["sdg_assessment"]["status"] = "uncertain"
        target.write_text(json.dumps(self.form))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = module.main([str(target)])
        self.assertEqual(rc, 1)
        self.assertTrue(any("invalid enum" in err for err in json.loads(out.getvalue())["errors"]))
    def test_unfilled_placeholder_rejected(self):
        self.form["purpose"]["summary"] = "REPLACE"
        self.assertTrue(any("placeholder" in err for err in self.check()))
    def test_actual_failed_surveys_remain_rejected_without_repair(self):
        failed_path = ROOT.parent.parent / "related_work/agent_reports/2026-10-13-assessment-prompts/empirical-failures.json"
        if not failed_path.exists(): self.skipTest("Saved real failed trial artifacts unavailable")
        for row in json.loads(failed_path.read_text()):
            form = json.loads(row["files"]["final-survey-raw.txt"]["content"])
            original = copy.deepcopy(form)
            errors = module.validate_assessment(form)
            self.assertTrue(errors, row["project"])
            self.assertEqual(form, original)
    def test_all_variants_require_full_ordinary_final_without_guest_writes(self):
        tasks = []
        for variant in prompts.VARIANTS:
            prompt = prompts.render_prompt("https://github.com/example/fixture", variant, self.commit)
            task = prompt["task"]
            self.assertIn("COMPLETE form as ordinary final JSON", task)
            self.assertIn("do not write a second mandatory assessment.json", task)
            self.assertNotIn("--init", task)
            self.assertNotIn("--output", task)
            self.assertIn("--describe", task)
            self.assertIn("read_source.py", task)
            self.assertIn("actual body", task)
            self.assertIn("successful model-visible source read", task)
            self.assertIn("If corrected evidence no longer supports a yes", task)
            template = (ROOT / "survey-template.json").read_text().strip()
            self.assertEqual(task.count(template), 1)
            self.assertLess(task.index(template), task.index("--describe"))
            self.assertIn("COMPLETE tracked-file inventory", task)
            self.assertIn(self.commit, task)
            self.assertIn("assessment-progress.jsonl", task)
            self.assertIn('"step": 1, "status": "done"', task)
            self.assertIn("Report steps 1–8 through the bash tool and continue", task)
            self.assertIn("Do not send a standalone assistant answer after each step", task)
            self.assertIn("progress report, not proof of a correct judgment", task)
            self.assertIn("status=blocked", task)
            self.assertIn("status=not_applicable", task)
            for step in range(1, 10):
                self.assertIn("\n" + str(step) + ". ", task)
            normalized = task.replace(prompts.STRATEGIES[variant], "<STRATEGY>")
            normalized = normalized.replace('"variant": "' + variant + '"', '"variant": "<VARIANT>"')
            tasks.append(normalized)
        self.assertEqual(len(set(tasks)), 1)

    def test_official_target_lookup_reads_unchanged_resource(self):
        result = module.official_target("13.1")
        self.assertEqual(result["target"]["id"], "13.1")
        self.assertEqual(result["goal"], 13)
        self.assertIn("climate", result["target"]["text"])
        self.assertEqual(module.official_target("11.b")["target"]["id"], "11.b")
        with self.assertRaises(ValueError): module.official_target("3.99")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(module.main(["--target", "13.1"]), 0)
        self.assertEqual(json.loads(out.getvalue()), result)
    def test_short_raw_markdown_quotes_preserve_links_and_underscores(self):
        text = "Raw [link_label](https://example.invalid/a_b) and <span>HTML</span>."
        (self.repo / "purpose.md").write_text(text + "\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "purpose.md"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "raw evidence fixture"], check=True)
        commit = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"]).decode().strip()
        self.form["repository"]["commit"] = commit
        self.form["coverage"]["tracked_file_count"] = 4
        self.form["coverage"]["inspected_paths"].append("purpose.md")
        self.form["evidence"].append({"id": "E4", "path": "purpose.md", "start_line": 1,
                                      "end_line": 1, "quote": text, "claim": "Raw fixture."})
        self.assertEqual(module.validate_assessment(self.form, repo_root=self.repo), [])
        for altered in (text.replace("a_b", "a-b"), text.replace("[link_label](https://example.invalid/a_b)", "link_label"), text.replace("<span>HTML</span>", "HTML")):
            self.form["evidence"][-1]["quote"] = altered
            self.assertTrue(any("not verbatim" in e for e in module.validate_assessment(self.form, repo_root=self.repo)))
    def test_shape_api_separates_cross_field_errors_without_accepting_them(self):
        self.form["sdg_assessment"].update(status="no", goals=[], targets=[{
            "target_id": "3.8", "status": "yes", "rationale": "Fixture only.",
            "evidence_ids": ["E3"]}])
        self.assertEqual(module.validate_assessment_shape(self.form), [])
        errors = module.validate_assessment(self.form)
        self.assertTrue(any("yes targets require" in error for error in errors))
        self.form["sdg_assessment"].update(status="yes", goals=[3])
        self.assertEqual(module.validate_assessment(self.form), [])
    def test_shape_api_retains_all_original_enum_type_requirements(self):
        for change in ("uncertain", True, 3):
            self.form["sdg_assessment"]["status"] = change
            errors = module.validate_assessment_shape(self.form)
            self.assertTrue(errors)
            self.assertEqual(errors, module.validate_assessment(self.form))
    def test_shape_pass_does_not_validate_target_registry(self):
        self.form["sdg_assessment"]["targets"] = [{"target_id": "3.99", "status": "no", "rationale": "Fixture.", "evidence_ids": []}]
        self.assertEqual(module.validate_assessment_shape(self.form), [])
        self.assertTrue(any("unknown official" in e for e in module.validate_assessment(self.form)))
    def test_semantic_policy_is_generic_and_shared(self):
        rendered = [prompts.render_prompt("https://github.com/example/fixture", variant) for variant in prompts.VARIANTS]
        self.assertEqual(len({r["system"] for r in rendered}), 1)
        system = rendered[0]["system"]
        for phrase in ["research usefulness", "supported inference", "choose yes/no",
                       "When changing a quote", "function, method or test body",
                       "does not establish measured social impact"]:
            self.assertIn(phrase, system)
        for repo_name in ("Open Prices", "open-prices", "Ohana", "tasking-manager", "Click", "Requests"):
            self.assertNotIn(repo_name, system)
            for r in rendered: self.assertNotIn(repo_name, r["task"])

    def test_scope_and_target_wording_policy_is_shared(self):
        for variant in prompts.VARIANTS:
            rendered = prompts.render_prompt("https://github.com/example/fixture", variant)
            self.assertIn("Do not claim what unread files contain or lack", rendered["system"])
            self.assertIn("Lack of those words is not negative evidence", rendered["system"])
            self.assertIn("Bound all conclusions to the evidence inspected", rendered["system"])
            self.assertIn("no claims about unread files", rendered["task"])
            self.assertIn("literal SDG names are absent", rendered["task"])
            self.assertIn("choose no and explain the gap", rendered["task"])

    def test_rendered_identity_is_literal_and_commands_are_quoted(self):
        url = 'https://github.com/example/{literal}?x="quoted"&y=$(do-not-execute)'
        repo = '/home/agent/workspace with spaces/repo'
        resources = '/home/agent/workspace with spaces/resources'
        rendered = prompts.render_prompt(url, "evidence_first", self.commit, repo, resources)
        task = rendered["task"]
        identity = json.JSONDecoder().raw_decode(task.split("Immutable repository identity (JSON):\n", 1)[1])[0]
        self.assertEqual(identity, {"url": url, "commit": self.commit, "repo_dir": repo,
                                    "resource_dir": resources, "variant": "evidence_first"})
        import shlex
        clone = next(line.strip() for line in task.splitlines() if line.strip().startswith("git clone "))
        self.assertEqual(shlex.split(clone), ["git", "clone", "--depth", "1", "--", url, repo])
        self.assertIn("/home/agent/workspace with spaces/assessment-progress.jsonl", task)
        self.assertNotIn("REPOSITORY_URL", task)
        self.assertNotIn("PINNED_COMMIT_OR_NULL", task)
        self.assertNotIn("/home/agent/workspace/assessment-resources", task)


if __name__ == "__main__": unittest.main()
