"""In-memory arithmetic checks of analyses, without re-reading collected data."""
import math


def assess(project):
    m, c, s = project["metrics"], project["community"], project["stability"]
    checks = []
    def check(name, passed, observed=None):
        checks.append({"name": name, "passed": bool(passed), "observed": observed})
    counts = project["identity_counts"]
    total, people = m["commit_count"], m["contributor_count"]
    check("commit_count_matches_identity_totals", total == sum(counts.values()), total)
    check("contributor_count_matches_identity_roster", people == len(counts), people)
    check("core_count_within_contributors", 0 <= m["core_contributor_count"] <= people)
    check("bus_factor_within_core_count", 0 <= m["bus_factor"] <= m["core_contributor_count"])
    check("one_time_count_matches_identities", m["one_time_contributor_count"] == sum(n == 1 for n in counts.values()))
    for key in ("core_ratio", "one_time_ratio", "active_ratio_90d", "gini_coefficient", "core_commit_fraction", "nonpersonal_domain_ratio"):
        v = m.get(key)
        check(key + "_bounded", v is None or math.isfinite(v) and 0 <= v <= 1, v)
    annual = s.get("annual_activity", {})
    check("annual_core_casual_counts_match_commits", sum(r["commit_count"] for r in annual.values()) == total)
    check("annual_bins_match_group_totals", all(sum(r["day_of_year_commit_counts"]) == r["commit_count"] for r in annual.values()))
    check("weekend_counts_within_group_totals", all(0 <= r["weekend_commit_count"] <= r["commit_count"] for r in annual.values()))
    windows = s.get("rolling_windows", [])
    check("window_join_departure_counts_within_active_roster", all(0 <= r["joins"] <= r["active_identities"] and 0 <= r["departures"] <= r["active_identities"] for r in windows))
    check("immature_windows_do_not_claim_departure_rates", all(r["departure_rate"] is None for r in windows if not r["departure_followup_complete"]))
    check("retention_ratios_bounded", all(r["retention_ratio"] is None or -1 <= r["retention_ratio"] <= 1 for r in windows))
    events = [i for r in c["weekly_transitions"] for i in r["new_core_identities"]]
    check("first_core_entrants_are_unique", len(events) == len(set(events)))
    records = c["survival_records"]
    check("survival_events_match_weekly_transitions", sum(r["event"] for r in records) == len(events))
    check("survival_durations_nonnegative", all(math.isfinite(r["duration_days"]) and r["duration_days"] >= 0 for r in records))
    check("startup_core_excluded_from_eligible_population", all(not r["eligible"] for r in records if r["baseline_core"]))
    for key, v in project["github"]["counts"].items():
        check("github_" + key + "_nonnegative_integer", v is None or isinstance(v, int) and not isinstance(v, bool) and v >= 0, v)
    closed, merged = m.get("closed_prs"), m.get("merged_prs")
    check("merged_prs_included_in_closed_prs", closed is None or merged is None or merged <= closed)
    check("code_characters_within_source_characters", 0 <= m["code_characters"] <= m["total_characters"])
    return {"status": "passed" if all(r["passed"] for r in checks) else "failed",
            "scope": "Arithmetic consistency of already computed analyses in memory; no export verification or raw-data re-read",
            "checks": checks, "failed_checks": [r["name"] for r in checks if not r["passed"]]}
