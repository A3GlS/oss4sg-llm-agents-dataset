"""Durable serial launcher for the planned nine cells; dry-run by default.

This starts only the existing assessment CLI in the existing Slurm allocation.
It never retries a cell, creates services, or repairs model output/review records.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from .contracts import repository_identity
from .report import report
from .pipeline import directory_manifest
from .storage import atomic_json, exclusive_lock, process_live, process_receipt, read_json


def slurm_seconds(value):
    days, clock = (value.split('-', 1) if '-' in value else ('0', value))
    pieces = clock.split(':')
    if len(pieces) == 2:
        hours, minutes, seconds = 0, *map(int, pieces)
    elif len(pieces) == 3:
        hours, minutes, seconds = map(int, pieces)
    else:
        raise ValueError('Unrecognized Slurm remaining-time value: '+value)
    return int(days)*86400 + hours*3600 + minutes*60 + seconds


def allocation(job):
    result = subprocess.run(['squeue', '-h', '-j', str(job), '-o', '%T|%L|%N'],
                            check=True, text=True, capture_output=True, timeout=30)
    rows = result.stdout.strip().splitlines()
    if len(rows) != 1:
        raise RuntimeError('Existing allocation is absent or ambiguous.')
    state, remaining, node = rows[0].split('|')
    if state != 'RUNNING' or not node or '[' in node or ',' in node:
        raise RuntimeError('Expected one running allocation on one unchanged node.')
    return {'job': str(job), 'state': state, 'node': node,
            'remaining_seconds': slurm_seconds(remaining), 'observed_epoch': time.time()}


def validate_plan(plan, commits):
    runs = plan['runs']
    cells = [(repository_identity(row['url'])['key'], row['variant']) for row in runs]
    variants = {'baseline', 'evidence_first', 'target_first'}
    repos = {key for key, _ in cells}
    if len(runs) != 9 or len(repos) != 3 or len(set(cells)) != 9 or any(v not in variants for _, v in cells):
        raise ValueError('Plan must contain exactly one cell for each of three repositories and three strategies.')
    if [row['sequence'] for row in runs] != list(range(1, 10)):
        raise ValueError('Plan order must be the recorded serial sequence 1–9.')
    if any({row['variant'] for row in runs if row['position_in_block'] == position} != variants
           for position in (1, 2, 3)):
        raise ValueError('Each strategy must occupy each recorded block position once.')
    for key in repos:
        commit = commits.get(key)
        if not isinstance(commit, str) or len(commit) != 40 or any(c not in '0123456789abcdef' for c in commit):
            raise ValueError('A single actual pinned commit is required for '+key)
    settings = plan['equal_settings']
    required = {'workers': 1, 'steps': 50, 'agent_wall_seconds': 900,
                'validation_rounds': 3, 'output_tokens': 8192, 'reasoning': 'medium'}
    if any(settings.get(key) != value for key, value in required.items()):
        raise ValueError('All nine cells must use the approved identical medium profile and fixed budgets.')


def cell_argv(project, run_dir, input_file, commit_map, row, job):
    return ['srun', '--jobid='+str(job), '--overlap', '--cpu-bind=none', '--nodes=1', '--ntasks=1',
        '--cpus-per-task=16', '--gres=none', '--mem=16G', '--time=00:30:00',
        'python3', '-m', 'repo_assessment', 'run', '--input', str(input_file),
        '--commit-map', str(commit_map), '--run-dir', str(run_dir), '--job', str(job),
        '--project', str(project), '--resource-dir', str(project/'scripts/repo_assessment_resources'),
        '--workers', '1', '--vm-prefix', 'assessment', '--cpus', '2', '--memory-gb', '8',
        '--disk-gb', '40', '--hours', '2.6', '--variant', row['variant'], '--steps', '50',
        '--seconds', '900', '--validation-rounds', '3', '--max-output-tokens', '8192',
        '--reasoning', 'medium', '--command-timeout', '120', '--base-url', 'http://127.0.0.1:8080/v1',
        '--admission-dir', str(project/'results/assessment-admission'), '--admission-slots', '4']


def terminal_receipt(run_dir):
    run, summary = read_json(run_dir/'run.json', {}), read_json(run_dir/'summary.json', {})
    projects = summary.get('projects', [])
    if len(projects) != 1 or projects[0].get('status') not in ('completed', 'failed'):
        raise RuntimeError('Cell has no single terminal project; preserve it and stop without retry.')
    project = projects[0]
    actual = read_json(Path(project['attempt'])/'status.json', {})
    if actual.get('status') != project['status'] or not actual.get('archive_saved') or not actual.get('reset_clean'):
        raise RuntimeError('Archive/reset terminal evidence is absent; do not assign the VM again.')
    if any(summary.get('counts', {}).get(key, 0) for key in ('pending', 'running', 'abandoned')):
        raise RuntimeError('Cell is incomplete; do not launch the next cell.')
    controller = run.get('controller', {})
    if not controller.get('start_ticks') or not controller.get('host'):
        raise RuntimeError('Exact compute-controller PID birth receipt is missing.')
    return {'counts': summary['counts'], 'project': project,
            'compute_controller': controller, 'archived_before_reset': True}


def frozen_inputs(project):
    names = ['mini_agent.py', 'agent_compaction.py', 'agent_survey.py', 'ubuntu_vm.py',
             'vm_manager.py', 'vm_seed.py', 'vm_protocol.py', 'llm_config.py', 'llm_config.json']
    return {'resources': directory_manifest(project/'scripts/repo_assessment_resources'),
            'pipeline': directory_manifest(project/'scripts/repo_assessment'),
            'core_files': {name: hashlib.sha256((project/'scripts'/name).read_bytes()).hexdigest()
                           for name in names if (project/'scripts'/name).is_file()}}


def aggregate(root, plan):
    runs = [root/Path(row['run_dir']).name for row in plan['runs']]
    actual = [path for path in runs if (path/'summary.json').is_file()]
    result = report(actual, root/'comparison')
    reviewed, reviews_missing = {}, []
    for row in result['projects']:
        run = read_json(Path(row['run'])/'summary.json', {})
        project = next(p for p in run['projects'] if p['key'] == row['repository'])
        attempt = Path(project['attempt'])
        receipt = read_json(attempt/'semantic-review.json', {})
        matches = [r for r in receipt.get('project_reviews', []) if
            (r.get('repository_key'), r.get('commit'), r.get('task_id')) ==
            (row['repository'], row['commit'], row['task_id'])]
        attested = False
        if len(matches) == 1:
            review, form = matches[0], read_json(attempt/'assessment.json', {})
            hashes = review.get('reviewed_artifact_sha256', {})
            assessment_hashes = [value for path, value in hashes.items() if
                (Path(path) if Path(path).is_absolute() else attempt/Path(path)).resolve() == (attempt/'assessment.json').resolve()]
            attested = bool(review.get('reviewer') and review.get('notes') and
                           set(review.get('reviewed_evidence_ids', [])) == {e['id'] for e in form.get('evidence', [])} and
                           assessment_hashes == [hashlib.sha256((attempt/'assessment.json').read_bytes()).hexdigest()])
        quality = attested and matches[0].get('source_behavior_review') == 'passed' and matches[0].get('argument_review') == 'completed_with_limits'
        if row['status'] == 'completed' and not (attested and matches[0].get('argument_review') in ('completed_with_limits', 'blocking_unsupported_claims')):
            reviews_missing.append({'repository': row['repository'], 'variant': row['variant'], 'task_id': row['task_id']})
        reviewed.setdefault(row['variant'], []).append(bool(row['status'] == 'completed' and row['source_checked'] and quality))
    complete_matrix = len(result['projects']) == 9 and all(item['same_inspected_commit'] and item['runs'] == 3 for item in result['matched_repositories'])
    scores = {variant: {'acceptable_reviewed_assessments': sum(values), 'planned': 3,
                        **result['variants'].get(variant, {})} for variant, values in reviewed.items()}
    for variant, score in scores.items():
        group = [row for row in result['projects'] if row['variant'] == variant]
        score['total_tokens_all_attempts'] = sum(row['prompt_tokens_total']+row['completion_tokens_total'] for row in group) if all(
            isinstance(row.get('prompt_tokens_total'), int) and isinstance(row.get('completion_tokens_total'), int) for row in group) else None
    choice = {'status': 'incomplete_matrix' if not complete_matrix else 'pending_argument_reviews' if reviews_missing else 'ready_for_operational_comparison',
              'winner': None, 'quality': scores, 'missing_reviews': reviews_missing,
              'scope': 'Limited independent argument support plus completion/cost; neither label truth nor human certification accuracy.'}
    if choice['status'] == 'ready_for_operational_comparison':
        best = max(score['acceptable_reviewed_assessments'] for score in scores.values())
        if not best:
            choice['status'] = 'no_acceptable_assessments'
            atomic_json(root/'comparison/operational-choice.json', choice)
            return choice
        candidates = [name for name, score in scores.items() if score['acceptable_reviewed_assessments'] == best]
        # Cost can break a quality tie only when all measured quantities exist.
        cost_keys = ['validation_failures_all_attempts', 'total_tokens_all_attempts', 'median_elapsed_seconds_all_attempts']
        if len(candidates) > 1 and all(all(isinstance(scores[name].get(key), (int, float)) for key in cost_keys) for name in candidates):
            ordered = sorted(candidates, key=lambda name: tuple(scores[name][key] for key in cost_keys))
            if tuple(scores[ordered[0]][key] for key in cost_keys) != tuple(scores[ordered[1]][key] for key in cost_keys):
                candidates = ordered[:1]
        choice.update(status='operational_choice' if len(candidates) == 1 else 'inconclusive_tie',
                      winner=candidates[0] if len(candidates) == 1 else None)
    atomic_json(root/'comparison/operational-choice.json', choice)
    return choice


def drive(plan, project, root, commit_map, job, deadline, *, approved=False, allocator=allocation,
          spawn=subprocess.Popen, clock=time.time, sleep=time.sleep):
    commits = read_json(commit_map)
    validate_plan(plan, commits)
    if not approved:
        raise RuntimeError('Explicit parent handoff after the accepted core pair/compaction is required; dry-run does not launch work.')
    root.mkdir(parents=True, exist_ok=True)
    fingerprint = hashlib.sha256(json.dumps({'plan': plan, 'commits': commits, 'job': str(job),
                                            'deadline': deadline}, sort_keys=True).encode()).hexdigest()
    with exclusive_lock(root/'driver.lock'):
        state = read_json(root/'driver-status.json', {})
        if state and state.get('fingerprint') != fingerprint:
            raise RuntimeError('Existing driver manifest differs; use a fresh run root, never overwrite/retry it.')
        first = allocator(job)
        expected_node = state.get('node', first['node'])
        if first['node'] != expected_node:
            raise RuntimeError('Allocation node changed; existing runs remain preserved.')
        state = state or {'fingerprint': fingerprint, 'job': str(job), 'node': expected_node,
                          'hard_deadline_epoch': deadline, 'cells': {}, 'profile': plan['equal_settings']}
        frozen = frozen_inputs(project)
        if state.get('frozen_inputs', frozen) != frozen:
            raise RuntimeError('Frozen code/resources changed; do not resume this comparison.')
        state['frozen_inputs'] = frozen
        state['driver_process'] = process_receipt()
        atomic_json(root/'driver-status.json', state)
        for row in plan['runs']:
            key, run_dir = str(row['sequence']), root/Path(row['run_dir']).name
            previous = state['cells'].get(key)
            if previous:
                if previous.get('phase') != 'terminal' or process_live(previous.get('srun_process', {})) is not False:
                    state.update(phase='needs_attention', stop_reason='Existing cell is live/uncertain or interrupted; no automatic retry.')
                    break
                terminal_receipt(run_dir)
                continue
            if run_dir.exists():
                state.update(phase='needs_attention', stop_reason='An unowned cell directory already exists; do not duplicate it.')
                break
            if frozen_inputs(project) != frozen:
                state.update(phase='needs_attention', stop_reason='Frozen code/resources changed; no new cell launched.')
                break
            try:
                observed = allocator(job)
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                state.update(phase='checkpoint_allocation_unavailable', stop_reason=str(error))
                break
            if observed['node'] != expected_node:
                state.update(phase='needs_attention', stop_reason='Allocation node changed; no new cell launched.')
                break
            remaining = min(observed['remaining_seconds'], deadline-clock())
            if remaining < 30*60 + 10*60:
                state.update(phase='checkpoint_deadline', stop_reason='Fewer than 30 minutes step budget plus 10 minutes cleanup remain.', remaining_seconds=remaining)
                break
            input_file = root/'inputs'/('cell-'+key+'.json')
            atomic_json(input_file, [row['url']])
            argv = cell_argv(project, run_dir, input_file, commit_map, row, job)
            cell = {'phase': 'launching', 'sequence': row['sequence'], 'repository': repository_identity(row['url'])['key'],
                    'variant': row['variant'], 'run_dir': str(run_dir), 'argv': argv, 'allocation': observed,
                    'start_epoch': clock(), 'credential_values_logged': False}
            state['cells'][key] = cell
            atomic_json(root/'driver-status.json', state)
            with (root/('cell-'+key+'-stdout.log')).open('ab', buffering=0) as stdout, (root/('cell-'+key+'-stderr.log')).open('ab', buffering=0) as stderr:
                child = spawn(argv, cwd=project/'scripts', stdout=stdout, stderr=stderr,
                              stdin=subprocess.DEVNULL, start_new_session=True)
                cell.update(phase='running', srun_process=process_receipt(child.pid))
                atomic_json(root/('cell-'+key+'-submission.json'), cell)
                atomic_json(root/'driver-status.json', state)
                while child.poll() is None:
                    sleep(5)
                cell['returncode'] = child.wait()
            cell.update(finish_epoch=clock())
            try:
                receipt = terminal_receipt(run_dir)
                if receipt['compute_controller']['host'].split('.')[0] != expected_node:
                    raise RuntimeError('Cell compute-controller receipt belongs to a different node.')
                cell.update(receipt, phase='terminal', controller_exit_observed_by_srun=True)
            except (RuntimeError, KeyError, OSError) as error:
                cell.update(phase='needs_attention', error=str(error))
                state.update(phase='needs_attention', stop_reason=str(error))
                atomic_json(root/'driver-status.json', state)
                break
            atomic_json(root/('cell-'+key+'-terminal.json'), cell)
            atomic_json(root/'driver-status.json', state)
        else:
            state.update(phase='nine_cells_terminal')
        atomic_json(root/'driver-status.json', state)
        state['comparison'] = aggregate(root, plan)
        atomic_json(root/'driver-status.json', state)
        return state


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--run-root', type=Path, required=True)
    parser.add_argument('--commit-map', type=Path, required=True)
    parser.add_argument('--job', required=True)
    parser.add_argument('--hard-deadline', default='2026-10-13T09:16:00Z')
    parser.add_argument('--execute-after-parent-handoff', action='store_true')
    parser.add_argument('--report-only', action='store_true')
    args = parser.parse_args()
    plan = read_json(args.plan)
    validate_plan(plan, read_json(args.commit_map))
    if args.report_only:
        print(json.dumps(aggregate(args.run_root, plan), indent=2))
    elif not args.execute_after_parent_handoff:
        print(json.dumps({'phase': 'prepared_not_launched', 'cells': 9, 'profile': plan['equal_settings'],
                          'approval': 'Pending accepted core pair, compaction and explicit parent handoff.'}, indent=2))
    else:
        deadline = datetime.fromisoformat(args.hard_deadline.replace('Z', '+00:00')).timestamp()
        state = drive(plan, args.project, args.run_root, args.commit_map, args.job, deadline, approved=True)
        print(json.dumps({'phase': state['phase'], 'cells_recorded': len(state['cells']), 'comparison': state.get('comparison')}, indent=2))
        return 0 if state['phase'] == 'nine_cells_terminal' else 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
