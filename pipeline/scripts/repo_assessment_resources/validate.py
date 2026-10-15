"""Strict survey shape, cross-field consistency and optional Git source checks.

This validates evidence correspondence, not semantic entailment or label accuracy.
No third-party dependency is required; the schema keywords used by this bundle
are validated explicitly. Unsupported future keywords must be added here.
"""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

ROOT = Path(__file__).resolve().parent

def _shape(value, schema, path, errors):
    types = {"object": lambda x: isinstance(x, dict),
             "array": lambda x: isinstance(x, list),
             "string": lambda x: isinstance(x, str),
             "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
             "null": lambda x: x is None}
    if "const" in schema and (type(value) is not type(schema["const"]) or value != schema["const"]):
        errors.append(path + ": wrong constant")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(path + ": invalid enum")
    expected = schema.get("type")
    if expected:
        allowed = expected if isinstance(expected, list) else [expected]
        if not any(types[t](value) for t in allowed):
            errors.append(path + ": wrong type")
            return
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value: errors.append(path + ": missing " + key)
        if schema.get("additionalProperties") is False:
            for key in value.keys() - props.keys(): errors.append(path + ": unexpected " + key)
        for key, child in props.items():
            if key in value: _shape(value[key], child, path + "." + key, errors)
    elif isinstance(value, list):
        if len(value) < schema.get("minItems", 0): errors.append(path + ": too few items")
        if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            errors.append(path + ": duplicate items")
        for i, child in enumerate(value): _shape(child, schema["items"], path + "[" + str(i) + "]", errors)
    elif isinstance(value, str):
        if len(value) < schema.get("minLength", 0): errors.append(path + ": empty string")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            errors.append(path + ": invalid pattern")
    elif isinstance(value, int) and not isinstance(value, bool):
        if value < schema.get("minimum", value): errors.append(path + ": below minimum")
        if value > schema.get("maximum", value): errors.append(path + ": above maximum")

def safe_path(path):
    return (isinstance(path, str) and bool(path) and "\\" not in path
            and "\x00" not in path and not PurePosixPath(path).is_absolute()
            and not any(p in (".", "..", "") for p in path.split("/")))

def _git(repo_root, *args):
    return subprocess.check_output(["git", "-C", str(repo_root), *args], stderr=subprocess.PIPE)

def _normalize_url(url):
    return url.rstrip("/").removesuffix(".git")

def schema_contract():
    """Compact authoritative field/type/enum guide for a single tool response."""
    schema = json.loads((ROOT / "assessment.schema.json").read_text())
    lines = ["FULL SURVEY CONTRACT: every object field below is required; no extra keys."]
    def walk(node, path):
        if "const" in node:
            label = "exactly " + json.dumps(node["const"])
        else:
            label = str(node.get("type", "value"))
            if "enum" in node: label += " one of " + json.dumps(node["enum"])
            if "pattern" in node: label += " pattern " + node["pattern"]
            if "minimum" in node: label += " >= " + str(node["minimum"])
            if "maximum" in node: label += " <= " + str(node["maximum"])
            if node.get("minLength"): label += " nonempty"
            if node.get("minItems"): label += " at least " + str(node["minItems"]) + " item(s)"
        if node.get("type") == "object":
            label += " keys " + ",".join(node["required"])
        lines.append(path + ": " + label)
        for key, child in node.get("properties", {}).items(): walk(child, path + "." + key)
        if "items" in node: walk(node["items"], path + "[]")
    walk(schema, "$")
    lines += ["Judgments refer to central evidence IDs, not nested evidence objects.",
              "Target objects use target_id,status,rationale,evidence_ids; goal IDs are integers.",
              "quote is decoded verbatim source text, not literal backslash-n replacements.",
              "A valid form is provisional and human_validation remains not_performed."]
    return "\n".join(lines) + "\n"

def official_target(target_id):
    """Read one exact official target from the unchanged bundled source."""
    resource = json.loads((ROOT / "sdg_targets.json").read_text())
    for goal in resource["goals"]:
        for target in goal["targets"]:
            if target["id"] == target_id:
                return {"goal": goal["goal"], "goal_title": goal["title"],
                        "target": target, "source_url": goal["source_url"],
                        "resource_source_url": resource["source_url"]}
    raise ValueError("Unknown official target ID: " + target_id)

