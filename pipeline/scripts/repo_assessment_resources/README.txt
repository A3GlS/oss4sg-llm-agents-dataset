Repository assessment resource bundle — 13 October 2026

Entry points
  prompts.py: render_prompt(url, variant='evidence_first', commit=None,
      repo_dir='/home/agent/workspace/repo',
      resource_dir='/home/agent/workspace/assessment-resources')
      returns {'system': string, 'task': string}.
  VARIANTS: baseline, evidence_first, target_first.
  validate.py: validate_assessment(data, repo_root=None, expected_url=None,
      expected_commit=None, observed_paths=None) returns a list of errors.
  validate.py: validate_assessment_shape(data) returns ONLY unchanged schema
      structure/type/enum errors. It is a safe shape guard for collecting full
      cross-field and independent source/body errors together. Shape-only passing
      is never final acceptance; retain validate_assessment and all source gates.
  Empty errors means shape/cross-field consistency, plus optional source
      correspondence; it does not mean label accuracy or semantic entailment.

The default prompt asks the agent to establish the facts first. The baseline
leaves the order open and target_first starts with the official SDG targets.
The three prompts share an evidence policy and the same output instructions.
The initial response and review can use text or JSON. Five independent
voters receive the evidence and both responses and return structured votes.

Use the survey schema and validation helpers below for optional structured
assessments. The normal voting path does not require a filled survey template.

Guest contract and lookup helpers (no model call or VM control):
  python3 RESOURCE_DIR/validate.py --describe
    prints every required key/type/enum in one bounded authoritative guide.
  python3 RESOURCE_DIR/validate.py --target 11.b
    returns the full official definition from the unchanged UN resource. Exact
    IDs only; unknown IDs fail, and no repository relevance judgment is generated.

Optional draft/audit helpers; not required by the final-output workflow:
  python3 RESOURCE_DIR/validate.py --init https://github.com/OWNER/REPO \
      --repo-root REPO_DIR --output /home/agent/workspace/assessment.json
    copies the entire template and fills actual origin/HEAD/tracked count only;
    refuses origin/commit mismatch or overwriting an existing draft. No purpose,
    eligibility or SDG judgment is generated; this incomplete draft is not valid.
  python3 RESOURCE_DIR/validate.py /home/agent/workspace/assessment.json \
      --repo-root REPO_DIR --expected-url https://github.com/OWNER/REPO
    returns JSON valid/errors and exit 0/1. A source-correspondence pass remains
    distinct from the host's canonical model-visible read checks and semantics.

assessment.schema.json defines the optional structured survey. The central evidence
ledger has id/path/start_line/end_line/quote/claim. Judgments reference those IDs.
survey-template.json is an intentionally incomplete skeleton, not a valid result.
Every field is required; extra fields, invented review statuses and certifications
are rejected. goals contains only goals with supported target judgments.

The full 17 official UN goals and 169 target texts are in sdg_targets.json;
sdg_goals.txt is the short index. sdg-guide.txt explains all 17 goals with
project-authored interpretation guidance and official source links; it does not
replace full target wording.
osi_licenses.json contains 141 non-deprecated SPDX identifiers
marked OSI-approved at download time. It is an identification aid, not a legal
audit or automatic permission to mark a discovered license eligible. A compound
license expression and exceptions require inspection of the main license scope.
Raw download sizes, URLs, retrieval times and hashes are in resource_receipts.json.

Optional source checking uses Git objects at the declared commit, not mutable
working files. It checks tracked paths, file count, quotation/line correspondence
and HEAD/task identity. observed_paths must come from independently recorded
tool reads; never pass the model's own coverage list as independent evidence.
When absent, actual inspection is not claimed validated. The orchestrator also
retains the Git inventory, cited source excerpts and raw action transcript.

Run focused local tests:
  PYTHONDONTWRITEBYTECODE=1 python3 scripts/repo_assessment_resources/test_resources.py -v
The saved-trial test skips when the private trial file is unavailable.
These tests use temporary repositories and do not measure label accuracy.
