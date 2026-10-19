#!/usr/bin/env python3
"""Named Ubuntu experiment VMs, clean qcow2 resets, and observed Slurm/QMP status."""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import uuid

import ubuntu_vm
from vm_seed import prepare_seed

PROJECT = ubuntu_vm.PROJECT
DATA = ubuntu_vm.DATA
CONTROLLER = PROJECT / 'scripts/ubuntu_vm.py'
CPU_RESERVE = max(0, int(os.environ.get('OSS4SG_VM_CPU_RESERVE', '6')))
MEMORY_RESERVE_MB = max(0, int(os.environ.get('OSS4SG_VM_MEMORY_RESERVE_GB', '100'))) * 1024


def name_value(value):
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', value):
        raise argparse.ArgumentTypeError('Use a short lowercase name, such as experiment-1.')
    return value


def state_path(name):
    return PROJECT / 'results' / f'agent_vm_{name}_state.json'


def read_state(name):
    return json.loads(state_path(name).read_text())


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.' + str(os.getpid()) + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def states():
    result = []
    for path in sorted((PROJECT / 'results').glob('agent_vm_*_state.json')):
        try:
            result.append(json.loads(path.read_text()))
        except (ValueError, OSError):
            continue
    return result


def step(job, cpus=1, seconds=180):
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return ['srun', '--jobid=' + str(job), '--overlap', '--nodes=1', '--ntasks=1',
            '--cpus-per-task=' + str(cpus), '--gres=none', '--cpu-bind=none',
            f'--time={hours:02}:{minutes:02}:{seconds:02}']


def allocation(job):
    text = subprocess.check_output(['scontrol', 'show', 'job', str(job), '-o'], text=True)
    if 'JobState=RUNNING' not in text:
        raise RuntimeError('The selected Slurm allocation is not running.')
    cpus = int(re.search(r'\bNumCPUs=(\d+)', text).group(1))
    tres = re.search(r'\bAllocTRES=(\S+)', text).group(1)
    mem = re.search(r'(?:^|,)mem=(\d+(?:\.\d+)?)([KMGT]?)', tres)
    memory_mb = float(mem.group(1)) * {'K': 1/1024, 'M': 1, 'G': 1024, 'T': 1024**2, '': 1}[mem.group(2)]
    remaining = subprocess.check_output(['squeue', '--noheader', '--jobs', str(job), '--format=%L'], text=True).strip()
    days, clock = remaining.split('-', 1) if '-' in remaining else ('0', remaining)
    units = list(map(int, clock.split(':')))
    seconds = sum(value * 60**index for index, value in enumerate(reversed(units))) + int(days)*86400
    return cpus, int(memory_mb), seconds


def allocated_identity(job, cpus):
    # A c2 step otherwise reuses the same first two allocated cores for every VM.
    command = step(job, cpus, 60) + ['--mem=128M', 'python3', '-c',
        'import json,os,socket; print(json.dumps({"hostname":socket.gethostname(),'
        '"cpu_ids":sorted(os.sched_getaffinity(0))}))']
    response = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if response.returncode:
        raise RuntimeError('Cannot observe allocated CPU set: ' + response.stderr.strip())
    return json.loads(response.stdout)


def launch_running(state):
    path = PROJECT / 'results' / f"agent_vm_{state['name']}_launch.json"
    if not path.exists():
        return False
    launch = json.loads(path.read_text())
    if launch.get('login_host') != socket.gethostname():
        # A detached srun may have been started on a different login node. The
        # authoritative compute-node status must be queried instead.
        return None
    identity = ubuntu_vm.process_identity(launch['srun_client_pid'])
    if not identity or identity['state'] == 'Z':
        return False
    if launch.get('srun_start_ticks') and identity['start_ticks'] != launch['srun_start_ticks']:
        return False
    return str(CONTROLLER).encode() in identity['argv'] and state['name'].encode() in identity['argv']


def controller(state, action, *arguments, seconds=180):
    if (state.get('hostname') == socket.gethostname() and
            str(state.get('job_id')) == os.environ.get('SLURM_JOB_ID')):
        command = ['python3', str(CONTROLLER), '--name', state['name'], action, *map(str, arguments)]
    else:
        command = step(state['job_id'], seconds=seconds) + [
            '--mem=256M', 'python3', str(CONTROLLER), '--name', state['name'], action, *map(str, arguments)]
    response = subprocess.run(command, capture_output=True, text=True, timeout=seconds + 10)
    if response.returncode:
        raise RuntimeError(f"VM {action} failed: " + (response.stderr.strip() or response.stdout.strip()))
    return json.loads(response.stdout)