def initialize_draft(url, repo_root, output, expected_commit=None):
    """Seed only structural constants and observed Git identity; never label."""
    if re.fullmatch(r"https://github\.com/[^/\s]+/[^/\s]+/?", url) is None:
        raise ValueError("Initialization requires a public https://github.com/OWNER/REPO URL")
    origin = _git(repo_root, "remote", "get-url", "origin").decode().strip()
    if _normalize_url(origin) != _normalize_url(url):
        raise ValueError("Checkout origin differs from requested URL")
    commit = _git(repo_root, "rev-parse", "HEAD").decode().strip()
    if expected_commit is not None and commit != expected_commit:
        raise ValueError("Checkout HEAD differs from requested commit")
    tracked = _git(repo_root, "ls-tree", "-r", "--name-only", "-z", commit).split(b"\0")
    form = json.loads((ROOT / "survey-template.json").read_text())
    form["repository"] = {"url": url, "commit": commit,
                          "name": _normalize_url(url).rsplit("/", 1)[-1]}
    form["coverage"]["tracked_file_count"] = sum(bool(path) for path in tracked)
    destination = Path(output)
    if destination.exists():
        raise ValueError("Draft already exists; edit it instead of overwriting prior work")
    destination.write_text(json.dumps(form, ensure_ascii=False, indent=2) + "\n")
    return {"draft_created": True, "output": str(destination), "repository": form["repository"],
            "tracked_file_count": form["coverage"]["tracked_file_count"],
            "ready_to_submit": False,
            "next_step": "Read this whole draft, replace every REPLACE field, inspect canonical source, fill evidence and coverage, then validate. No judgment was generated."}

def validate_assessment_shape(data):
    """Return only exact schema structure/type/enum errors, without cross-rules.

    Callers may collect independent consistency, provenance and behavior errors
    together once this passes. A shape pass is never an assessment acceptance.
    """
    errors = []
    _shape(data, json.loads((ROOT / "assessment.schema.json").read_text()), "$", errors)
    return errors

