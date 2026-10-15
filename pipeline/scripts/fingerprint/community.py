"""Local community and newcomer transition metrics from canonical commit exports."""
from __future__ import annotations
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable


def _parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("commit timestamp must be a non-empty ISO timestamp")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _week_start(value: datetime) -> datetime:
    day = value.astimezone(timezone.utc)
    return (day - timedelta(days=day.weekday(), hours=day.hour, minutes=day.minute,
                            seconds=day.second, microseconds=day.microsecond))


def _gini(counts: Iterable[int]) -> float:
    values = sorted(counts)
    n, total = len(values), sum(values)
    if n == 0 or total == 0:
        return 0.0
    return sum((2 * i - n - 1) * value for i, value in enumerate(values, 1)) / (n * total)


def _bus_factor(counts: Counter[str]) -> int:
    total = sum(counts.values())
    if total == 0:
        return 0
    accumulated = 0
    for rank, count in enumerate(sorted(counts.values(), reverse=True), 1):
        accumulated += count
        if accumulated >= total * 0.5:
            return rank
    return len(counts)


def _core(counts: Counter[str], fraction: float) -> set[str]:
    """Smallest descending-count set reaching fraction of cumulative commits."""
    if not counts:
        return set()
    target = sum(counts.values()) * fraction
    chosen: set[str] = set()
    accumulated = 0
    for identity, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        chosen.add(identity)
        accumulated += count
        if accumulated >= target:
            break
    return chosen


def analyze(commits: list[dict[str, Any]], cutoff: str, *, core_fraction: float = 0.8) -> dict[str, Any]:
    """Compute scalar community metrics, weekly transitions and survival records.

    Commits after the UTC cutoff are ignored. Core membership is recomputed from
    cumulative counts at each calendar week. The input schema is the canonical
    repository_collection export schema.
    """
    if not 0 < core_fraction <= 1:
        raise ValueError("core_fraction must be in (0, 1]")
    cutoff_dt = _parse_timestamp(cutoff)
    valid = []
    for row in commits:
        ts = _parse_timestamp(row.get("timestamp"))
        identity = str(row.get("identity") or "").strip()
        if identity and ts <= cutoff_dt:
            valid.append((ts, identity))
    valid.sort(key=lambda item: (item[0], item[1]))

    counts: Counter[str] = Counter()
    first_seen: dict[str, datetime] = {}
    last_seen: dict[str, datetime] = {}
    by_week: dict[datetime, Counter[str]] = defaultdict(Counter)
    for ts, identity in valid:
        counts[identity] += 1
        first_seen.setdefault(identity, ts)
        last_seen[identity] = ts
        by_week[_week_start(ts)][identity] += 1

    total, contributor_count = len(valid), len(counts)
    final_core = _core(counts, core_fraction)
    active_count = sum(last_seen[i] > cutoff_dt - timedelta(days=90) for i in counts)
    one_time = sum(n == 1 for n in counts.values())
    metrics: dict[str, Any] = {
        "commit_count": total,
        "contributor_count": contributor_count,
        "core_contributor_count": len(final_core),
        "core_ratio": len(final_core) / contributor_count if contributor_count else 0.0,
        "core_commit_fraction": sum(counts[i] for i in final_core) / total if total else 0.0,
        "one_time_contributor_count": one_time,
        "one_time_ratio": one_time / contributor_count if contributor_count else 0.0,
        "gini_coefficient": _gini(counts.values()),
        "bus_factor": _bus_factor(counts),
        "active_contributor_count_90d": active_count,
        "active_ratio_90d": active_count / contributor_count if contributor_count else 0.0,
    }

    weekly = []
    first_week = min(by_week) if by_week else None
    cumulative: Counter[str] = Counter()
    ever_core: set[str] = set()
    startup_ever_core: set[str] = set()
    startup_end = first_week + timedelta(weeks=12) if first_week else None
    if first_week is not None:
        week = first_week
        cutoff_week = _week_start(cutoff_dt)
        project_week = 1
        while week <= cutoff_week:
            prior_contributors = len(cumulative)
            cumulative.update(by_week.get(week, Counter()))
            current_core = _core(cumulative, core_fraction)
            newly_core = current_core - ever_core
            ever_core.update(newly_core)
            if week < startup_end:
                startup_ever_core.update(newly_core)
            eligible = sorted(i for i in newly_core if week >= startup_end)
            week_end = min(week + timedelta(days=7), cutoff_dt)
            eligible_week = project_week >= 13 and prior_contributors > 0
            weekly.append({
                "week_start": _iso(week),
                "project_week": project_week,
                "eligible_week": eligible_week,
                "cumulative_commit_count": sum(cumulative.values()),
                "cumulative_contributor_count": len(cumulative),
                "core_contributor_count": len(current_core),
                "new_core_contributor_count": len(eligible),
                "prior_week_contributor_count": prior_contributors,
                "transition_rate": len(eligible) / prior_contributors if prior_contributors else 0.0,
                "new_core_identities": eligible,
                "week_end": _iso(week_end),
            })
            week += timedelta(weeks=1)
            project_week += 1

    # Preserve the actual weekly assessment time instead of assigning the
    # week-start date, which can precede a contributor's first commit.
    first_core_event: dict[str, datetime] = {}
    for row in weekly:
        for identity in row["new_core_identities"]:
            first = first_seen[identity]
            event_time = _parse_timestamp(row["week_end"])
            first_core_event[identity] = max(first, event_time)

    records = []
    for identity in sorted(counts):
        first, last = first_seen[identity], last_seen[identity]
        already_core = identity in startup_ever_core
        event_time = first_core_event.get(identity)
        event = event_time is not None
        end = event_time if event else cutoff_dt
        records.append({
            "identity": identity,
            "first_seen": _iso(first),
            "last_seen": _iso(last),
            "event_time": _iso(event_time) if event_time is not None else None,
            "duration_days": max(0.0, (end - first).total_seconds() / 86400.0),
            "event": event,
            "eligible": not already_core,
            "baseline_core": already_core,
            "commit_count": counts[identity],
        })

    return {
        "metrics": metrics,
        "weekly_transitions": weekly,
        "survival_records": records,
        "cutoff": _iso(cutoff_dt),
        "core_fraction": core_fraction,
        "startup_exclusion_weeks": 12,
    }


