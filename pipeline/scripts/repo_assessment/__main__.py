import argparse
import json
import os
from pathlib import Path
import sys
import time

from .pipeline import AssessmentPipeline, status_snapshot
from .runtime import ResearchVMs, NativeRunner
from .storage import read_json
from .report import report

PROJECT = Path(__file__).resolve().parents[2]


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Assess public repositories in independent reset Ubuntu VMs.")
    actions = parser.add_subparsers(dest="action", required=True)
    status = actions.add_parser("status")
    status.add_argument("run_dir", type=Path)
    stop = actions.add_parser('stop', help='Finish active projects safely, then stop taking new ones')
    stop.add_argument('run_dir', type=Path)
    comparison = actions.add_parser("report")
    comparison.add_argument("run_dirs", nargs="+", type=Path)
    comparison.add_argument("--output", type=Path, required=True)
    run = actions.add_parser("run")
    run.add_argument("--input", type=Path, required=True, help="JSON array of public GitHub repository URLs")
    run.add_argument("--commit-map", type=Path, help="JSON object mapping lowercase owner/repo to fixed commit IDs for prompt comparisons")
    run.add_argument("--run-dir", type=Path, required=True)
    run.add_argument("--job", required=True)
    run.add_argument("--project", type=Path, default=PROJECT)
    run.add_argument("--resource-dir", type=Path, default=PROJECT / "scripts/repo_assessment_resources")
    run.add_argument("--workers", type=int, default=5)
    run.add_argument("--vm-prefix", default="assessment")
    run.add_argument("--cpus", type=int, default=2)
    run.add_argument("--memory-gb", type=int, default=8)
    run.add_argument("--disk-gb", type=int, default=40)
    run.add_argument("--hours", type=float, default=4)
    run.add_argument("--agent-python", default="/global/scratch/researchuser/study-agent-venv/bin/python")
    run.add_argument("--variant", choices=["baseline", "evidence_first", "target_first"], default="evidence_first")
    run.add_argument("--steps", type=int, default=50)
    run.add_argument("--seconds", type=int, default=1800)
    run.add_argument("--max-output-tokens", type=int, default=8192)
    run.add_argument("--reasoning", choices=["low", "medium", "high"], default="medium")
    run.add_argument("--command-timeout", type=int, default=120)
    run.add_argument('--validation-rounds', type=int, choices=range(4), default=2,
                     help='Bounded same-history survey correction rounds; keep identical across prompt variants')
    run.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    run.add_argument("--admission-dir", type=Path, help="One shared request-slot directory for every assessment process")
    run.add_argument("--admission-slots", type=int, default=32, help="Shared investigator admission bound; gateway enforces the global 32-request service cap")
    run.add_argument("--retry-incomplete", action="store_true", help="Explicitly rerun abandoned controller attempts; completed and failed assessments are skipped")
    run.add_argument("--stop-at-end", action="store_true")
    run.add_argument('--voting', action=argparse.BooleanOptionalAction, default=True)
    run.add_argument('--delete-after-project', action=argparse.BooleanOptionalAction, default=True)
    run.add_argument('--results-only', action='store_true', help='Save results/logs and delete the VM directly; skip workspace archive and reset')
    run.add_argument('--gateway-key-file', type=Path,
                     default=Path.home()/'.config/study-assessment/gateway.key')
    args = parser.parse_args()
    if args.action == 'report':
        summary = report(args.run_dirs, args.output)
        print(json.dumps({"variants": summary['variants'], "output": str(args.output)}, indent=2))
        return 0
    if args.action == "status":
        print(json.dumps(status_snapshot(args.run_dir), indent=2))
        return 0
    if args.action == 'stop':
        args.run_dir.mkdir(parents=True, exist_ok=True)
        (args.run_dir/'STOP').touch(mode=0o600)
        if (args.run_dir/'operator.json').exists():
            (args.run_dir/'run').mkdir(exist_ok=True)
            (args.run_dir/'run/STOP').touch(mode=0o600)
        print(json.dumps({'stop_requested': True, 'policy': 'Finish active projects and cleanup; no new assignment.'}))
        return 0
    values = json.loads(args.input.read_text())
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        parser.error("--input must contain a JSON array of repository URL strings.")
    if not 1 <= args.admission_slots <= 32:
        parser.error('--admission-slots must be between one and 32.')
    if min(args.cpus, args.memory_gb, args.disk_gb, args.steps, args.seconds, args.max_output_tokens, args.command_timeout, args.admission_slots) < 1:
        parser.error("Resource and agent limits must be positive.")
    backend = ResearchVMs(args.project, args.job, cpus=args.cpus, memory_gb=args.memory_gb,
                          disk_gb=args.disk_gb, hours=args.hours)
    os.environ['OSS4SG_AGENT_KEY_FILE'] = str(args.gateway_key_file)
    voter = None
    if args.voting:
        from sdg_voting import run_voting
        def voter(attempt):
            return run_voting(attempt/'agent', args.resource_dir, attempt/'voting',
                              args.gateway_key_file, backend.require_allocation_time,
                              admission_dir=runner.admission_dir, admission_slots=args.admission_slots)
    runner = NativeRunner(args.project, python=args.agent_python, steps=args.steps, seconds=args.seconds,
                          command_timeout=args.command_timeout, max_output_tokens=args.max_output_tokens,
                          reasoning=args.reasoning, base_url=args.base_url,
                          admission_dir=args.admission_dir, admission_slots=args.admission_slots,
                          survey_resource_dir=args.resource_dir, validation_rounds=args.validation_rounds)
    pipeline = AssessmentPipeline(args.run_dir, values, backend, runner, args.resource_dir,
                                  workers=args.workers, vm_prefix=args.vm_prefix, variant=args.variant,
                                  retry_incomplete=args.retry_incomplete, stop_at_end=args.stop_at_end,
                                  voter=voter, delete_after_project=args.delete_after_project,
                                  pinned_commits=json.loads(args.commit_map.read_text()) if args.commit_map else None,
                                  results_only=args.results_only)
    pipeline.stop_file = args.run_dir/'STOP'
    reserved = args.seconds + (1200 if args.voting else 0) + (300 if args.results_only else 1200)
    remaining = backend.require_allocation_time(0)
    pipeline.start_before_epoch = time.time()+remaining-reserved
    summary = pipeline.run()
    print(json.dumps(summary, indent=2))
    return 0 if not summary.get('worker_errors') and summary["counts"]["failed"] == 0 and summary["counts"]["pending"] == 0 and summary['counts']['running'] == 0 and summary['counts']['abandoned'] == 0 else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, OSError) as error:
        raise SystemExit(str(error))
