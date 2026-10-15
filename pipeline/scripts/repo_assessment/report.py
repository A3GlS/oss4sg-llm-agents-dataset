"""Derived comparison tables; label agreement is not ground-truth accuracy."""
import csv
import json
from pathlib import Path
import statistics

from .storage import atomic_json, read_json
from .pipeline import model_and_tool_metrics


def as_object(value):
    return value if isinstance(value, dict) else {}


def project_rows(run_dir):
    run_dir = Path(run_dir)
    run = read_json(run_dir / "run.json", {})
    summary = read_json(run_dir / "summary.json", {})
    for project in summary.get("projects", []):
        attempt = Path(project.get("attempt", ""))
        assessment = as_object(read_json(attempt / "assessment.json", {})) if project.get("attempt") else {}
        final = read_json(attempt/'final-result.json', {}) if project.get('attempt') else {}
        decision = as_object(final.get('decision'))
        sdg = as_object(assessment.get('sdg_assessment'))
        validation = read_json(attempt / "validation.json", {}) if project.get("attempt") else {}
        reset = read_json(attempt / "reset.json", {}) if project.get("attempt") else {}
        reset_timing = reset.get('reset_receipt', reset)
        timings = read_json(attempt / "timings.json", {}) if project.get("attempt") else {}
        if project.get('attempt') and (attempt / 'agent/events.jsonl').exists():
            # Recompute attribution from authoritative origin-tagged journal
            # actions, including runs whose saved timing table predates this fix.
            timings = model_and_tool_metrics(attempt / 'agent')
        result = read_json(attempt / "agent/result.json", {}) if project.get("attempt") else {}
        inventory = read_json(attempt / "tree-inventory.json", {}) if project.get("attempt") else {}
        usage = [request.get("usage") or {} for request in timings.get("model_requests", [])]
        requests = timings.get('model_requests', [])
        total_usage = lambda key: sum(value[key] for value in usage) if usage and all(isinstance(value.get(key), int) for value in usage) else None
        request_seconds = sum(request['elapsed_seconds'] for request in requests) if requests and all(isinstance(request.get('elapsed_seconds'), (int, float)) for request in requests) else None
        coverage = as_object(assessment.get("coverage"))
        verified_coverage = validation.get('coverage', {})
        counts = timings.get('counts', {})
        yield {"run": str(run_dir), "variant": run.get("prompt_variant"), "repository": project["key"],
               "status": project["status"], "commit": inventory.get("commit"),
               "source_checked": validation.get("source_evidence", {}).get("valid", False),
               "oss4sg": as_object(decision.get('oss4sg', assessment.get('oss4sg'))).get('status'),
               "sdg_goals": ';'.join(g for g, result in decision['goals'].items() if result['status'] in ('yes','supported'))
                    if 'goals' in decision else ';'.join(map(str, sdg.get('goals', []))),
               "supported_targets": ';'.join(t for t, result in decision['targets'].items() if result['status'] in ('yes','supported'))
                    if 'targets' in decision else ';'.join(t['target_id'] for t in sdg.get('targets', []) if t.get('status') in ('yes','supported')),
               "tracked_files": inventory.get("tracked_file_count"),
               "reported_inspected_files": len(coverage['inspected_paths']) if 'inspected_paths' in coverage else None,
               "verified_citations": len(validation['source_evidence']['verified_citations'])
                    if 'verified_citations' in validation.get('source_evidence', {}) else None,
               'observed_inspected_files': len(verified_coverage['observed_paths']) if 'observed_paths' in verified_coverage else None,
               'observed_source_reads': len(verified_coverage['observed_source_reads']) if 'observed_source_reads' in verified_coverage else None,
               'observed_source_code_files': len(verified_coverage['inspected_source_paths']) if 'inspected_source_paths' in verified_coverage else None,
               "model_calls": result.get("model_calls"),
               'agent_model_requests': counts.get('agent_model_requests'),
               'compaction_model_requests': counts.get('compaction_model_requests'),
               'total_model_requests': counts.get('total_model_requests'),
               "tool_calls": counts.get('native_tool_calls', result.get('native_tool_calls', result.get('tool_calls'))),
               'controller_validation_commands': counts.get('controller_validation_commands', result.get('controller_validation_commands')),
               'transport_commands': counts.get('transport_commands', result.get('transport_commands')),
               'unattributed_transport_commands': counts.get('unattributed_transport_commands'),
               'validation_failures': result.get('validation_failures'),
               "compactions": result.get("compactions"), "agent_seconds": result.get("elapsed_seconds"),
               "request_seconds_including_queue": request_seconds,
               "prompt_tokens_total": total_usage('prompt_tokens'),
               "completion_tokens_total": total_usage('completion_tokens'),
               "reset_seconds": reset_timing.get("reset_seconds"), "ready_seconds": reset_timing.get("ready_seconds"),
               "archive_saved": project.get("archive_saved"), "reset_clean": project.get("reset_clean"),
               "task_id": project.get("task_id"), "error": project.get("error")}


def report(run_dirs, destination):
    directory = Path(destination)
    directory.mkdir(parents=True, exist_ok=True)
    rows = [row for run in run_dirs for row in project_rows(run)]
    if rows:
        with (directory / "project-comparison.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    variants = {}
    for variant in sorted({row["variant"] for row in rows if row.get("variant")}):
        group = [row for row in rows if row["variant"] == variant]
        complete = [row for row in group if row["status"] == "completed"]
        median = lambda key: statistics.median([row[key] for row in complete if isinstance(row.get(key), (int, float))]) if any(isinstance(row.get(key), (int, float)) for row in complete) else None
        median_all = lambda key: statistics.median([row[key] for row in group if isinstance(row.get(key), (int, float))]) if any(isinstance(row.get(key), (int, float)) for row in group) else None
        summed_all = lambda key: sum(row[key] for row in group) if group and all(isinstance(row.get(key), (int, float)) for row in group) else None
        variants[variant] = {"attempted": len(group), "completed": len(complete),
                             "failed_or_incomplete": len(group) - len(complete),
                             "median_inspected_paths_self_reported": median("reported_inspected_files"),
                             'median_observed_source_files_completed': median('observed_inspected_files'),
                             'median_observed_code_files_completed': median('observed_source_code_files'),
                             "median_verified_citations": median("verified_citations"),
                             "median_elapsed_seconds": median("agent_seconds"),
                             'median_elapsed_seconds_all_attempts': median_all('agent_seconds'),
                             'validation_failures_all_attempts': summed_all('validation_failures'),
                             'completion_tokens_all_attempts': summed_all('completion_tokens_total'),
                             'native_tools_all_attempts': summed_all('tool_calls'),
                             'controller_validation_commands_all_attempts': summed_all('controller_validation_commands'),
                             "median_reset_seconds": median("reset_seconds")}
    grouped = {}
    for row in rows:
        grouped.setdefault(row["repository"], []).append(row)
    comparisons = []
    for key, group in grouped.items():
        commits = {row["commit"] for row in group if row["commit"]}
        comparisons.append({"repository": key, "runs": len(group), "same_inspected_commit": len(commits) == 1 and all(row['commit'] for row in group),
                            "commits": sorted(commits), "oss4sg_statuses": [row["oss4sg"] for row in group],
                            "sdg_goal_sets": [row["sdg_goals"] for row in group]})
    summary = {"variants": variants, "matched_repositories": comparisons, "projects": rows,
               "interpretation": "Mechanical completion, citation correspondence and coverage are measured. Label agreement and prompt preference do not establish classification accuracy without independent human gold labels."}
    atomic_json(directory / "comparison.json", summary)
    return summary
