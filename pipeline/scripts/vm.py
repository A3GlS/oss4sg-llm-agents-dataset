#!/usr/bin/env python3
"""Run a command inside the small cluster VM from this Mac."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('command', nargs='?', help='Shell command to run inside the VM')
actions = parser.add_mutually_exclusive_group()
actions.add_argument('--status', action='store_true')
actions.add_argument('--stop', action='store_true')
args = parser.parse_args()
if args.command and (args.status or args.stop):
    parser.error('Use either a guest command, --status, or --stop')
if not (args.status or args.stop or args.command):
    parser.error('Provide a command, --status, or --stop')
state = json.loads((Path(__file__).resolve().parents[1] / 'output/agent-vm/state.json').read_text())
remote = '/opt/oss4sg-study/scripts/agent_vm.py'
command = ['srun', '--jobid=' + state['job_id'], '--overlap', '--nodes=1', '--ntasks=1',
           '--cpus-per-task=1', '--gres=none', '--time=00:03:00', 'python3', remote]
command += ['status'] if args.status else ['stop'] if args.stop else ['exec', args.command]
raise SystemExit(subprocess.call(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                                 'research-cluster', shlex.join(command)]))