def validate_assessment(data, repo_root=None, expected_url=None,
                        expected_commit=None, observed_paths=None):
    """Return errors; [] means structurally/source-correspondence valid only.

    observed_paths must be independently reconstructed from tool read receipts,
    not copied from the model's self-reported inspected_paths. Without that
    argument, actual tool inspection is deliberately not claimed validated.
    """
    errors = validate_assessment_shape(data)
    if errors: return errors
    drafted_text = {"oss.rationale": data["oss"]["rationale"],
                    "purpose.summary": data["purpose"]["summary"],
                    "oss4sg.rationale": data["oss4sg"]["rationale"],
                    "sdg_assessment.rationale": data["sdg_assessment"]["rationale"],
                    "coverage.unread_reason": data["coverage"]["unread_reason"]}
    drafted_text.update({"coverage.limitations[" + str(i) + "]": text
                         for i, text in enumerate(data["coverage"]["limitations"])})
    for where, text in drafted_text.items():
        if text == "REPLACE" or text.startswith("REPLACE:"):
            errors.append(where + ": unfilled template placeholder")
    identity = data["repository"]
    if expected_url is not None and identity["url"].rstrip("/") != expected_url.rstrip("/"):
        errors.append("repository URL differs from immutable task identity")
    if expected_commit is not None and identity["commit"] != expected_commit:
        errors.append("repository commit differs from immutable task identity")
    inspected = set(data["coverage"]["inspected_paths"])
    for path in inspected:
        if not safe_path(path): errors.append("unsafe inspected path: " + repr(path))
    for item in data["coverage"]["excluded_paths"]:
        if not safe_path(item["path"]): errors.append("unsafe excluded path: " + repr(item["path"]))
    evidence = {}
    for e in data["evidence"]:
        if e["id"] in evidence: errors.append("duplicate evidence ID: " + e["id"])
        evidence[e["id"]] = e
        if not safe_path(e["path"]): errors.append("unsafe evidence path: " + repr(e["path"]))
        if e["path"] not in inspected: errors.append(e["id"] + ": path not declared inspected")
        if observed_paths is not None and e["path"] not in observed_paths:
            errors.append(e["id"] + ": no independent tool-read receipt for cited path")
        if e["end_line"] < e["start_line"]: errors.append(e["id"] + ": reversed line range")
    def check_refs(refs, where, required=False):
        if required and not refs: errors.append(where + ": supporting evidence required")
        for ref in refs:
            if ref not in evidence: errors.append(where + ": unknown evidence ID " + ref)
    check_refs(data["oss"]["license_evidence_ids"], "oss.license_evidence_ids", data["oss"]["eligible"] == "yes")
    check_refs(data["purpose"]["evidence_ids"], "purpose.evidence_ids", data["oss4sg"]["status"] == "yes")
    check_refs(data["oss4sg"]["evidence_ids"], "oss4sg.evidence_ids", data["oss4sg"]["status"] == "yes")
    if data["oss"]["eligible"] == "yes" and not data["oss"]["license_expression"]:
        errors.append("OSS yes requires an identified main license expression")
    if data["oss4sg"]["status"] == "yes":
        if data["oss"]["eligible"] != "yes": errors.append("OSS4SG yes requires OSS eligible yes")
        if not data["purpose"]["intended_beneficiaries"] or not data["purpose"]["societal_problem"]:
            errors.append("OSS4SG yes requires beneficiaries and a societal problem")
        if data["purpose"]["social_good_intent"] not in ("explicit", "supported_inference"):
            errors.append("OSS4SG yes requires supported social-good intent")
    known_targets = {t["id"] for g in json.loads((ROOT / "sdg_targets.json").read_text())["goals"] for t in g["targets"]}
    seen_targets, supported_goals = set(), set()
    for t in data["sdg_assessment"]["targets"]:
        tid = t["target_id"]
        if tid not in known_targets: errors.append("unknown official SDG target: " + tid)
        if tid in seen_targets: errors.append("duplicate SDG target judgment: " + tid)
        seen_targets.add(tid)
        check_refs(t["evidence_ids"], "target " + tid, t["status"] == "yes")
        if t["status"] == "yes": supported_goals.add(int(tid.split(".")[0]))
    if set(data["sdg_assessment"]["goals"]) != supported_goals:
        errors.append("reported SDG goals must exactly equal goals of yes targets")
    status = data["sdg_assessment"]["status"]
    if supported_goals and status != "yes": errors.append("yes targets require SDG status yes")
    if not supported_goals and status != "no": errors.append("without a yes target SDG status must be no")
    for item in data["counterevidence"]: check_refs(item["evidence_ids"], "counterevidence")
    if repo_root is not None:
        try:
            origin = _git(repo_root, "remote", "get-url", "origin").decode().strip()
            if _normalize_url(origin) != _normalize_url(identity["url"]):
                errors.append("checked-out origin does not match assessed repository URL")
            head = _git(repo_root, "rev-parse", "HEAD").decode().strip()
            if head != identity["commit"]: errors.append("checked-out HEAD does not match assessed commit")
            tracked = set(_git(repo_root, "ls-tree", "-r", "--name-only", "-z", identity["commit"]).decode("utf-8", "strict").split("\0")) - {""}
            if data["coverage"]["tracked_file_count"] != len(tracked): errors.append("tracked_file_count does not match pinned Git tree")
            for path in inspected - tracked: errors.append("inspected path not tracked at assessed commit: " + path)
            for e in data["evidence"]:
                if not safe_path(e["path"]) or e["path"] not in tracked:
                    errors.append(e["id"] + ": citation path not tracked at assessed commit")
                    continue
                raw = _git(repo_root, "show", identity["commit"] + ":" + e["path"])
                if b"\x00" in raw: errors.append(e["id"] + ": binary citation unsupported"); continue
                lines = raw.decode("utf-8", "strict").splitlines()
                start, end = e["start_line"], e["end_line"]
                if not (1 <= start <= end <= len(lines)):
                    errors.append(e["id"] + ": line range outside source")
                elif e["quote"] not in "\n".join(lines[start - 1:end]):
                    errors.append(e["id"] + ": quotation not verbatim in cited line range")
        except (subprocess.CalledProcessError, UnicodeDecodeError, OSError) as exc:
            errors.append("Git/source validation failed: " + str(type(exc).__name__))
    return errors

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("assessment", nargs="?")
    parser.add_argument("--describe", action="store_true", help="Print the authoritative compact full-field contract")
    parser.add_argument("--target", metavar="TARGET_ID", help="Print the complete official text for one exact UN target")
    parser.add_argument("--init", metavar="URL", help="Initialize a full incomplete draft from the template and actual Git identity")
    parser.add_argument("--output", help="New draft destination for --init; existing files are never overwritten")
    parser.add_argument("--repo-root")
    parser.add_argument("--expected-url")
    parser.add_argument("--expected-commit")
    args = parser.parse_args(argv)
    if sum(bool(value) for value in (args.assessment, args.describe, args.target, args.init)) != 1:
        parser.error("Choose exactly one of ASSESSMENT, --describe, --target ID or --init URL")
    if args.describe:
        print(schema_contract(), end="")
        return 0
    try:
        if args.target:
            print(json.dumps(official_target(args.target), ensure_ascii=False, indent=2))
            return 0
        if args.init:
            if not args.repo_root or not args.output:
                parser.error("--init requires --repo-root and --output")
            print(json.dumps(initialize_draft(args.init, args.repo_root, args.output, args.expected_commit), indent=2))
            return 0
        form = json.loads(Path(args.assessment).read_text())
        errors = validate_assessment(form, args.repo_root, args.expected_url, args.expected_commit)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        errors = [str(exc)]
    print(json.dumps({"valid": not errors, "errors": errors,
                      "semantic_accuracy_validated": False,
                      "actual_tool_reads_validated": False}, indent=2))
    return int(bool(errors))

if __name__ == "__main__": raise SystemExit(main())