def scheduler_state(job):
    answer = subprocess.run(['scontrol', 'show', 'job', str(job), '-o'],
                            capture_output=True, text=True, timeout=15)
    match = re.search(r'\bJobState=(\S+)', answer.stdout)
    if match:
        return match.group(1).split('+')[0]
    answer = subprocess.run(['sacct', '--noheader', '--parsable2', '--allocations',
                             '--jobs', str(job), '--format=JobIDRaw,State'],
                            capture_output=True, text=True, timeout=15)
    for line in answer.stdout.splitlines():
        fields = line.split('|')
        if len(fields) > 1 and fields[0] == str(job):
            return fields[1].split()[0].split('+')[0]
    return None


def observe(state):
    if state.get('qemu_pid') and state.get('hostname'):
        try:
            observed = controller(state, 'status', seconds=60)
        except RuntimeError:
            terminal = scheduler_state(state['job_id'])
            if terminal not in {'COMPLETED', 'CANCELLED', 'FAILED', 'TIMEOUT', 'OUT_OF_MEMORY',
                                'NODE_FAIL', 'BOOT_FAIL', 'DEADLINE', 'PREEMPTED'}:
                raise
            return {**state, 'active': False, 'ready': False, 'starting': False,
                    'controller_active': False, 'live_status': {'status': 'allocation_ended'},
                    'scheduler_state': terminal, 'observed_epoch': time.time()}
        observed['starting'] = bool(not observed['active'] and
                                   state.get('phase') in ('starting', 'provisioning', 'booting') and
                                   launch_running(state))
        return observed
    # No QEMU PID exists yet: count the live launch as a resource reservation,
    # but do not label a saved starting receipt a running or ready guest.
    launch_live = launch_running(state)
    return {**state, 'active': False, 'ready': False,
            'starting': bool(launch_live), 'live_status': {'status': 'starting' if launch_live else 'stopped'},
            'observed_epoch': time.time()}


def alive(state):
    observed = observe(state)
    return bool(observed['active'])


def reserved(state):
    try:
        observed = observe(state)
    except RuntimeError as error:
        # Another worker can delete a stopped VM after states() took its snapshot.
        # Only that exact disappeared registration is an empty reservation.
        if 'FileNotFoundError' in str(error) and str(state_path(state['name'])) in str(error) and not state_path(state['name']).exists():
            return False
        raise
    return bool(observed['active'] or observed.get('starting'))


def wait_ready(name, timeout=900):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = read_state(name)
        observed = observe(state)
        if observed.get('ready'):
            return observed
        if state.get('phase') == 'error':
            raise RuntimeError(f"{name} failed: {state.get('error') or state.get('shutdown_error')}")
        if not observed.get('active') and not observed.get('starting'):
            raise RuntimeError(f'{name} controller exited before the guest became ready.')
        time.sleep(1)
    raise TimeoutError(f'{name} did not become ready within {timeout} seconds.')


def choose_cpus(permitted, active, needed):
    pool = sorted(permitted)[CPU_RESERVE:]
    used = {cpu for state in active for cpu in state.get('host_cpu_ids', [])}
    if any(not state.get('host_cpu_ids') for state in active):
        raise RuntimeError('An existing VM has no recorded CPU placement; stop it before assigning new guests.')
    available = [cpu for cpu in pool if cpu not in used]
    if len(available) < needed:
        raise RuntimeError('Insufficient distinct allocated CPU IDs for another guest.')
    return available[-needed:]


