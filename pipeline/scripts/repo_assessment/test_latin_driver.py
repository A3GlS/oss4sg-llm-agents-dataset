"""Driver fixtures only: no Slurm, VM, clone or model calls."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .contracts import repository_identity
from .latin_driver import aggregate, cell_argv, drive, slurm_seconds, validate_plan
from .storage import atomic_json, read_json


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.project, self.root = self.base/'project', self.base/'runs'
        (self.project/'scripts/repo_assessment').mkdir(parents=True)
        (self.project/'scripts/repo_assessment_resources').mkdir()
        # Rotate the three strategies so each occupies each position once.
        variants = ('baseline', 'evidence_first', 'target_first')
        runs = []
        for block in range(3):
            for position in range(3):
                sequence = len(runs) + 1
                runs.append({'sequence': sequence, 'position_in_block': position + 1,
                             'variant': variants[(position + block) % 3],
                             'url': f'https://github.com/example/project-{block}',
                             'run_dir': f'cell-{sequence}'})
        self.plan = {'runs': runs, 'equal_settings': {
            'workers': 1, 'steps': 50, 'agent_wall_seconds': 900,
            'validation_rounds': 3, 'output_tokens': 8192, 'reasoning': 'medium'}}
        self.commits = {repository_identity(r['url'])['key']: 'a'*40 for r in self.plan['runs']}
        self.commit_map = self.base/'commits.json'
        atomic_json(self.commit_map, self.commits)
        self.calls = []

    def allocator(self, job):
        return {'job': str(job), 'state': 'RUNNING', 'node': 'compute-node', 'remaining_seconds': 6000}

    def spawn(self, argv, **kwargs):
        self.calls.append(argv)
        path = Path(argv[argv.index('--run-dir')+1])
        url = read_json(Path(argv[argv.index('--input')+1]))[0]
        identity = repository_identity(url)
        attempt = path/'projects'/identity['id']/'attempt-0001'
        status = {**identity, 'attempt': str(attempt), 'status': 'completed',
                  'archive_saved': True, 'reset_clean': True, 'task_id': 'b'*32+str(len(self.calls))}
        atomic_json(attempt/'status.json', status)
        atomic_json(attempt/'tree-inventory.json', {'commit': 'a'*40, 'tracked_file_count': 1})
        atomic_json(attempt/'validation.json', {'valid': True, 'source_evidence': {'valid': True}})
        atomic_json(attempt/'assessment.json', {'evidence': [{'id': 'E1'}]})
        atomic_json(path/'run.json', {'prompt_variant': argv[argv.index('--variant')+1],
            'controller': {'pid': 333, 'host': 'compute-node.research-cluster.local', 'start_ticks': '444'}})
        atomic_json(path/'summary.json', {'counts': {'completed': 1, 'failed': 0, 'pending': 0, 'running': 0, 'abandoned': 0}, 'projects': [status]})
        class Child:
            pid = 99
            def poll(self): return 0
            def wait(self): return 0
        return Child()

    def run_driver(self, **overrides):
        arguments = dict(approved=True, allocator=self.allocator, spawn=self.spawn,
                         clock=lambda: 1000, sleep=lambda value: None)
        arguments.update(overrides)
        with patch('repo_assessment.latin_driver.process_receipt', return_value={
                'host': 'fixture', 'pid': 99, 'start_ticks': '111'}), patch('repo_assessment.latin_driver.process_live', return_value=False):
            return drive(self.plan, self.project, self.root, self.commit_map, '12331944', 10000, **arguments)

    def test_time_formats_and_fixed_single_vm_full_cpu_command(self):
        self.assertEqual(slurm_seconds('1-02:03:04'), 93784)
        self.assertEqual(slurm_seconds('12:30'), 750)
        argv = cell_argv(self.project, self.root/'cell', self.base/'input', self.commit_map, self.plan['runs'][0], '123')
        for flag in ('--cpus-per-task=16', '--cpu-bind=none', '--gres=none', '--time=00:30:00'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index('--workers')+1], '1')
        self.assertEqual(argv[argv.index('--reasoning')+1], 'medium')
        self.assertEqual(argv[argv.index('--validation-rounds')+1], '3')
        self.assertEqual(argv[argv.index('--seconds')+1], '900')

    def test_plan_rejects_duplicate_cells_missing_pins_or_profile_drift(self):
        validate_plan(self.plan, self.commits)
        duplicate = copy.deepcopy(self.plan)
        duplicate['runs'][1]['url'] = duplicate['runs'][0]['url']
        duplicate['runs'][1]['variant'] = duplicate['runs'][0]['variant']
        with self.assertRaises(ValueError): validate_plan(duplicate, self.commits)
        with self.assertRaises(ValueError): validate_plan(self.plan, {})
        wrong = copy.deepcopy(self.plan); wrong['equal_settings']['reasoning'] = 'low'
        with self.assertRaises(ValueError): validate_plan(wrong, self.commits)

    def test_no_launch_without_handoff_or_insufficient_cleanup_budget(self):
        with self.assertRaisesRegex(RuntimeError, 'handoff'):
            self.run_driver(approved=False)
        state = self.run_driver(allocator=lambda job: {**self.allocator(job), 'remaining_seconds': 2399})
        self.assertEqual(state['phase'], 'checkpoint_deadline')
        self.assertEqual(self.calls, [])

    def test_nine_serial_cells_and_resume_skip_exact_terminal_cells(self):
        state = self.run_driver()
        self.assertEqual(state['phase'], 'nine_cells_terminal')
        self.assertEqual(len(self.calls), 9)
        self.assertTrue(all(cell['controller_exit_observed_by_srun'] for cell in state['cells'].values()))
        self.assertEqual(state['comparison']['status'], 'pending_argument_reviews')
        self.run_driver()
        self.assertEqual(len(self.calls), 9)

    def test_existing_unknown_directory_and_running_cell_are_never_retried(self):
        existing = self.root/Path(self.plan['runs'][0]['run_dir']).name
        existing.mkdir(parents=True)
        state = self.run_driver()
        self.assertEqual(state['phase'], 'needs_attention')
        self.assertEqual(self.calls, [])

    def test_interrupted_owned_cell_and_failed_archive_are_never_retried(self):
        self.run_driver()
        state = read_json(self.root/'driver-status.json')
        state['cells']['1']['phase'] = 'running'
        atomic_json(self.root/'driver-status.json', state)
        count = len(self.calls)
        self.assertEqual(self.run_driver()['phase'], 'needs_attention')
        self.assertEqual(len(self.calls), count)
        # A separate fake controller may finish but fail to preserve evidence.
        self.root = self.base/'archive-failure'
        original = self.spawn
        def failure(argv, **kwargs):
            child = original(argv, **kwargs)
            run = Path(argv[argv.index('--run-dir')+1])
            receipt = read_json(run/'summary.json')['projects'][0]
            actual = read_json(Path(receipt['attempt'])/'status.json')
            actual['archive_saved'] = False
            atomic_json(Path(receipt['attempt'])/'status.json', actual)
            return child
        state = self.run_driver(spawn=failure)
        self.assertEqual(state['phase'], 'needs_attention')
        self.assertEqual(len(state['cells']), 1)

    def test_node_change_and_missing_archive_stop_before_next_cell(self):
        observed = [self.allocator('1'), self.allocator('1'), {**self.allocator('1'), 'node': 'another-node'}]
        state = self.run_driver(allocator=lambda job: observed.pop(0))
        self.assertEqual(state['phase'], 'needs_attention')
        self.assertEqual(len(self.calls), 1)

    def test_changed_native_code_stops_before_next_cell(self):
        original = self.spawn
        def changed(argv, **kwargs):
            child = original(argv, **kwargs)
            (self.project/'scripts/mini_agent.py').write_text('# changed fixture\n')
            return child
        state = self.run_driver(spawn=changed)
        self.assertEqual(state['phase'], 'needs_attention')
        self.assertEqual(len(self.calls), 1)

    def test_argument_review_is_bound_to_final_form_and_missing_cost_is_unavailable(self):
        self.run_driver()
        for row in self.plan['runs']:
            run = self.root/Path(row['run_dir']).name
            status = read_json(run/'summary.json')['projects'][0]
            attempt = Path(status['attempt'])
            review = {'repository_key': status['key'], 'commit': 'a'*40, 'task_id': status['task_id'],
                      'source_behavior_review': 'passed', 'argument_review': 'completed_with_limits',
                      'reviewer': 'Fixture only', 'notes': ['Not actual reviewed projects.'],
                      'reviewed_evidence_ids': ['E1'], 'reviewed_artifact_sha256': {
                          str(attempt/'assessment.json'): hashlib.sha256((attempt/'assessment.json').read_bytes()).hexdigest()}}
            atomic_json(attempt/'semantic-review.json', {'project_reviews': [review]})
        choice = aggregate(self.root, self.plan)
        self.assertEqual(choice['status'], 'inconclusive_tie')
        self.assertIsNone(choice['winner'])
        self.assertTrue(all(score['total_tokens_all_attempts'] is None for score in choice['quality'].values()))
        first = Path(read_json(self.root/Path(self.plan['runs'][0]['run_dir']).name/'summary.json')['projects'][0]['attempt'])
        atomic_json(first/'assessment.json', {'evidence': [{'id': 'changed'}]})
        choice = aggregate(self.root, self.plan)
        self.assertEqual(choice['quality']['baseline']['acceptable_reviewed_assessments'], 2)
        self.assertEqual(choice['status'], 'pending_argument_reviews')


if __name__ == '__main__':
    unittest.main()
