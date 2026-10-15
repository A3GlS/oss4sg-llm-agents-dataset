"""Frozen reference comparisons and explicitly relative project maturity."""
from collections import defaultdict
import math
import statistics
import numpy as np
from .data import timestamp


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def enrich(project):
    """Additional measures derived from the same input, before reference fitting."""
    m, s = project["metrics"], project["stability"]
    first, last = s.get("first_commit"), s.get("last_commit")
    m["project_age_days"] = (timestamp(project["cutoff"]) - timestamp(first)).total_seconds() / 86400 if first else None
    m["observed_active_span_days"] = (timestamp(last) - timestamp(first)).total_seconds() / 86400 if first and last else None
    m["days_since_last_commit"] = (timestamp(project["cutoff"]) - timestamp(last)).total_seconds() / 86400 if last else None
    annual = s.get("annual_activity", {})
    m["weekend_commit_share"] = sum(r["weekend_commit_count"] for r in annual.values()) / m["commit_count"] if m["commit_count"] else None
    for category, row in annual.items():
        m[category + "_weekend_commit_share"] = row["weekend_commit_share"]
    for stage in s.get("lifecycle", []):
        m[stage["stage"] + "_retention_ratio"] = stage.get("average_retention_ratio")


def extend_reference(reference, projects):
    """Save small derived aggregates/points; never contributor identities."""
    from .cohort import km
    reference["schema_version"] = 2
    reference["members"] = [{"repository": p["repository"], "group": p["group"], "metrics": p["metrics"],
                             "cutoff": p.get("cutoff"), "snapshot_commit": p.get("snapshot_commit"),
                             "lifecycle": p["stability"].get("lifecycle", [])} for p in projects]
    groups = defaultdict(list)
    for p in projects:
        groups[p["group"]].append(p)
    reference["maturity"] = {}
    reference["survival_curves"] = {}
    reference["annual_activity"] = {}
    for group, rows in groups.items():
        ages = [p["metrics"].get("project_age_days") for p in rows]
        ages = [v for v in ages if finite(v)]
        if ages:
            q1, q3 = np.percentile(ages, [25, 75])
            reference["maturity"][group] = {"n": len(ages), "early_max_days": float(q1), "late_min_days": float(q3)}
        reference["survival_curves"][group] = km([r for p in rows for r in p["community"]["survival_records"]])
        reference["annual_activity"][group] = {}
        for category in ("core", "casual"):
            counts = [p["stability"].get("annual_activity", {}).get(category) for p in rows]
            counts = [r for r in counts if r]
            reference["annual_activity"][group][category] = {
                "day_of_year_commit_counts": [sum(r["day_of_year_commit_counts"][i] for r in counts) for i in range(366)],
                "commit_count": sum(r["commit_count"] for r in counts),
                "weekend_commit_count": sum(r["weekend_commit_count"] for r in counts)}
    reference["maturity_method"] = "Reference-relative age band: age since first observed commit at cutoff; early < reference Q1, late > Q3, middle otherwise. Requires at least two reference ages; frozen per-group thresholds. Descriptive maturity, not a forecast of project lifetime."
    return reference


def compare(project, reference):
    members = [r for r in reference.get("members", []) if r["repository"] != project["repository"]]
    groups = sorted({r["group"] for r in members})
    results = {}
    for key, value in project["metrics"].items():
        if not finite(value):
            continue
        comparison = {}
        for group in groups:
            vals = [r["metrics"].get(key) for r in members if r["group"] == group]
            vals = [v for v in vals if finite(v)]
            if not vals:
                continue
            q1, q3 = np.percentile(vals, [25, 75])
            percentile = 100 * (sum(v < value for v in vals) + .5 * sum(v == value for v in vals)) / len(vals)
            comparison[group] = {"n": len(vals), "mean": statistics.mean(vals), "median": statistics.median(vals),
                                 "q1": float(q1), "q3": float(q3), "percentile": percentile,
                                 "position": "below_middle_half" if value < q1 else "above_middle_half" if value > q3 else "within_middle_half"}
        results[key] = {"value": value, "groups": comparison}
    preferred = "OSS4SG" if "OSS4SG" in reference.get("maturity", {}) else next(iter(reference.get("maturity", {})), None)
    bounds = reference.get("maturity", {}).get(preferred, {})
    age = project["metrics"].get("project_age_days")
    phase = None
    if finite(age) and bounds.get("n", 0) >= 2:
        phase = "early" if age < bounds["early_max_days"] else "late" if age > bounds["late_min_days"] else "middle"
    maturity = {"status": "available" if phase else "unavailable", "phase": phase,
                "label": "Reference-relative maturity", "age_days": age, "reference_group": preferred,
                "thresholds": bounds, "exploratory_small_reference": bounds.get("n", 0) < 10,
                "method": reference.get("maturity_method"),
                "limitation": "Retrospective lifecycle quartiles end at the last observed commit; they cannot infer where a living project is in its unknown total lifetime. This separate age band compares current observed age to a frozen reference cohort."}
    return {"metric_comparisons": results, "maturity": maturity,
            "reference_repositories": reference["repositories"], "excluded_self": project["repository"] in reference["repositories"],
            "method": "Empirical midrank percentiles and reference middle-half (Q1–Q3) intervals; same repository omitted from peer comparisons. Percentiles are descriptive, not classification probabilities."}