def _start_locked(args):
    allocated_cpus, allocated_mem, remaining = allocation(args.job)
    current = [state for state in states() if reserved(state)]
    if any(state.get('name') == args.name for state in current):
        raise RuntimeError(f'{args.name} is already active or starting.')
    same_job = [state for state in current if str(state['job_id']) == str(args.job)]
    used_cpus = sum(state['vcpus'] for state in same_job)
    used_mem = sum(state['memory_mb'] + 1024 for state in same_job)
    cpu_budget = max(0, allocated_cpus - CPU_RESERVE)
    memory_budget = max(0, allocated_mem - MEMORY_RESERVE_MB)
    memory_mb = args.memory_gb * 1024
    if used_cpus + args.cpus > cpu_budget or used_mem + memory_mb + 1024 > memory_budget:
        raise RuntimeError(f'VM budget exceeded: used {used_cpus}/{cpu_budget} CPUs and '
                           f'{used_mem}/{memory_budget} MiB.')
    seconds = min(math.ceil(args.hours * 3600), remaining - 60)
    if seconds < 180:
        raise RuntimeError('The allocation has less than three minutes available for a VM.')
    identity = allocated_identity(args.job, allocated_cpus)
    cpu_ids = choose_cpus(identity['cpu_ids'], same_job, args.cpus)
    base = DATA / 'ubuntu-24.04-minimal-cloudimg-amd64-20261001.img'
    baseline = DATA / f'{args.name}-golden.qcow2'
    disk = DATA / f'{args.name}.qcow2'
    marker = DATA / f'{args.name}.provisioned'
    if not base.is_file():
        raise RuntimeError('The pinned Ubuntu base image is missing.')
    if marker.exists() and not baseline.exists():
        raise RuntimeError('A provisioned marker without a golden image cannot establish a clean reset.')
    baseline_record = {}
    if baseline.exists():
        baseline_record = json.loads((DATA / f'{args.name}.baseline.json').read_text())
        if args.disk_gb < baseline_record['disk_gb']:
            raise RuntimeError('Cannot shrink the disk below the clean baseline size.')
    seed = prepare_seed(args.name, DATA / f'{args.name}-seed.iso')
    if not disk.exists():
        ubuntu_vm.create_overlay(baseline if baseline.exists() else base, disk, args.disk_gb)
    else:
        info = json.loads(ubuntu_vm.image_tool('info', '--output=json', disk))
        if info['virtual-size'] != args.disk_gb * 1024**3:
            raise RuntimeError('Existing disk size differs; use reset --disk-gb to recreate it.')
    generation = uuid.uuid4().hex
    # Every overlap launch requests the full allocation CPU set, then narrows to
    # distinct permitted IDs before QEMU starts. It does not alter model affinity.
    command = step(args.job, allocated_cpus, seconds) + [
        f'--mem={args.memory_gb + 1}G', 'python3', str(CONTROLLER), '--name', args.name,
        'serve', '--cpus', str(args.cpus), '--memory-mb', str(memory_mb),
        '--disk-gb', str(args.disk_gb), '--network', args.network, '--disk', str(disk),
        '--baseline', str(baseline), '--seed', str(seed), '--generation', generation,
        '--host-cpu-ids', ','.join(map(str, cpu_ids))]
    if not marker.exists():
        command.append('--provision')
    state = {'name': args.name, 'job_id': str(args.job), 'hostname': identity['hostname'],
             'vcpus': args.cpus, 'memory_mb': memory_mb, 'disk_gb': args.disk_gb,
             'host_cpu_ids': cpu_ids, 'network_mode': args.network,
             'phase': 'starting', 'ready': False, 'started_epoch': time.time(),
             'expires_epoch': time.time() + seconds, 'disk': str(disk), 'seed': str(seed),
             'baseline': str(baseline), 'generation': generation,
             'baseline_sha256': baseline_record.get('sha256')}
    write_json(state_path(args.name), state)
    (PROJECT / 'logs').mkdir(parents=True, exist_ok=True)
    with (PROJECT / 'logs' / f'agent-vm-{args.name}-session.log').open('a') as log:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                start_new_session=True)
    birth = ubuntu_vm.process_identity(proc.pid)
    launch = {**state, 'command': command, 'srun_client_pid': proc.pid,
              'srun_start_ticks': birth['start_ticks'] if birth else None,
              'login_host': socket.gethostname()}
    write_json(PROJECT / 'results' / f'agent_vm_{args.name}_launch.json', launch)
    return state


def validate_start(args):
    if args.cpus < 1 or args.memory_gb < 1 or args.disk_gb < 8 or not 0 < args.hours <= 24:
        raise RuntimeError('Use positive CPUs, at least 1 GiB RAM/8 GiB disk, and at most 24 hours.')


