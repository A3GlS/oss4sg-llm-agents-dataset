"""Stability, retention, and annual activity metrics for commit exports.

Input is one canonical commit record per row with repository, identity, and an
ISO-8601 timestamp. No external dependencies or project-data access is needed.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, Optional

# The plot script `Experiment 8/scripts/plot_kde_quadrants_from_our_rates.py`
# uses these fixed reference medians for its shaded quadrants.
SOURCE_REFERENCE_THRESHOLDS = {"join": 0.182, "leave": 0.164}


def _datetime(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        # Canonical input is UTC; naive ISO values are interpreted as UTC.
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _month_start(dt: datetime) -> datetime:
    return datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)


def _add_months(dt: datetime, months: int) -> datetime:
    ordinal = dt.year * 12 + (dt.month - 1) + months
    year, month0 = divmod(ordinal, 12)
    return datetime(year, month0 + 1, 1, tzinfo=timezone.utc)


def _quarter_start(dt: datetime) -> datetime:
    month = ((dt.month - 1) // 3) * 3 + 1
    return datetime(dt.year, month, 1, tzinfo=timezone.utc)


def _quarter_end(start: datetime) -> datetime:
    return _add_months(start, 3)


def _identity_sets(records: list[dict], cutoff: datetime) -> tuple[dict[str, datetime], dict[str, datetime]]:
    first: dict[str, datetime] = {}
    last: dict[str, datetime] = {}
    for row in records:
        identity = str(row.get("identity") or "").strip()
        if not identity:
            continue
        stamp = _datetime(row["timestamp"])
        if stamp > cutoff:
            continue
        first[identity] = min(first.get(identity, stamp), stamp)
        last[identity] = max(last.get(identity, stamp), stamp)
    return first, last


def _core_id_set(core_identities, repository: str, identities: set[str]) -> Optional[set[str]]:
    if core_identities is None:
        return None
    if isinstance(core_identities, Mapping):
        selected = core_identities.get(repository, ())
    else:
        selected = core_identities
    return set(selected) & identities


def _derived_core(records: list[dict], identities: set[str]) -> set[str]:
    """Select identities reaching 80% cumulative commit volume, largest first."""
    counts = Counter(str(row.get("identity") or "").strip() for row in records
                     if str(row.get("identity") or "").strip())
    total = sum(counts.values())
    if not total:
        return set()
    core: set[str] = set()
    cumulative = 0
    for identity, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        core.add(identity)
        cumulative += count
        if cumulative >= 0.8 * total:
            break
    return core & identities


def _rates_for_window(first: dict[str, datetime], last: dict[str, datetime],
                      start: datetime, end: datetime, cutoff: datetime,
                      departure_days: int) -> dict:
    # Match Experiment 8: active identities intersect the three-month window;
    # joins occur in [start,end), and recent last activity is treated as active.
    buffer_cut = cutoff - timedelta(days=departure_days)
    active = {identity for identity, joined in first.items()
              if joined < end and (last[identity] >= start or last[identity] > buffer_cut)}
    joins = sum(start <= joined < end for joined in first.values())
    departures = sum(start <= departed < end and departed <= buffer_cut
                     for departed in last.values())
    denominator = len(active)
    mature = end + timedelta(days=departure_days) <= cutoff
    return {
        "start": start.date().isoformat(), "end_exclusive": end.date().isoformat(),
        "active_identities": denominator, "joins": joins, "departures": departures,
        "join_rate": joins / denominator if denominator else None,
        "departure_rate": departures / denominator if denominator and mature else None,
        "retention_ratio": ((joins - departures) / (joins + departures)
                             if mature and joins + departures else None),
        "departure_followup_complete": mature,
        "unavailable_reason": ("zero_active_denominator" if not denominator else
                               "insufficient_departure_followup" if not mature else
                               "zero_join_and_departure_count" if joins + departures == 0 else None),
    }


def _quadrant(join: Optional[float], leave: Optional[float], thresholds: dict) -> Optional[str]:
    if join is None or leave is None:
        return None
    high_join = join >= thresholds["join"]
    low_leave = leave < thresholds["leave"]
    if high_join and low_leave:
        return "attractive"
    if high_join:
        return "unstable"
    if low_leave:
        return "stable"
    return "unattractive"


def _analyze_repository(records: list[dict], cutoff: datetime, window_months: int,
                         departure_months: int, thresholds: dict,
                         core_identities) -> dict:
    first, last = _identity_sets(records, cutoff)
    identities = set(first)
    observed = [row for row in records
                if str(row.get("identity") or "").strip()
                and _datetime(row["timestamp"]) <= cutoff]
    if not first:
        return {
            "status": "unavailable", "unavailable_reason": "no_valid_identity_timestamps",
            "identity_count": 0, "first_commit": None, "last_commit": None,
            "average_join_rate": None, "average_departure_rate": None,
            "average_retention_ratio": None, "retention_overlap": None,
            "retention_ratio_unavailable_reason": "no_valid_identity_timestamps",
            "join_rate_window_count": 0, "departure_rate_window_count": 0,
            "quadrant": None, "sticky": None, "magnetic": None,
            "quarterly": [], "lifecycle": [], "annual_activity": {},
        }

    project_start = min(first.values())
    project_end = min(max(last.values()), cutoff)
    departure_days = departure_months * 30
    window_rows = []
    month = _month_start(project_start)
    # The exclusive window end itself must be at or before the cutoff; a partial
    # current month is not treated as a complete observation window.
    while _add_months(month, window_months) <= cutoff:
        window_rows.append(_rates_for_window(
            first, last, month, _add_months(month, window_months), cutoff, departure_days))
        month = _add_months(month, 1)

    available_windows = [row for row in window_rows if row["active_identities"] > 0]
    mature_windows = [row for row in available_windows if row["departure_followup_complete"]]
    history_insufficient = _add_months(_month_start(project_start), window_months) > cutoff
    if history_insufficient:
        # Do not report a seemingly precise rate from a shorter-than-window history.
        available_windows = []
        mature_windows = []
    average_join = (sum(row["join_rate"] for row in mature_windows) / len(mature_windows)
                    if mature_windows else None)
    average_departure = (sum(row["departure_rate"] for row in mature_windows) / len(mature_windows)
                         if mature_windows else None)
    average_retention_ratio = (
        (average_join - average_departure) / (average_join + average_departure)
        if average_join is not None and average_departure is not None
        and average_join + average_departure > 0 else None)
    if average_retention_ratio is not None:
        retention_reason = None
    elif not mature_windows:
        retention_reason = "insufficient_departure_followup"
    elif average_join is None or average_departure is None:
        retention_reason = "no_comparable_join_and_departure_rates"
    else:
        retention_reason = "zero_join_and_departure_rates"

    # Calendar-quarter active sets and retention (overlap with prior quarter).
    quarter_rows = []
    qstart = _quarter_start(project_start)
    previous_active: Optional[set[str]] = None
    while _quarter_end(qstart) <= cutoff:
        qend = _quarter_end(qstart)
        buffer_cut = cutoff - timedelta(days=departure_days)
        active = {identity for identity, joined in first.items()
                  if joined < qend and (last[identity] >= qstart or last[identity] > buffer_cut)}
        joins = sum(qstart <= joined < qend for joined in first.values())
        departures = sum(qstart <= departed < qend and departed <= cutoff - timedelta(days=departure_days)
                         for departed in last.values())
        denom = len(active)
        retention = (len(active & previous_active) / len(previous_active)
                     if previous_active else None)
        quarter_rows.append({
            "start": qstart.date().isoformat(), "end_exclusive": qend.date().isoformat(),
            "active_identities": denom, "joins": joins, "departures": departures,
            "join_rate": joins / denom if denom else None,
            "departure_rate": departures / denom if denom else None,
            "retention_overlap": retention,
            "activity_basis": "first_to_last_contribution_span_with_recent_right_censoring",
            "unavailable_reason": "zero_active_denominator" if not denom else None,
        })
        previous_active = active
        qstart = qend
    retention_values = [row["retention_overlap"] for row in quarter_rows if row["retention_overlap"] is not None]
    retention_overlap = sum(retention_values) / len(retention_values) if retention_values else None

    # Paper lifecycle stages use age quartiles: early 0-25%, middle 25-75%,
    # and late 75-100%. Keep this distinct from Experiment 20's fixed 7/3/3 years.
    lifecycle = []
    span_seconds = max((project_end - project_start).total_seconds(), 0.0)
    lifecycle_eligible = span_seconds >= 7 * 365 * 24 * 60 * 60
    stage_bounds = (("early", 0.0, 0.25), ("middle", 0.25, 0.75), ("late", 0.75, 1.0))
    for label, lower, upper in stage_bounds:
        start = project_start + timedelta(seconds=span_seconds * lower)
        end = project_start + timedelta(seconds=span_seconds * upper)
        stage_windows = []
        for row in window_rows:
            window_start = datetime.fromisoformat(row["start"]).replace(tzinfo=timezone.utc)
            window_end = datetime.fromisoformat(row["end_exclusive"]).replace(tzinfo=timezone.utc)
            midpoint = window_start + (window_end - window_start) / 2
            if start <= midpoint < end:
                stage_windows.append(row)
        active_stage_windows = [row for row in stage_windows if row["active_identities"] > 0]
        mature_stage_windows = [row for row in active_stage_windows
                                if row["departure_followup_complete"]]
        join_values = [row["join_rate"] for row in mature_stage_windows if row["join_rate"] is not None]
        departure_values = [row["departure_rate"] for row in mature_stage_windows
                            if row["departure_rate"] is not None]
        retention_join = sum(join_values) / len(join_values) if join_values else None
        retention_leave = sum(departure_values) / len(departure_values) if departure_values else None
        retention_ratio = ((retention_join - retention_leave) / (retention_join + retention_leave)
                           if retention_join is not None and retention_leave is not None
                           and retention_join + retention_leave > 0 else None)
        lifecycle.append({
            "stage": label, "start": start.date().isoformat(), "end_exclusive": end.date().isoformat(),
            "eligible": lifecycle_eligible, "window_count": len(stage_windows),
            "active_window_count": len(active_stage_windows),
            "mature_window_count": len(mature_stage_windows),
            "average_join_rate": (sum(join_values) / len(join_values)
                                  if lifecycle_eligible and join_values else None),
            "average_departure_rate": (sum(departure_values) / len(departure_values)
                                       if lifecycle_eligible and departure_values else None),
            "average_retention_ratio": retention_ratio if lifecycle_eligible else None,
            "unavailable_reason": (
                "lifecycle_under_7_years" if not lifecycle_eligible else
                "no_complete_rolling_windows" if not stage_windows else
                "zero_active_denominator" if not active_stage_windows else
                "insufficient_departure_followup" if not mature_stage_windows else
                "zero_join_and_departure_rates" if retention_ratio is None else None),
        })

    selected_core = _core_id_set(core_identities, str(records[0].get("repository", "")), identities)
    if selected_core is None:
        selected_core = _derived_core(observed, identities)
        core_source = "80_percent_cumulative_commit_volume"
    else:
        core_source = "provided_core_identities"
    daily = {"core": [0] * 366, "casual": [0] * 366}
    weekend = {"core": 0, "casual": 0}
    counts = Counter()
    for row in observed:
        identity = str(row.get("identity") or "").strip()
        dt = _datetime(row["timestamp"])
        group = "core" if identity in selected_core else "casual"
        # Project every year onto leap year 2000 so March 1 and later align
        # between leap and non-leap years; February 29 keeps its own bin.
        doy = datetime(2000, dt.month, dt.day).timetuple().tm_yday
        daily[group][doy - 1] += 1
        counts[group] += 1
        if dt.weekday() >= 5:
            weekend[group] += 1
    annual_activity = {
        group: {
            "commit_count": counts[group], "weekend_commit_count": weekend[group],
            "weekend_commit_share": weekend[group] / counts[group] if counts[group] else None,
            "day_of_year_commit_counts": daily[group],
            "day_of_year_index_reference_year": 2000,
            "day_of_year_bin_count": 366,
        } for group in ("core", "casual")
    }
    quadrant = _quadrant(average_join, average_departure, thresholds)
    if history_insufficient:
        reason = "history_insufficient_for_window"
    elif not available_windows:
        reason = "zero_active_denominator"
    elif not mature_windows:
        reason = "insufficient_departure_followup"
    else:
        reason = None
    return {
        "status": "available" if reason is None else "partially_available",
        "unavailable_reason": reason,
        "identity_count": len(identities),
        "first_commit": project_start.isoformat().replace("+00:00", "Z"),
        "last_commit": project_end.isoformat().replace("+00:00", "Z"),
        "average_join_rate": average_join,
        "average_departure_rate": average_departure,
        "average_retention_ratio": average_retention_ratio,
        "retention_ratio_unavailable_reason": retention_reason,
        "join_rate_window_count": len(mature_windows),
        "departure_rate_window_count": len(mature_windows),
        "retention_overlap": retention_overlap,
        "quadrant": quadrant,
        "sticky": (quadrant in {"stable", "attractive"}) if quadrant else None,
        "magnetic": (quadrant in {"attractive", "unstable"}) if quadrant else None,
        "thresholds": dict(thresholds),
        "rolling_windows": window_rows,
        "quarterly": quarter_rows,
        "lifecycle": lifecycle,
        "core_identity_count": len(selected_core),
        "core_identity_source": core_source,
        "annual_activity": annual_activity,
    }


def analyze(commits: Iterable[dict], cutoff: str | datetime, *, window_months: int = 3,
            departure_months: int = 5, thresholds: Optional[Mapping[str, float]] = None,
            core_identities=None) -> dict:
    """Analyze stability and activity, grouped by repository.

    `thresholds` is an optional mapping with numeric `join` and `leave` values.
    Defaults to the fixed reference medians from the Experiment 8 quadrant plot.
    `core_identities` may be a set/list for a single repository or a mapping
    from repository name to identity sets. The default core set is the smallest
    highest-volume identity set reaching 80% of that repository's commits.
    """
    if window_months < 1 or departure_months < 0:
        raise ValueError("window_months must be positive and departure_months nonnegative")
    cutoff_dt = _datetime(cutoff)
    reference = dict(SOURCE_REFERENCE_THRESHOLDS)
    if thresholds is not None:
        reference.update({key: float(value) for key, value in thresholds.items()})
    if not 0 <= reference["join"] <= 1 or not 0 <= reference["leave"] <= 1:
        raise ValueError("join and leave thresholds must be between 0 and 1")

    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in commits:
        repository = str(row.get("repository") or "").strip()
        if repository:
            grouped[repository].append(row)
    return {
        "cutoff": cutoff_dt.isoformat().replace("+00:00", "Z"),
        "window_months": window_months,
        "departure_months": departure_months,
        "threshold_source": ("experiment8_fixed_reference_medians" if thresholds is None else "provided"),
        "repositories": {
            name: _analyze_repository(rows, cutoff_dt, window_months, departure_months,
                                      reference, core_identities)
            for name, rows in sorted(grouped.items())
        },
        "source_notes": {
            "source_parity": "Exact source-code parity is retained where its definition is clear: rolling join/departure counts and fixed reference quadrant medians. The per-window retention equation follows scott_knott.py's exact JoinRatio equation despite its retention-axis label; quarter-overlap retention remains supplemental.",
            "paper_consistent_corrections": "Paper-consistent corrections address right-censoring and stage interpretation: incomplete current windows are omitted, departure-based metrics require full follow-up, and lifecycle uses early/middle/late age quartiles with seven-year eligibility. Each correction is separately described below.",
            "join_leave": "Source: /Volumes/T7/OSS4SG ICSE New Experements/Experiment 8/scripts/join_leave_from_contributors.py, especially compute_rates_for_repo(). Denominator follows its first/last contribution span rule: first <= window end and effective last >= window start, with recent last dates censored to cutoff. This implementation uses a consistent half-open interval (first < exclusive end) to prevent a boundary join being counted active in the preceding window; joins are in [start,end), and departures require last in [start,end) plus the configured inactivity buffer. Original code uses three-month windows, 150 days, and fixed cutoff 2024-10-31.",
            "thresholds": "Source: /Volumes/T7/OSS4SG ICSE New Experements/Experiment 8/scripts/plot_kde_quadrants_from_our_rates.py, join_rate_median/leave_rate_median constants. Fixed reference medians join=0.182 and leave=0.164; caller may supply frozen common thresholds. The existing quadrants_summary.md reports different global medians (0.188, 0.198), so results depend on which published reference is selected.",
            "retention": "Paper-source parity: /Volumes/T7/OSS4SG ICSE New Experements/scott_knott.py computes JoinRatio=(Average Join Rate-Average Leave Rate)/(Average Join Rate+Average Leave Rate) from one project-stage row of average rates; the plot labels it Retention Ratio. Implemented per mature rolling window and lifecycle stage using the same formula; lifecycle rows aggregate project rolling-window rates within stage. Non-mature windows are excluded from both join and departure rate averages used by the ratio. Adjacent calendar-quarter active-set overlap remains separately named retention_overlap.",
            "lifecycle": "Paper age stages implemented as early=0-25%, middle=25-75%, late=75-100% of observed first-to-last commit span, eligible at >=7 years. Windows are assigned by midpoint. This resolves the mismatch with /Volumes/T7/OSS4SG ICSE New Experements/Experiment 20 - Recreating the Core Contributor/recreate_experiment.py filter_and_label_stages(), which uses fixed 7/3/3-year periods, and Experiment 8 contributorScraping.py getQuartiles(), which defines quartiles across repositories rather than within a repository lifecycle.",
            "core": "Use supplied core_identities when available; otherwise select identities reaching 80% cumulative repository commit volume, a documented proxy because the input schema has no core flag.",
            "annual_weekend": "The original /Volumes/T7/OSS4SG ICSE New Experements/recreate_annual_pattern_plots.py aggregates core churn and core commit counts by day of year using an is_core field. This input schema lacks churn/is_core, so this implementation reports commit counts by supplied or 80%-volume-derived core identity. No standalone weekend analysis script was found; weekend means UTC Saturday/Sunday timestamps.",
            "deviations": "Corrected current-month handling: rolling windows are emitted only when their exclusive end is <= cutoff. The reported comparable average_join_rate and average_departure_rate use only windows with the full configured follow-up after window end; non-mature windows retain join_rate but have null departure_rate/retention_ratio. This avoids downward censoring bias from recent windows. Calendar quarter overlap uses first-to-last contribution span (with recent right-censoring), not commit-in-quarter activity. Day-of-year arrays use leap year 2000 as a 366-bin month/day alignment reference, retaining a separate February 29 bin. Naive timestamps are treated as UTC.",
        },
    }
