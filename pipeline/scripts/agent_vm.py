#!/usr/bin/env python3
"""Boot and control our small QEMU VM from its allocated compute node."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import time
import uuid

PROJECT = Path('/opt/oss4sg-study')
DATA = Path('/opt/oss4sg-study/agent-vm')
STATE = PROJECT / 'results/agent_vm_state.json'


def qmp(path, command):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(str(path))
        with sock.makefile('rwb', buffering=0) as stream:
            json.loads(stream.readline())
            for operation in ('qmp_capabilities', command):
                stream.write((json.dumps({'execute': operation}) + '\n').encode())
                while True:
                    reply = json.loads(stream.readline())
                    if 'error' in reply:
                        raise RuntimeError(str(reply['error']))
                    if 'return' in reply:
                        break
            return reply['return']


def execute(state, command, timeout=120):
    runtime = Path(state['runtime'])
    with (runtime / 'console.lock').open('a') as lock, socket.socket(socket.AF_UNIX) as sock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sock.connect(state['serial'])
        sock.settimeout(0.3)
        buffer = ''
        deadline = time.monotonic() + timeout
        sock.sendall(b'\n')
        last_nudge = time.monotonic()
        while time.monotonic() < deadline:
            try:
                data = sock.recv(65536)
                if not data:
                    raise RuntimeError('VM console disconnected')
                buffer += data.decode('utf-8', 'replace')
            except socket.timeout:
                if time.monotonic() - last_nudge > 5:
                    sock.sendall(b'\n')
                    last_nudge = time.monotonic()
                continue
            if re.search(r'login:\s*$', buffer):
                sock.sendall(b'cirros\n')
                buffer = ''
            elif re.search(r'Password:\s*$', buffer):
                sock.sendall(b'gocubsgo\n')
                buffer = ''
            elif re.fullmatch(r'(?:[^#$]* )?[$#] ', buffer.replace('\r', '').split('\n')[-1]):
                break
        else:
            raise TimeoutError('VM login timed out: ' + buffer[-1500:])
        token = uuid.uuid4().hex
        begin, end = '__BEGIN_' + token + '__', '__END_' + token + '__:'
        wire = ("stty -echo; printf '\\n__BEGIN_%s__\\n' " + token +
                '; sh -c ' + shlex.quote(command) +
                "; rc=$?; printf '\\n__END_%s__:%s\\n' " + token + ' "$rc"\n')
        sock.sendall(wire.encode())
        buffer = ''
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data = sock.recv(65536)
                if not data:
                    raise RuntimeError('VM console disconnected')
                buffer += data.decode('utf-8', 'replace')
            except socket.timeout:
                continue
            match = re.search(re.escape(end) + r'(\d+)\r?\n', buffer)
            if match and begin in buffer:
                return {'exit_code': int(match.group(1)),
                        'output': buffer.split(begin, 1)[1].split(end, 1)[0].replace('\r', '').strip()}
        raise TimeoutError('VM command timed out: ' + buffer[-1500:])


def serve(args):
    if not os.environ.get('SLURM_JOB_ID'):
        raise RuntimeError('Start the VM inside a Slurm allocation.')
    runtime = Path(os.environ['SLURM_TMPDIR']) / 'study-vm'
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    disk = DATA / 'workspace.qcow2'
    if not disk.exists():
        shutil.copyfile(DATA / 'cirros-0.6.3-x86_64-disk.img', disk)
    for name in ('console.sock', 'qmp.sock'):
        path = runtime / name
        if path.exists():
            with socket.socket(socket.AF_UNIX) as probe:
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    path.unlink()
                else:
                    raise RuntimeError(f'An existing VM is listening on {path}.')
    state = {'job_id': os.environ['SLURM_JOB_ID'], 'hostname': socket.gethostname(),
             'runtime': str(runtime), 'serial': str(runtime / 'console.sock'),
             'qmp': str(runtime / 'qmp.sock'), 'disk': str(disk),
             'memory_mb': 512, 'vcpus': 1, 'network': 'isolated user network; outbound blocked', 'host_shared_folders': [],
             'started_epoch': time.time(), 'ready': False}
    command = [args.qemu, '-name', 'study-agent-vm', '-machine', 'pc,accel=kvm',
               '-cpu', 'host', '-m', '512', '-smp', '1', '-nodefaults', '-display', 'none',
               '-vga', 'none', '-monitor', 'none', '-no-reboot',
               '-kernel', str(DATA / 'cirros-0.6.3-x86_64-kernel'),
               '-initrd', str(DATA / 'cirros-0.6.3-x86_64-initramfs'),
               '-append', 'console=ttyS0 dslist=nocloud',
               '-netdev', 'user,id=isolated,restrict=on,ipv6=off',
               '-device', 'virtio-net-pci,netdev=isolated,romfile=',
               '-drive', f'file={disk},format=qcow2,if=virtio',
               '-chardev', f'socket,id=console,path={state["serial"]},server=on,wait=off',
               '-serial', 'chardev:console', '-qmp', f'unix:{state["qmp"]},server=on,wait=off']
    if args.firmware:
        command += ['-L', args.firmware]
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = args.library_path or ''
    env['QEMU_MODULE_DIR'] = str(Path(args.qemu).parent.parent / 'lib64/qemu-kvm')
    env.pop('LD_PRELOAD', None)
    with (PROJECT / 'logs/agent-vm-qemu.log').open('a') as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env)
        state['qemu_pid'] = process.pid
        STATE.write_text(json.dumps(state, indent=2) + '\n')
        signal.signal(signal.SIGTERM, lambda *_: process.terminate())
        signal.signal(signal.SIGINT, lambda *_: process.terminate())
        try:
            for _ in range(50):
                if process.poll() is not None:
                    raise RuntimeError('QEMU exited; inspect logs/agent-vm-qemu.log')
                if Path(state['serial']).exists() and Path(state['qmp']).exists():
                    break
                time.sleep(0.1)
            state['kvm'] = qmp(state['qmp'], 'query-kvm')
            proof = execute(state, "uname -srm; id; mkdir -p /home/cirros/workspace; printf 'Hello from inside the VM!\\n' > /home/cirros/workspace/proof.txt; cat /home/cirros/workspace/proof.txt; test ! -e /global/project && echo 'Host project directory is not mounted'", timeout=150)
            if proof['exit_code'] != 0:
                raise RuntimeError(str(proof))
            state['proof'] = proof
            state['ready'] = True
            STATE.write_text(json.dumps(state, indent=2) + '\n')
            print(json.dumps(state, indent=2), flush=True)
            process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            state['ready'] = False
            state['stopped_epoch'] = time.time()
            STATE.write_text(json.dumps(state, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    start = sub.add_parser('serve')
    start.add_argument('--qemu', required=True)
    start.add_argument('--firmware')
    start.add_argument('--library-path')
    run = sub.add_parser('exec')
    run.add_argument('command')
    sub.add_parser('status')
    sub.add_parser('stop')
    args = parser.parse_args()
    if args.action == 'serve':
        serve(args)
    else:
        state = json.loads(STATE.read_text())
        if args.action == 'exec':
            result = execute(state, args.command)
            print(result['output'])
            raise SystemExit(result['exit_code'])
        elif args.action == 'status':
            print(json.dumps({**state, 'live_status': qmp(state['qmp'], 'query-status')}, indent=2))
        else:
            execute(state, 'sudo sync')
            print(json.dumps(qmp(state['qmp'], 'quit')))


if __name__ == '__main__':
    main()