def start(args):
    validate_start(args)
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / (args.name + '.lifecycle.lock')).open('a') as lifecycle:
        fcntl.flock(lifecycle, fcntl.LOCK_EX)
        with (DATA / 'manager.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = _start_locked(args)
        return wait_ready(args.name, args.wait_timeout) if args.wait_ready else result


def stop(name, force=False):
    state = read_state(name)
    if not state.get('qemu_pid'):
        if launch_running(state):
            raise RuntimeError('VM is still launching; wait for its PID before stopping.')
        return {'name': name, 'status': 'stopped', 'confirmed_process_exit': True}
    result = controller(state, 'stop', *(['--force'] if force else []), seconds=60)
    deadline = time.monotonic() + 15
    observed = controller(read_state(name), 'status', seconds=60)
    while observed.get('controller_active'):
        if time.monotonic() >= deadline:
            raise RuntimeError('QEMU stopped, but its controller has not exited; reset is unsafe.')
        time.sleep(0.2)
        observed = controller(read_state(name), 'status', seconds=60)
    if observed['active']:
        raise RuntimeError('QEMU remains alive after stop; disk changes are forbidden.')
    return result


def reset(args):
    previous = read_state(args.name)
    for key, default in (('job', str(previous['job_id'])), ('cpus', previous['vcpus']),
                         ('memory_gb', previous['memory_mb'] // 1024),
                         ('disk_gb', previous.get('disk_gb', 40)),
                         ('network', previous.get('network_mode', 'outbound')),
                         ('hours', 2)):
        if getattr(args, key, None) is None:
            setattr(args, key, default)
    validate_start(args)
    started = time.monotonic()
    # Same-name lifecycle operations serialize, while different guests can
    # shut down and boot concurrently. The global lock covers capacity/placement.
    with (DATA / (args.name + '.lifecycle.lock')).open('a') as lifecycle:
        fcntl.flock(lifecycle, fcntl.LOCK_EX)
        stop(args.name, force=True)
        stopped_at = time.monotonic()
        baseline = DATA / f'{args.name}-golden.qcow2'
        if not baseline.is_file() or not (DATA / f'{args.name}.baseline.json').is_file():
            raise RuntimeError('No successfully provisioned clean baseline exists for this VM.')
        if args.disk_gb < json.loads((DATA / f'{args.name}.baseline.json').read_text())['disk_gb']:
            raise RuntimeError('Cannot shrink below the baseline disk size.')
        with (DATA / 'manager.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            disk = DATA / f'{args.name}.qcow2'
            # A process has been observed exited; no live QEMU retains this overlay.
            disk.unlink(missing_ok=True)
            ubuntu_vm.create_overlay(baseline, disk, args.disk_gb)
            overlay_at = time.monotonic()
            result = _start_locked(args)
        if args.wait_ready:
            result = wait_ready(args.name, args.wait_timeout)
    receipt = {'name': args.name, 'previous_generation': previous.get('generation'),
               'generation': result['generation'], 'baseline': str(baseline),
               'baseline_sha256': result.get('baseline_sha256'), 'clean_overlay': True,
               'confirmed_old_process_exit': True, 'stop_seconds': stopped_at - started,
               'overlay_seconds': overlay_at - stopped_at,
               'reset_seconds': time.monotonic() - started,
               'ready': bool(result.get('ready')), 'observed_epoch': time.time(),
               'disk_gb': args.disk_gb}
    destination = PROJECT / 'results/vm-resets' / args.name / (result['generation'] + '.json')
    write_json(destination, receipt)
    return {**result, 'reset_receipt': receipt}


def execute(name, command, timeout=120, max_output_bytes=1048576):
    state = read_state(name)
    return controller(state, 'exec', command, '--timeout', timeout,
                      '--max-output-bytes', max_output_bytes, '--json',
                      seconds=max(180, math.ceil(timeout + 30)))


def export(name, guest_path, destination):
    # Transfer all chunks inside one allocated step. Launching a fresh srun per
    # 48KiB chunk would make a moderately sized repository take hours to export.
    return controller(read_state(name), 'export', '--path', guest_path,
                      '--destination', str(Path(destination).resolve()), seconds=3600)


def lifecycle_options(parser, optional=False):
    default = None if optional else 2
    parser.add_argument('--job', required=not optional)
    parser.add_argument('--cpus', type=int, default=default)
    parser.add_argument('--memory-gb', type=int, default=None if optional else 8)
    parser.add_argument('--disk-gb', type=int, default=None if optional else 40)
    parser.add_argument('--network', choices=('outbound', 'isolated'), default=None if optional else 'outbound')
    parser.add_argument('--hours', type=float, default=None if optional else 2)
    parser.add_argument('--wait-ready', action='store_true')
    parser.add_argument('--wait-timeout', type=float, default=900)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('start', 'reset'):
        item = sub.add_parser(action)
        item.add_argument('name', type=name_value)
        lifecycle_options(item, optional=action == 'reset')
    sub.add_parser('list')
    for action in ('status', 'stop', 'exec', 'export'):
        item = sub.add_parser(action)
        item.add_argument('name', type=name_value)
        if action == 'stop':
            item.add_argument('--force', action='store_true')
        elif action == 'exec':
            item.add_argument('command')
            item.add_argument('--timeout', type=float, default=120)
            item.add_argument('--max-output-bytes', type=int, default=1048576)
            item.add_argument('--json', action='store_true')
        elif action == 'export':
            item.add_argument('--path', default='/home/agent/workspace')
            item.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'start':
        result = start(args)
    elif args.action == 'reset':
        result = reset(args)
    elif args.action == 'list':
        result = [observe(state) for state in states()]
    elif args.action == 'status':
        if state_path(args.name).exists():
            result = observe(read_state(args.name))
        else:
            result = {'name': args.name, 'active': False, 'ready': False,
                      'live_status': {'status': 'not_created'}, 'observed_epoch': time.time()}
    elif args.action == 'stop':
        result = stop(args.name, args.force)
    elif args.action == 'export':
        result = export(args.name, args.path, args.destination)
    else:
        result = execute(args.name, args.command, args.timeout, args.max_output_bytes)
        if not args.json:
            print(result['output'], end='')
            return result['exit_code']
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (RuntimeError, TimeoutError, FileNotFoundError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
