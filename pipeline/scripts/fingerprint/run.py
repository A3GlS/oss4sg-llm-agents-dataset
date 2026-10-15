"""One pipeline: existing exports -> 19 analyses -> reference and project pages."""
from __future__ import annotations
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import subprocess
import sys
import traceback
import re
from urllib.parse import urlsplit
from . import VERSION, community, stability
from .cohort import overlap, summaries, build_reference, km, survival_comparison
from .data import discover_exports, load_export, load_index
from .github_counts import fetch
from . import snapshot
from .lifecycle_comparison import compare as compare_lifecycle
from .context import enrich, extend_reference, compare as compare_reference
from .checks import assess

ANALYSES = ["Project popularity", "Project activity", "Community composition", "Commit-message characteristics",
            "Current source characteristics", "Contributor overlap", "Contributor joining and leaving",
            "Community stability", "Lifecycle retention", "Annual contribution activity", "Weekend contributions",
            "Contribution inequality", "Commit-based bus factor", "One-time participation", "Recently active contributors",
            "Newcomer-to-core transitions", "Time-to-core survival", "Adjusted core-achievement comparison", "Corporate participation proxy"]

METHODS = [
    "github_counts.fetch: cached stars, forks and subscribers; missing totals remain null.",
    "Commit count after cutoff/bot/identity preprocessing; GitHub issue and PR aggregate totals. Closed PRs include merged PRs.",
    "community.analyze: minimum descending-count contributor set reaching 80% of commits; deterministic lexical tie break.",
    "Mean Unicode character count of stripped complete commit messages, including message body.",
    "snapshot.analyze: mapped tracked HEAD blobs and collector comment byte spans; current README text.",
    "cohort.overlap: each contributor counted once for membership in another supplied same-group/different-group repository; thresholds 1/5/10 in cohort output.",
    "stability.analyze: rolling three-month windows, monthly steps, first-to-last active spans, 150-day departure follow-up.",
    "Join/departure quadrant at common fixed thresholds; sticky=low departure, magnetic=high joining.",
    "Lifecycle early 0–25%, middle 25–75%, late 75–100% of first-to-last commit span; seven-year eligibility; retention=(join−leave)/(join+leave).",
    "Core/casual commits binned by UTC month/day into 366 leap-calendar bins; plot uses independent min–max scaling.",
    "Saturday/Sunday UTC commits divided by group commit count; core/casual assessed over the full observation period.",
    "Gini coefficient of contributor commit counts; authors with no commits are outside the population.",
    "Minimum descending-count contributor set reaching 50% of commits; commit-based proxy for knowledge concentration.",
    "Contributors with exactly one observed commit divided by all observed contributors.",
    "Contributors whose last commit is within 90 days before supplied cutoff, divided by observed contributors.",
    "Cumulative 80% core set recomputed weekly; first-time entrants after first 12 project weeks divided by prior cumulative contributor count; zero-event weeks retained.",
    "Kaplan–Meier time from first commit to first eligible weekly core assessment; non-events censored at cutoff, startup core entrants excluded.",
    "Cohort log-rank and unpenalized Cox model: OSS4SG indicator + individual total commit count; fit availability and PH diagnostics reported.",
    "Normalized email-domain heuristic excluding a documented personal/anonymous provider list and academic suffixes; not verified employment."
]


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [clean(v) for v in value]
    if hasattr(value, "item"):
        return clean(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean(data), indent=2, allow_nan=False) + "\n", encoding="utf-8")