def source_notes() -> dict[str, Any]:
    """Original source references and explicit method differences."""
    root = "/Volumes/T7/Newcomers OSS Vs. OSS4SG FSE 2026/"
    return {
        "core_metrics": {
            "source": root + "RQ1_transition_rates_and_speeds/step3_per_project_metrics/calculate_project_metrics.py",
            "functions": ["calculate_gini", "calculate_bus_factor", "identify_core_contributors", "calculate_project_metrics"],
            "deviations": ["Equal-count ties use stable lexical identity ordering; source sorts by author_name.", "Active window is measured against supplied cutoff rather than project latest commit.", "Bus factor is the actual minimum count reaching 50%; source calculate_bus_factor uses (cumulative <= 50%) + 1, which overcounts when a prefix lands exactly at 50%."],
        },
        "weekly_transitions_and_survival": {
            "source": root + "RQ1_transition_rates_and_speeds/step6_contributor_transitions/contributor_transitions_analysis_v2.py",
            "functions": ["classify_contributor", "process_contributor_project"],
            "survival_source": root + "RQ1_transition_rates_and_speeds/step8_survival_analysis/scripts/1_prepare_survival_data.py",
            "deviations": ["Uses fixed 12-week project startup exclusion; source v2 excludes week-zero core and contributors who joined by week 8 and became core within 4 weeks.", "Survival records use calendar-day durations and retain baseline-core rows with eligible=false; source consumes precomputed time_to_event_weeks and became_core."],
        },
        "monthly_transition_context": {
            "source": root + "RQ1_transition_rates_and_speeds/step4_newcomer_transition_rates/corrected_transition_analysis.py",
            "function": "calculate_monthly_transitions",
            "deviations": ["Source computes monthly core-set changes divided by previous core count; this implementation emits weekly first-entry transitions divided by prior-week contributor population as specified.", "The weekly series includes zero-event weeks through cutoff and marks project weeks 13 onward with a positive denominator as eligible_week; downstream means should average eligible_week rows."],
        },
    }
