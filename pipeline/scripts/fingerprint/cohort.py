"""Project-level reference summaries, overlap, and survival comparisons."""
from collections import defaultdict
from itertools import combinations
import math
import statistics
import warnings
import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu, spearmanr
from .context import finite

RADAR = [("core_ratio", "Core contributor share", False),
         ("one_time_ratio", "Repeat contributor share", True),
         ("active_ratio_90d", "Recently active share", False),
         ("gini_coefficient", "Commit equality", True),
         ("bus_factor", "Bus factor", False)]


def overlap(projects):
    memberships = defaultdict(set)
    groups = {p["repository"]: p["group"] for p in projects}
    for project in projects:
        for identity in project["identity_counts"]:
            memberships[identity].add(project["repository"])
    results = {}
    for project in projects:
        repo, group = project["repository"], project["group"]
        identities = set(project["identity_counts"])
        within = sum(any(other != repo and groups[other] == group for other in memberships[i]) for i in identities)
        between = sum(any(groups[other] != group and groups[other] != "unlabeled" for other in memberships[i]) for i in identities)
        results[repo] = {"contributor_count": len(identities), "within_group_shared_contributors": within,
                         "cohort_projects": len(projects),
                         "between_group_shared_contributors": between,
                         "within_group_overlap_ratio": within / len(identities) if identities else None,
                         "between_group_overlap_ratio": between / len(identities) if identities else None,
                         "scope": "Only repositories supplied to this run; overlap depends on cohort coverage."}
    sensitivity = {}
    for threshold in (1, 5, 10):
        counts = defaultdict(lambda: defaultdict(int))
        for project in projects:
            for identity, count in project["identity_counts"].items():
                counts[identity][project["repository"]] += count
        group_rates = {}
        for group in sorted(set(groups.values())):
            eligible = [rs for rs in counts.values() if any(groups[r] == group and n >= threshold for r, n in rs.items())]
            multiple = sum(sum(groups[r] == group and n >= threshold for r, n in rs.items()) >= 2 for rs in eligible)
            group_rates[group] = {"contributors": len(eligible), "multiple_projects": multiple,
                                  "ratio": multiple / len(eligible) if eligible else None}
        sensitivity[str(threshold)] = group_rates
    return results, sensitivity


def summaries(projects):
    groups = defaultdict(list)
    for project in projects:
        groups[project["group"]].append(project)
    summary, flat = {}, []
    for group, rows in groups.items():
        summary[group] = {}
        keys = sorted({key for row in rows for key, v in row["metrics"].items()
                       if isinstance(v, (float, int)) and not isinstance(v, bool)})
        for key in keys:
            values = [row["metrics"].get(key) for row in rows]
            values = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)]
            if not values:
                continue
            q1, q3 = np.percentile(values, [25, 75])
            stats = {"n": len(values), "mean": statistics.mean(values), "median": statistics.median(values),
                     "q1": float(q1), "q3": float(q3), "min": min(values), "max": max(values)}
            summary[group][key] = stats
            flat.append({"group": group, "metric": key, **stats})
    tests = []
    for left, right in combinations(sorted(groups), 2):
        for key in sorted(set(summary[left]) & set(summary[right])):
            a = [r["metrics"][key] for r in groups[left] if finite(r["metrics"].get(key))]
            b = [r["metrics"][key] for r in groups[right] if finite(r["metrics"].get(key))]
            test = mannwhitneyu(a, b, alternative="two-sided")
            tests.append({"group_a": left, "group_b": right, "metric": key, "n_a": len(a), "n_b": len(b),
                          "u": float(test.statistic), "p": float(test.pvalue),
                          "cliffs_delta_a_minus_b": 2 * float(test.statistic) / (len(a) * len(b)) - 1})
    for test in tests:
        family_size = sum(t["group_a"] == test["group_a"] and t["group_b"] == test["group_b"] for t in tests)
        test["p_bonferroni"] = min(1, test["p"] * family_size)
    correlations = []
    all_keys = sorted({key for row in flat for key in [row["metric"]]})
    for a, b in combinations(all_keys, 2):
        pairs = [(p["metrics"].get(a), p["metrics"].get(b)) for p in projects]
        pairs = [(x, y) for x, y in pairs if finite(x) and finite(y)]
        if len(pairs) < 3 or len({v[0] for v in pairs}) < 2 or len({v[1] for v in pairs}) < 2:
            continue
        result = spearmanr(*zip(*pairs))
        correlations.append({"metric_a": a, "metric_b": b, "n": len(pairs),
                             "rho": float(result.statistic), "p": float(result.pvalue)})
    for row in correlations:
        row["p_bonferroni"] = min(1, row["p"] * len(correlations))
    return {"groups": summary, "rows": flat, "comparisons": tests, "spearman": correlations}