def table(path, rows):
    keys = sorted({key for row in rows for key in row})
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def labels(path):
    if not path:
        return {}
    source = Path(path)
    if source.suffix == ".json":
        rows = json.loads(source.read_text())
        if isinstance(rows, dict):
            rows = rows.get("projects", [])
    else:
        with source.open(newline="", encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
    result = {}
    for row in rows:
        name, url = repository_link(row["repository"].strip())
        if row.get("url"):
            actual, url = repository_link(row["url"])
            if actual != name:
                raise ValueError("Project label and URL name different repositories: " + name)
        if name in result:
            raise ValueError("Duplicate repository in project labels: " + name)
        group = row.get("group") or row.get("study_class") or "unlabeled"
        result[name] = {**row, "group": group, "repository": name, "url": url}
    return result


def repository_link(value):
    """Canonical public GitHub repository URL, with no shell interpolation."""
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.netloc.lower() not in ("github.com", "www.github.com") or parsed.query or parsed.fragment:
            raise ValueError("Use an HTTPS github.com repository link without credentials, query or fragment")
        value = parsed.path.strip("/")
        if value.endswith(".git"):
            value = value[:-4]
    parts = value.strip("/").split("/")
    if len(parts) != 2 or any(p in (".", "..") or not re.fullmatch(r"[\w.-]+", p, re.ASCII) for p in parts):
        raise ValueError("Repository must be owner/name or https://github.com/owner/name")
    name = "/".join(parts).lower()
    return name, "https://github.com/" + name + ".git"


def affiliation(commits):
    personal = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "live.com", "icloud.com", "me.com", "aol.com",
                "protonmail.com", "proton.me", "users.noreply.github.com", "localhost", "example.com"}
    counts = Counter()
    seen = set()
    for row in commits:
        if row["identity"] in seen:
            continue
        seen.add(row["identity"])
        domain = row["email"].rsplit("@", 1)[-1] if "@" in row["email"] else ""
        if not domain or "." not in domain:
            category = "unknown"
        elif domain in personal or domain.endswith(".users.noreply.github.com"):
            category = "personal_or_anonymous"
        elif domain.endswith((".edu", ".ac.uk", ".edu.au", ".ac.jp", ".edu.cn")):
            category = "academic"
        else:
            category = "nonpersonal_domain_proxy"
        counts[category] += 1
    return {"contributors": len(seen), "counts": dict(counts),
            "nonpersonal_domain_ratio": counts["nonpersonal_domain_proxy"] / len(seen) if seen else None,
            "limitation": "Email-domain heuristic, not verified corporate employment; foundations and other organizations may be included. Original code's owner-list proxy differs from the paper's email-domain description."}


def experiment(number, values, project, *, status="available", reason=None, method=None):
    return {"analysis_id": f"{number:02d}", "name": ANALYSES[number - 1], "status": status, "reason": reason,
            "input": {"export": project["export"], "repository": project["repository"],
                      "snapshot_commit": project["snapshot_commit"], "cutoff": project["cutoff"]},
            "method": method or METHODS[number - 1], "implementation_method": METHODS[number - 1],
            "method_notes": "../../../run.json (method_notes)", "output": values}


def project_analysis(export, label, output, args):
    data = load_export(export, args.cutoff, not args.include_bots)
    name = data["manifest"]["repository"].lower()
    print("Analyzing " + name, flush=True)
    commits = data["commits"]
    c = community.analyze(commits, data["cutoff"])
    counts = Counter(r["identity"] for r in commits)
    core_ids = community._core(counts, 0.8)
    all_stability = stability.analyze(commits, data["cutoff"], thresholds={"join": args.join_threshold, "leave": args.leave_threshold}, core_identities=core_ids)
    s = all_stability["repositories"].get(name, {"annual_activity": {}, "lifecycle": [], "quarterly": [], "rolling_windows": []})
    gh = fetch(name, args.github_cache or output / "github-cache", args.refresh_github, args.offline)
    source = snapshot.analyze(Path(export))
    messages = [len(r["message"].strip()) for r in commits]
    metrics = {**c["metrics"], **gh["counts"], **source["metrics"],
               "average_commit_message_length": sum(messages) / len(messages) if messages else None,
               "average_join_rate": s.get("average_join_rate"), "average_departure_rate": s.get("average_departure_rate"),
               "retention_ratio": s.get("average_retention_ratio")}
    transitions = [w["transition_rate"] for w in c["weekly_transitions"] if w["eligible_week"]]
    metrics["mean_weekly_core_transition_rate"] = sum(transitions) / len(transitions) if transitions else None
    a = affiliation(commits)
    metrics["nonpersonal_domain_ratio"] = a["nonpersonal_domain_ratio"]
    metrics["bus_factor_ratio"] = metrics["bus_factor"] / metrics["contributor_count"] if metrics["contributor_count"] else None
    # Retain raw units and explicitly named size-normalized counterparts.
    # Ratios, code size itself, and message lengths are not divided by size.
    code_size = metrics["code_characters"]
    for key in ("stars", "forks", "subscribers", "commit_count", "contributor_count",
                "core_contributor_count", "open_issues", "closed_issues", "open_prs", "closed_prs", "merged_prs", "bus_factor"):
        metrics[key + "_per_code_character"] = metrics[key] / code_size if code_size and metrics.get(key) is not None else None
    fit = km(c["survival_records"])
    p = {"repository": name, "key": hashlib.sha256(name.encode()).hexdigest()[:20], "group": label.get("group", "unlabeled"),
         "label_provenance": label.get("label_provenance", label.get("label_status", "User-provided group; not revalidated")),
         "snapshot_commit": data["manifest"]["snapshot_commit"], "cutoff": data["cutoff"], "export": data["path"],
         "community": c, "stability": s, "stability_notes": all_stability["source_notes"],
         "identity_counts": dict(counts), "metrics": metrics, "github": gh, "snapshot": source,
         "contribution_distribution": [{"commits": n, "contributors": people} for n, people in sorted(Counter(counts.values()).items())],
         "survival": fit, "affiliation": a, "exclusions": data["excluded"], "analyses": [],
         "provenance": {"collector_sha256": data["manifest"].get("collector_sha256"), "identity_method": data["identity_method"],
                        "history_scope": data["history_scope"], "bot_filter": not args.include_bots}}
    enrich(p)
    p["paper_eligibility"] = {"minimum_10_contributors": metrics["contributor_count"] >= 10,
                              "minimum_500_commits": metrics["commit_count"] >= 500,
                              "minimum_50_closed_prs": metrics["closed_prs"] >= 50 if metrics.get("closed_prs") is not None else None,
                              "over_one_year_observation_age": metrics["project_age_days"] > 365.25 if metrics["project_age_days"] is not None else False,
                              "active_in_last_year": metrics["days_since_last_commit"] <= 365.25 if metrics["days_since_last_commit"] is not None else False}
    p["checks"] = assess(p)
    return p


