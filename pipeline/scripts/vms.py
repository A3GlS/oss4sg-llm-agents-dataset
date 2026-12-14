#!/usr/bin/env python3
"""Control cluster experiment VMs from the laptop using the server lifecycle."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'output/agent-vm'
PROJECT = '/opt/oss4sg-study'
SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'research-cluster']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('start', 'reset'):
        item = sub.add_parser(action)
        item.add_argument('name')
        item.add_argument('--cpus', type=int, default=None if action == 'reset' else 2)
        item.add_argument('--memory-gb', type=int, default=None if action == 'reset' else 8)
        item.add_argument('--disk-gb', type=int, default=None if action == 'reset' else 40)
        item.add_argument('--network', choices=('outbound', 'isolated'),
                          default=None if action == 'reset' else 'outbound')
        item.add_argument('--hours', type=float, default=None if action == 'reset' else 2)
        item.add_argument('--job', help='Running Slurm allocation; start defaults to the saved job.')
        item.add_argument('--wait-ready', action='store_true')
        item.add_argument('--wait-timeout', type=float, default=900)
    sub.add_parser('list')
    for action in ('exec', 'status', 'stop', 'export'):
        item = sub.add_parser(action)
        item.add_argument('name')
        if action == 'exec':
            item.add_argument('command')
            item.add_argument('--timeout', type=float, default=120)
            item.add_argument('--max-output-bytes', type=int, default=1048576)
            item.add_argument('--json', action='store_true')
        elif action == 'stop':
            item.add_argument('--force', action='store_true')
        elif action == 'export':
            item.add_argument('--path', default='/home/agent/workspace')
            item.add_argument('--destination', type=Path, required=True,
                              help='Local archive destination.')
    args = parser.parse_args()
    if hasattr(args, 'name') and not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', args.name):
        parser.error('Use a short lowercase VM name, such as experiment-1.')
    OUTPUT.mkdir(parents=True, exist_ok=True)
    remote = ['python3', PROJECT + '/scripts/vm_manager.py', args.action]
    if hasattr(args, 'name'):
        remote.append(args.name)
    if args.action in ('start', 'reset'):
        config_path = OUTPUT / 'config.json'
        config = json.loads(config_path.read_text()) if config_path.exists() else {}
        job = args.job or (config.get('job_id') if args.action == 'start' else None)
        if args.action == 'start' and not job:
            parser.error('Specify --job with a running Slurm allocation.')
        for key, value in (('job', job), ('cpus', args.cpus), ('memory-gb', args.memory_gb),
                           ('disk-gb', args.disk_gb), ('network', args.network), ('hours', args.hours)):
            if value is not None:
                remote += ['--' + key, str(value)]
        if args.wait_ready:
            remote.append('--wait-ready')
        remote += ['--wait-timeout', str(args.wait_timeout)]
        response = subprocess.run(SSH + [shlex.join(remote)], capture_output=True, text=True)
        if response.returncode:
            raise SystemExit(response.stderr.strip() or response.stdout.strip())
        state = json.loads(response.stdout)
        config_path.write_text(json.dumps({'job_id': state['job_id']}, indent=2) + '\n')
        (OUTPUT / f"state-{args.name}.json").write_text(json.dumps(state, indent=2) + '\n')
        print(json.dumps(state, indent=2))
    elif args.action == 'export':
        # The server creates/transfers a guest tar.gz, then SCP retrieves the
        # resulting host artifact. No host directory is ever shared into a VM.
        destination = args.destination.resolve()
        remote_path = PROJECT + '/output/vm-exports/' + args.name + '-' + destination.name
        remote += ['--path', args.path, '--destination', remote_path]
        response = subprocess.run(SSH + [shlex.join(remote)], capture_output=True, text=True)
        if response.returncode:
            raise SystemExit(response.stderr.strip() or response.stdout.strip())
        receipt = json.loads(response.stdout)
        destination.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['scp', '-q', '-o', 'BatchMode=yes',
                        'research-cluster:' + remote_path, str(destination)], check=True)
        import hashlib
        digest = hashlib.sha256()
        with destination.open('rb') as stream:
            for data in iter(lambda: stream.read(1048576), b''):
                digest.update(data)
        if digest.hexdigest() != receipt['sha256']:
            raise RuntimeError('Downloaded export hash differs from the server receipt.')
        receipt['local_destination'] = str(destination)
        destination.with_suffix(destination.suffix + '.json').write_text(json.dumps(receipt, indent=2) + '\n')
        print(json.dumps(receipt, indent=2))
    else:
        if args.action == 'exec':
            remote += [args.command, '--timeout', str(args.timeout),
                       '--max-output-bytes', str(args.max_output_bytes)]
            if args.json:
                remote.append('--json')
        elif args.action == 'stop' and args.force:
            remote.append('--force')
        raise SystemExit(subprocess.call(SSH + [shlex.join(remote)]))


if __name__ == '__main__':
    main()
