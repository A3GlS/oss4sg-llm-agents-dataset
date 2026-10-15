"""Lifecycle-stage group rankings using the original local ANOVA splitter.

This ports the project's custom recursive one-way-ANOVA routine. It is not the
canonical Scott-Knott ESD procedure and does not claim to be Scott-Knott ESD.
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from typing import Iterable

ALPHA = 0.05
STAGES = ("early", "middle", "late")


def _percentile(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percent / 100
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _beta_continued_fraction(a: float, b: float, x: float) -> float:
    """Numerical Recipes continued fraction for the regularized beta function."""
    max_iterations, epsilon, tiny = 200, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    result = d
    for iteration in range(1, max_iterations + 1):
        m2 = 2 * iteration
        aa = iteration * (b - iteration) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        result *= d * c
        aa = -(a + iteration) * (qab + iteration) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        result *= delta
        if abs(delta - 1.0) < epsilon:
            break
    return result


def _regularized_beta(x: float, a: float, b: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1) / (a + b + 2):
        return front * _beta_continued_fraction(a, b, x) / a
    return 1 - front * _beta_continued_fraction(b, a, 1 - x) / b


def _one_way_f(left: list[float], right: list[float]) -> tuple[float, float]:
    """Two-group one-way ANOVA F and p-value, matching scipy.stats.f_oneway."""
    n_left, n_right = len(left), len(right)
    total_n = n_left + n_right
    if n_left == 0 or n_right == 0 or total_n <= 2:
        return math.nan, math.nan
    mean_left, mean_right = statistics.mean(left), statistics.mean(right)
    grand_mean = (sum(left) + sum(right)) / total_n
    between = n_left * (mean_left - grand_mean) ** 2 + n_right * (mean_right - grand_mean) ** 2
    within = sum((value - mean_left) ** 2 for value in left)
    within += sum((value - mean_right) ** 2 for value in right)
    if within == 0:
        return (math.nan, math.nan) if between == 0 else (math.inf, 0.0)
    f_value = between / (within / (total_n - 2))
    x = (total_n - 2) / (total_n - 2 + f_value)
    p_value = _regularized_beta(x, (total_n - 2) / 2, 0.5)
    return f_value, p_value


def _split_groups(group_values: dict[str, list[float]], alpha: float) -> list[list[str]]:
    """Exact split-and-recurse logic from recreate_scott_knott.py::scott_knott."""
    # The original pandas groupby starts with alphabetically sorted names;
    # preserve that order for equal means, then rank by ascending mean.
    ordered = sorted(sorted(group_values), key=lambda name: statistics.mean(group_values[name]))

    def split(cluster: list[str]) -> list[list[str]]:
        if len(cluster) <= 1:
            return [cluster]
        best_split = None
        max_f = -math.inf
        for index in range(1, len(cluster)):
            left = [value for name in cluster[:index] for value in group_values[name]]
            right = [value for name in cluster[index:] for value in group_values[name]]
            stat, _ = _one_way_f(left, right)
            if float(stat) > max_f:
                max_f = float(stat)
                best_split = index
        if best_split is None:
            return [cluster]
        left = [value for name in cluster[:best_split] for value in group_values[name]]
        right = [value for name in cluster[best_split:] for value in group_values[name]]
        _, p_value = _one_way_f(left, right)
        if math.isfinite(float(p_value)) and float(p_value) < alpha:
            return split(cluster[:best_split]) + split(cluster[best_split:])
        return [cluster]

    return split(ordered) if ordered else []


def compare(projects: Iterable[dict], *, alpha: float = ALPHA) -> dict:
    """Rank ecosystem-by-stage groups jointly, as both original callers do.

    Each project is expected to contain ``group`` and ``stability.lifecycle``;
    lifecycle rows use ``stage``, ``eligible``, and ``average_retention_ratio``.
    All stage/group combinations are ranked from lower to higher mean; a shared
    cluster receives a shared rank. Only eligible, finite project-stage values
    are analyzed.
    """
    if not 0 < alpha < 1:
        raise ValueError("alpha must be between 0 and 1")
    values: dict[str, dict[str, list[float]]] = {
        stage: defaultdict(list) for stage in STAGES
    }
    for project in projects:
        group = str(project.get("group") or "unlabeled")
        stability = project.get("stability") or {}
        for row in stability.get("lifecycle", []) or []:
            stage = row.get("stage")
            value = row.get("average_retention_ratio")
            if stage not in values or not row.get("eligible", True):
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                values[stage][group].append(float(value))

    pooled = {stage + "::" + name: vals for stage, groups in values.items() for name, vals in groups.items()}
    joint_clusters = _split_groups(pooled, alpha)
    joint_ranks = {name: rank for rank, cluster in enumerate(joint_clusters, 1) for name in cluster}
    result = {}
    for stage in STAGES:
        group_values = dict(values[stage])
        clusters = [[name.split("::", 1)[1] for name in cluster if name.startswith(stage + "::")]
                    for cluster in joint_clusters]
        clusters = [cluster for cluster in clusters if cluster]
        summaries = {}
        for name in sorted(group_values, key=lambda item: (statistics.mean(group_values[item]), item)):
            group = group_values[name]
            q1, q3 = _percentile(group, 25), _percentile(group, 75)
            summaries[name] = {
                "n": len(group), "mean": statistics.mean(group),
                "median": statistics.median(group), "q1": q1, "q3": q3,
                "iqr": q3 - q1, "rank": joint_ranks[stage + "::" + name],
            }
        result[stage] = {
            "status": "available" if summaries else "unavailable",
            "reason": None if summaries else "no_eligible_project_stage_values",
            "groups": summaries,
            "clusters": clusters,
        }
    return {
        "method": "recursive one-way ANOVA split from the local recreation script; not canonical Scott-Knott ESD",
        "alpha": alpha,
        "rank_direction": "1 is the lowest mean retention ratio; larger rank means a higher mean",
        "ranking_scope": "All supplied ecosystem-by-stage groups ranked jointly, not a separate test per stage",
        "joint_ranking": {"clusters": joint_clusters, "ranks": joint_ranks},
        "stages": result,
        "source_notes": {
            "source_code_parity": "Ports /Volumes/T7/OSS4SG ICSE New Experements/recreate_scott_knott.py::scott_knott: sort groups by mean; test every contiguous split using one-way ANOVA; choose maximum F; recurse only when its p-value is below alpha. /Volumes/T7/OSS4SG ICSE New Experements/scott_knott.py::scott_knott uses the same simplified recursive ANOVA approach.",
            "method_limitations": "Despite the function name and figure labels, the local routine is not Scott-Knott ESD: it has no effect-size-difference test and no Scott-Knott ranking correction. The separate RQ3 replication script includes an optional R ScottKnottESD path for quality metrics, but using it would change the lifecycle paper method. This function reports the local routine faithfully and labels it accurately.",
            "input_scope": "Uses one eligible average_retention_ratio per project and lifecycle stage. Both original callers pool all six ecosystem-by-stage groups and rank jointly. Ineligible stages and missing/nonfinite values are excluded; no R implementation or external data is invoked.",
            "formula_variants": "scott_knott.py uses (join-leave)/(join+leave), the retained paper-retention variant. recreate_scott_knott.py instead uses join/(join+leave). Their recursive ranking algorithm agrees, but their ratio definitions do not.",
        },
    }