def write_analyses(p, shared_model, output):
    metrics, c, s = p["metrics"], p["community"], p["stability"]
    selected = lambda keys: {key: metrics.get(key) for key in keys}
    def counts_result(number, keys):
        vals = selected(keys)
        missing = [key for key, val in vals.items() if val is None]
        result = experiment(number, vals, p, status="partial" if missing else "available", reason="Missing GitHub totals: " + ", ".join(missing) if missing else None)
        result["input"]["github_fetched_at"] = p["github"]["fetched_at"]
        return result
    annual = s.get("annual_activity", {})
    items = [counts_result(1, ["stars", "forks", "subscribers"]),
             counts_result(2, ["commit_count", "open_issues", "closed_issues", "open_prs", "closed_prs", "merged_prs"]),
             experiment(3, selected(["contributor_count", "core_contributor_count", "core_ratio"]), p),
             experiment(4, selected(["average_commit_message_length"]), p),
             experiment(5, p["snapshot"], p, status="partial" if metrics["unparsed_source_files"] or p["snapshot"]["coverage_gaps"] else "available",
                        reason="Some source files have parser/decoding coverage gaps; see output.coverage_gaps" if metrics["unparsed_source_files"] or p["snapshot"]["coverage_gaps"] else None),
             experiment(6, p["overlap"], p, status="partial" if p["overlap"]["cohort_projects"] < 2 else "available",
                        reason="Overlap requires other supplied repositories; frozen radar references do not retain contributor identities" if p["overlap"]["cohort_projects"] < 2 else None),
             experiment(7, {"summary": selected(["average_join_rate", "average_departure_rate"]), "windows": s.get("rolling_windows", [])}, p,
                        status="available" if s.get("average_departure_rate") is not None else "unavailable", reason=s.get("unavailable_reason")),
             experiment(8, {**{key: s.get(key) for key in ["quadrant", "sticky", "magnetic", "thresholds"]},
                            "reference_position": {k: p["reference_context"]["metric_comparisons"].get(k) for k in ("average_join_rate", "average_departure_rate")}}, p,
                        status="available" if s.get("quadrant") else "unavailable", reason=s.get("unavailable_reason")),
             experiment(9, {"stages": s.get("lifecycle", []), "current_maturity": p["reference_context"]["maturity"]}, p, status="available" if any(r.get("average_retention_ratio") is not None for r in s.get("lifecycle", [])) else "unavailable",
                        reason=None if any(r.get("average_retention_ratio") is not None for r in s.get("lifecycle", [])) else "Needs seven-year history and mature observed stage windows",
                        method="Paper retention ratio (join−leave)/(join+leave), early/middle/late age stages; source differences in run method notes."),
             experiment(10, annual, p, method="Month/day aligned in a 366-bin leap calendar; core/casual series may be min–max scaled for plotting."),
             experiment(11, {group: {k: row[k] for k in ["weekend_commit_count", "weekend_commit_share", "commit_count"]} for group, row in annual.items()}, p),
             experiment(12, selected(["gini_coefficient"]), p),
             experiment(13, selected(["bus_factor"]), p, method="Smallest contributor set reaching 50% of commits."),
             experiment(14, selected(["one_time_ratio", "one_time_contributor_count"]), p),
             experiment(15, selected(["active_ratio_90d", "active_contributor_count_90d"]), p),
             experiment(16, {"mean_weekly_rate": metrics["mean_weekly_core_transition_rate"], "weeks": c["weekly_transitions"]}, p,
                        status="available" if metrics["mean_weekly_core_transition_rate"] is not None else "unavailable", reason=None if metrics["mean_weekly_core_transition_rate"] is not None else "No eligible post-startup weeks"),
             experiment(17, {**p["survival"], "group_comparison": {k: shared_model.get(k) for k in ("logrank_p", "eligible_contributors", "events")}}, p, status=p["survival"]["status"], reason=p["survival"].get("reason")),
             experiment(18, {"cohort_result": "../../../survival-comparison.json", **shared_model}, p, status=shared_model["status"], reason=shared_model.get("reason")),
             experiment(19, p["affiliation"], p, status="proxy", method="Paper email-domain proxy; source owner-list implementation differs.")]
    folder = output / "projects" / p["key"] / "analyses"
    for number, item in enumerate(items, 1):
        if not metrics["commit_count"] and number in (3, 4, 10, 11, 12, 13, 14, 15, 19):
            item.update(status="unavailable", reason="No eligible commits at the observation cutoff")
        filename = f"{number:02d}.json"
        dump(folder / filename, item)
        p["analyses"].append({"id": number, "name": item["name"], "status": item["status"], "filename": filename, "reason": item["reason"]})
    # Public page never displays contributor identities. This research JSON retains
    # provenance and detailed derived records, so it is not a public deployment.
    dump(folder.parent / "project.json", {key: val for key, val in p.items() if key not in ("commits", "identity_counts")})
    dump(folder.parent / "reference-comparison.json", p["reference_context"])
    dump(folder.parent / "analysis-checks.json", p["checks"])
    table(folder.parent / "weekly-transitions.csv", [{k: v for k, v in row.items() if k != "new_core_identities"} for row in c["weekly_transitions"]])
    table(folder.parent / "join-leave.csv", s.get("rolling_windows", []))