def build_reference(projects, summary):
    axes = []
    for key, label, invert in RADAR:
        vals = [p["metrics"].get(key) for p in projects]
        vals = [1 - v if invert else v for v in vals if finite(v)]
        low, high = np.percentile(vals, [5, 95]) if vals else (0, 1)
        axes.append({"metric": key, "label": label, "invert": invert, "low": float(low), "high": float(high)})
    return {"schema_version": 1, "normalization": "Common frozen pooled reference 5th/95th percentiles, clipped to 0–1; constant axes=0.5.",
            "axes": axes, "groups": summary["groups"],
            "repositories": [p["repository"] for p in projects],
            "stability_points": [{"repository": p["repository"], "group": p["group"],
                                  "stability": {k: p["stability"].get(k) for k in ["average_join_rate", "average_departure_rate"]}} for p in projects],
            "warning": "Reference describes the supplied cohort. A small convenience sample does not estimate the OSS4SG population."}


def normalize(metrics, reference):
    out = []
    for axis in reference["axes"]:
        v = metrics.get(axis["metric"])
        if v is None:
            out.append(None)
            continue
        v = 1 - v if axis["invert"] else v
        span = axis["high"] - axis["low"]
        out.append(min(1, max(0, (v - axis["low"]) / span)) if span else 0.5)
    return out


def km(records):
    from lifelines import KaplanMeierFitter
    rows = [r for r in records if r["eligible"]]
    if not rows:
        return {"status": "unavailable", "reason": "No eligible contributors after startup exclusion", "curve": []}
    fit = KaplanMeierFitter().fit([r["duration_days"] / 7 for r in rows], [r["event"] for r in rows])
    curve = [{"weeks": float(t), "not_yet_core_probability": float(v), "core_achievement_probability": 1 - float(v)}
             for t, v in fit.survival_function_.iloc[:, 0].items()]
    for point, (_, interval) in zip(curve, fit.confidence_interval_.iterrows()):
        point["core_achievement_lower_95"] = 1 - float(interval.iloc[1])
        point["core_achievement_upper_95"] = 1 - float(interval.iloc[0])
    median = float(fit.median_survival_time_)
    return {"status": "available", "eligible_contributors": len(rows), "events": sum(r["event"] for r in rows),
            "median_weeks": median if math.isfinite(median) else None, "curve": curve}


def survival_comparison(projects):
    from lifelines import CoxPHFitter
    from lifelines.statistics import logrank_test, proportional_hazard_test
    rows = []
    for p in projects:
        for r in p["community"]["survival_records"]:
            if r["eligible"] and p["group"] in ("OSS4SG", "conventional_OSS"):
                rows.append({"duration": max(1 / (7 * 86400), r["duration_days"] / 7), "event": int(r["event"]),
                             "oss4sg": int(p["group"] == "OSS4SG"), "commit_count": r["commit_count"]})
    df = pd.DataFrame(rows)
    if df.empty or df.oss4sg.nunique() < 2 or df.event.sum() < 2:
        return {"status": "unavailable", "reason": "Need both reference groups and at least two observed transitions"}
    a, b = df[df.oss4sg == 1], df[df.oss4sg == 0]
    logrank = logrank_test(a.duration, b.duration, a.event, b.event)
    result = {"eligible_contributors": len(df), "events": int(df.event.sum()), "logrank_p": float(logrank.p_value),
              "method": "Cox: OSS4SG group indicator + total individual commit count; unpenalized.",
              "limitations": "Observational contributor-level comparison; standard fit does not account for repository clustering."}
    try:
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            model = CoxPHFitter().fit(df, duration_col="duration", event_col="event", formula="oss4sg + commit_count")
            result["coefficients"] = model.summary.reset_index().to_dict(orient="records")
            try:
                ph = proportional_hazard_test(model, df, time_transform="rank")
                result["proportional_hazard_test"] = ph.summary.reset_index().to_dict(orient="records")
            except Exception as exc:
                result["diagnostic_error"] = type(exc).__name__ + ": " + str(exc)
            result["warnings"] = [str(w.message) for w in captured]
            result["status"] = "available_with_warnings" if captured or result.get("diagnostic_error") else "available"
    except Exception as exc:
        result.update(status="unavailable", reason=type(exc).__name__ + ": " + str(exc))
    return result