def run(args):
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    mapping = labels(args.projects or args.labels)
    if getattr(args, "repository", None):
        args.exports = str(output / "exports")
        args.collect = True
        mapping = {}
        for link in args.repository:
            name, url = repository_link(link)
            mapping[name] = {"repository": name, "url": url, "group": args.group,
                             "label_provenance": "User-provided group for direct repository input"}
    failures, collection = [], []
    if args.collect:
        if not mapping or not args.exports:
            raise ValueError("--collect requires --projects/--labels and --exports")
        collector = Path(__file__).resolve().parents[1] / "repository_collection" / "collect.py"
        for repo, row in mapping.items():
            print("Collecting " + repo, flush=True)
            command = [args.collector_python or sys.executable, str(collector), "collect", "--repository", repo,
                       "--url", row.get("url") or "https://github.com/" + repo + ".git", "--output", args.exports,
                       "--scratch", args.scratch or str(output / "scratch")]
            result = subprocess.run(command, capture_output=True, text=True)
            collection.append({"repository": repo, "exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr})
            if result.returncode:
                failures.append({"repository": repo, "stage": "collection", "error": result.stderr[-2000:]})
        dump(output / "collection.json", collection)
    paths = load_index(args.index) if args.index else discover_exports(args.exports)
    projects, seen_repositories = [], set()
    for path in paths:
        try:
            manifest = json.loads((path / "manifest.json").read_text())
            name = manifest["repository"].lower()
            if (args.projects or getattr(args, "repository", None)) and name not in mapping:
                continue
            if name in seen_repositories:
                raise ValueError("Duplicate repository export in input: " + name)
            p = project_analysis(path, mapping.get(name, {}), output, args)
            projects.append(p)
            seen_repositories.add(name)
            if p["checks"]["status"] == "failed":
                failures.append({"repository": name, "stage": "analysis_arithmetic", "failed_checks": p["checks"]["failed_checks"]})
        except Exception as exc:
            failures.append({"export": str(path), "stage": "analysis", "error": type(exc).__name__ + ": " + str(exc)})
            print(traceback.format_exc(), file=sys.stderr)
    if not projects:
        dump(output / "run.json", {"status": "failed", "failures": failures})
        raise ValueError("No projects could be analyzed")
    overlap_rows, sensitivity = overlap(projects)
    for p in projects:
        p["overlap"] = overlap_rows[p["repository"]]
        p["metrics"].update({k: v for k, v in p["overlap"].items() if k.endswith("_ratio")})
        p.pop("commits", None)
    summary = summaries(projects)
    reference_projects = [p for p in projects if p["group"] in ("OSS4SG", "conventional_OSS")]
    reference = json.loads(Path(args.reference).read_text()) if args.reference else extend_reference(
        build_reference(reference_projects or projects, summaries(reference_projects or projects)), reference_projects or projects)
    if not args.reference:
        reference["producer"] = {"pipeline_version": VERSION, "fitted_at": datetime.now(timezone.utc).isoformat(),
                                 "input_scope": "Only supplied labeled reference groups, or supplied roster when none are labeled"}
    threshold = {"join": args.join_threshold, "leave": args.leave_threshold}
    reference["stability_thresholds"] = threshold
    for p in projects:
        p["reference_context"] = compare_reference(p, reference)
    model = survival_comparison(projects)
    dump(output / "survival-comparison.json", model)
    dump(output / "lifecycle-comparison.json", compare_lifecycle(projects))
    profiles = {}
    for group in sorted({p["group"] for p in projects}):
        rows = [p["stability"] for p in projects if p["group"] == group and p["stability"].get("quadrant")]
        profiles[group] = {"eligible_projects": len(rows), "quadrants": dict(Counter(r["quadrant"] for r in rows)),
                           "sticky_share": sum(r["sticky"] for r in rows) / len(rows) if rows else None,
                           "magnetic_share": sum(r["magnetic"] for r in rows) / len(rows) if rows else None}
    dump(output / "stability-profiles.json", profiles)
    for p in projects:
        write_analyses(p, model, output)
    table(output / "project-metrics.csv", [{"repository": p["repository"], "group": p["group"], **p["metrics"]} for p in projects])
    table(output / "group-summary.csv", summary["rows"])
    table(output / "comparisons.csv", summary["comparisons"])
    table(output / "correlations.csv", summary["spearman"])
    table(output / "contributor-comparisons.csv", [r for r in summary["comparisons"] if r["metric"] == "contributor_count"])
    table(output / "normalization.csv", [{"repository": p["repository"], "code_characters": p["metrics"]["code_characters"],
          **{k: v for k, v in p["metrics"].items() if k.endswith("_per_code_character") or k == "bus_factor_ratio"}} for p in projects])
    table(output / "paper-eligibility.csv", [{"repository": p["repository"], **p["paper_eligibility"],
          "all_criteria_met": all(v is True for v in p["paper_eligibility"].values()),
          "missing_criteria": ";".join(k for k, v in p["paper_eligibility"].items() if v is None)} for p in projects])
    dump(output / "analysis-checks.json", {p["repository"]: p["checks"] for p in projects})
    dump(output / "group-summary.json", summary)
    dump(output / "overlap-sensitivity.json", sensitivity)
    dump(output / "reference.json", reference)
    status_counts = Counter(a["status"] for p in projects for a in p["analyses"])
    receipt = {"pipeline_version": VERSION, "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(),
               "status": "partial" if failures else "completed", "projects": len(projects), "analyses_per_project": 19,
               "analysis_status_counts": dict(status_counts), "failures": failures,
               "repositories": [p["repository"] for p in projects], "stability_thresholds": threshold,
               "reference_input": args.reference, "reference_fitted_on": reference["repositories"],
               "arithmetic_checks": {p["repository"]: p["checks"]["status"] for p in projects},
               "parameters": {"core_fraction": .8, "bus_factor_fraction": .5, "startup_exclusion_weeks": 12,
                              "active_days": 90, "rolling_window_months": 3, "departure_followup_days": 150,
                              "lifecycle_eligibility_years": 7, "lifecycle_fraction_boundaries": [0, .25, .75, 1],
                              "explicit_cutoff": args.cutoff, "include_bots": args.include_bots,
                              "github_offline": args.offline, "github_refresh": args.refresh_github},
               "method_notes": {"community": community.source_notes(), "stability": projects[0]["stability_notes"],
                                "identity": "Normalized email identity; full MSN name bridging not replicated. All exported branch/tag commits are included.",
                                "snapshot": projects[0]["snapshot"]["limitations"],
                                "cohort_filter": "All supplied projects retained. Original papers' activity/history/popularity filters are not applied automatically; choose a comparable roster explicitly.",
                                "normalization": "Raw metrics retained; explicit per_code_character counterparts for count measures only. Ratios and sizes are not divided again. Paper's broad normalization wording is not silently applied to every field.",
                                "historical_cutoff": "Cutoff filters commit history only. HEAD source snapshot and current GitHub totals are not backdated.",
                                "metadata_time": "GitHub totals use their own fetched_at date; they are not backdated to commit cutoff."},
               "dependencies": {name: importlib.metadata.version(name) for name in ["numpy", "pandas", "scipy", "matplotlib", "lifelines"]},
               "code_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(__file__).parent.glob("*.py")}}
    if not args.no_plots:
        from .plots import render
        try:
            render(projects, reference, summary, output, threshold)
        except Exception as exc:
            failures.append({"stage": "figures", "error": type(exc).__name__ + ": " + str(exc)})
            print(traceback.format_exc(), file=sys.stderr)
    receipt.update(finished_at=datetime.now(timezone.utc).isoformat(), status="partial" if failures else "completed")
    dump(output / "run.json", receipt)
    print(json.dumps({"projects": len(projects), "analysis_status_counts": dict(status_counts), "output": str(output), "failures": failures}), flush=True)
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "render"])
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--exports", help="Export directory or directory containing project export directories")
    source.add_argument("--index", help="Final corpus-index.csv, including reused export paths")
    source.add_argument("--repository", "--repo", action="append", help="GitHub project URL or owner/name; clone, extract and analyze automatically; may repeat")
    parser.add_argument("--output", required=True)
    parser.add_argument("--projects", help="JSON/CSV list restricting projects and assigning groups")
    parser.add_argument("--labels", help="CSV/JSON group labels without restricting the export roster")
    parser.add_argument("--group", default="unlabeled", help="Group for direct --repository input; e.g. predicted_OSS4SG")
    parser.add_argument("--cutoff", help="Explicit UTC observation cutoff; default each export time")
    parser.add_argument("--collect", action="store_true", help="Use unchanged collector for missing projects before analysis")
    parser.add_argument("--scratch")
    parser.add_argument("--collector-python")
    parser.add_argument("--github-cache")
    parser.add_argument("--refresh-github", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--include-bots", action="store_true")
    parser.add_argument("--reference", help="Existing reference.json; reuse its frozen radar normalization")
    parser.add_argument("--join-threshold", type=float, default=0.182)
    parser.add_argument("--leave-threshold", type=float, default=0.164)
    parser.add_argument("--no-plots", action="store_true")
    args = parser.parse_args()
    if args.action == "render":
        output = Path(args.output).resolve()
        receipt = json.loads((output / "run.json").read_text())
        names = set(receipt["repositories"])
        projects = [json.loads(path.read_text()) for path in (output / "projects").glob("*/project.json")]
        projects = [p for p in projects if p["repository"] in names]
        from .plots import render
        reference = json.loads((output / "reference.json").read_text())
        render(projects, reference, json.loads((output / "group-summary.json").read_text()), output, reference["stability_thresholds"])
        dump(output / "render.json", {"rendered_at": datetime.now(timezone.utc).isoformat(), "projects": len(projects), "source": "Saved derived project/reference results only; no raw export reads"})
        return
    if not (args.exports or args.index or args.repository):
        parser.error("run requires --repository, --exports, or --index")
    if args.repository and (args.projects or args.labels):
        parser.error("For direct --repository input use --group; use --exports --projects for a cohort list")
    if args.collect and args.index:
        parser.error("--collect requires --exports, or use direct --repository input")
    if args.reference:
        ref = json.loads(Path(args.reference).read_text())
        thresholds = ref.get("stability_thresholds", {})
        args.join_threshold = thresholds.get("join", args.join_threshold)
        args.leave_threshold = thresholds.get("leave", args.leave_threshold)
    raise SystemExit(run(args))


if __name__ == "__main__":
    main()
