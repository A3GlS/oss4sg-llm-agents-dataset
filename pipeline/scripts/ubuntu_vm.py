#!/usr/bin/env python3
"""Control a named Ubuntu guest over local UNIX sockets inside its Slurm step."""
import argparse
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import subprocess
import time
import uuid

PROJECT = Path('/opt/oss4sg-study')
DATA = Path('/opt/oss4sg-study/agent-vm')
ROOT = DATA / 'qemu-root'
ANSI = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))')


def qmp(path, command, timeout=3):
    """Read a complete QMP reply; EOF and malformed JSON are distinct failures."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        with sock.makefile('rwb', buffering=0) as stream:
            def read():
                line = stream.readline(65537)
                if not line:
                    raise EOFError('QMP connection closed before a reply.')
                if len(line) > 65536:
                    raise RuntimeError('QMP reply exceeds the protocol limit.')
                return json.loads(line)
            greeting = read()
            if not isinstance(greeting, dict) or 'QMP' not in greeting:
                raise RuntimeError('Missing QMP greeting.')
            for operation in ('qmp_capabilities', command):
                stream.write((json.dumps({'execute': operation}) + '\n').encode())
                while True:
                    reply = read()
                    if not isinstance(reply, dict):
                        raise RuntimeError('QMP reply must be an object.')
                    if 'error' in reply:
                        raise RuntimeError(str(reply['error']))
                    if 'return' in reply:
                        break
            return reply['return']


def process_identity(pid):
    """Linux process birth tick prevents a reused PID from masquerading as QEMU."""
    try:
        data = Path(f'/proc/{int(pid)}/stat').read_text()
        # comm is parenthesized and may contain spaces or closing parentheses.
        fields = data.rsplit(')', 1)[1].split()
        return {'start_ticks': fields[19], 'state': fields[0],
                'argv': Path(f'/proc/{int(pid)}/cmdline').read_bytes().split(b'\0')}
    except (FileNotFoundError, ProcessLookupError):
        return None


def process_running(state):
    if state.get('hostname') != socket.gethostname():
        raise RuntimeError('QEMU process inspection requires the VM compute node.')
    if not state.get('qemu_pid'):
        return False
    identity = process_identity(state['qemu_pid'])
    if not identity or identity['state'] == 'Z':
        return False
    if state.get('qemu_start_ticks') and identity['start_ticks'] != str(state['qemu_start_ticks']):
        return False
    return (any(Path(arg.decode(errors='replace')).name == 'qemu-kvm' for arg in identity['argv'])
            and ('study-' + state['name']).encode() in identity['argv'])



def controller_running(state):
    pid = state.get('controller_pid')
    if not pid:
        return False
    identity = process_identity(pid)
    if not identity or identity['state'] == 'Z':
        return False
    if str(identity['start_ticks']) != str(state.get('controller_start_ticks')):
        return False
    return (str(PROJECT / 'scripts/ubuntu_vm.py').encode() in identity['argv']
            and state['name'].encode() in identity['argv'] and b'serve' in identity['argv'])


def status(state):
    """Observe the process and QMP; a saved ready flag or socket is insufficient."""
    result = {**state, 'active': False, 'ready': False, 'observed_epoch': time.time()}
    allocated_node(state)
    result['active'] = process_running(state)
    result['controller_active'] = controller_running(state)
    if not result['active']:
        result['live_status'] = {'status': 'stopped'}
        return result
    try:
        result['live_status'] = qmp(state['qmp'], 'query-status')
        if not isinstance(result['live_status'], dict):
            raise RuntimeError('QMP status reply must be an object.')
        result['ready'] = bool(state.get('ready') and result['live_status'].get('running'))
    except (OSError, EOFError, ValueError, RuntimeError) as error:
        result.update(live_status={'status': 'unresponsive'}, health_error=str(error))
    return result


def is_alive(state):
    try:
        live = status(state)
        return bool(live['active'] and live['live_status'].get('running'))
    except (OSError, RuntimeError, KeyError, ValueError, TypeError, AttributeError):
        return False


class CommandCancelled(RuntimeError):
    pass


class Capture:
    """Incrementally frame command bytes while retaining at most the requested cap."""
    def __init__(self, token, limit):
        self.begin = ('\n__BEGIN_' + token + '__\n').encode()
        self.end = ('\n__END_' + token + '__:').encode()
        self.limit, self.pending, self.output = limit, b'', bytearray()
        self.started, self.exit_code, self.output_bytes = False, None, 0

    def append(self, data):
        self.output_bytes += len(data)
        self.output.extend(data[:max(0, self.limit - len(self.output))])

    def feed(self, data):
        self.pending += data
        if not self.started:
            offset = self.pending.find(self.begin)
            if offset < 0:
                self.pending = self.pending[-len(self.begin):]
                return
            self.pending = self.pending[offset + len(self.begin):]
            self.started = True
        # Keep only enough unconsumed bytes to recognize an end marker across recv().
        offset = self.pending.find(self.end)
        if offset >= 0:
            tail = self.pending[offset + len(self.end):]
            match = re.match(rb'(\d+)\r?\n', tail)
            if match:
                self.append(self.pending[:offset])
                self.exit_code = int(match.group(1))
                self.pending = b''
                return
        keep = len(self.end) + 16
        if len(self.pending) > keep:
            self.append(self.pending[:-keep])
            self.pending = self.pending[-keep:]

    def result(self, cancelled=False):
        # The guest disables ONLCR for the framed command, preserving real CR bytes.
        return {'exit_code': self.exit_code, 'output': bytes(self.output).decode('utf-8', 'replace'),
                'output_bytes': self.output_bytes, 'truncated': self.output_bytes > self.limit,
                'timed_out': self.exit_code in (124, 137), 'cancelled': cancelled}


def allocated_node(state=None):
    if not all(os.environ.get(key) for key in ('SLURM_JOB_ID', 'SLURM_TMPDIR')):
        raise RuntimeError('Run this controller on an allocated compute node inside a Slurm allocation.')
    # The website runs in the allocation's batch job, which has no STEP_ID.
    # It may control an existing VM only after the node/job checks below.
    if not state and not (os.environ.get('SLURM_STEP_ID') or os.environ.get('SLURM_STEPID')):
        raise RuntimeError('Start a VM inside a Slurm step.')
    if state and (state['hostname'] != socket.gethostname() or
                  str(state['job_id']) != os.environ['SLURM_JOB_ID']):
        raise RuntimeError('This VM belongs to a different node or Slurm allocation.')


def save(state):
    path = PROJECT / ('results/agent_vm_' + state['name'] + '_state.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.' + str(os.getpid()) + '.tmp')
    temporary.write_text(json.dumps(state, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def execute(state, command, timeout=120, max_output_bytes=1048576, cancel_event=None):
    """Run a guest process group with a deadline and bounded, faithful capture.

    Every received byte is also appended to the console log outside the guest.
    GNU timeout kills the command process group even if this client dies.
    Cancellation signals a terminal wrapper that terminates its child group.
    """
    if timeout <= 0 or max_output_bytes < 0:
        raise ValueError('timeout must be positive; output limit must be nonnegative.')
    deadline = time.monotonic() + timeout
    runtime = Path(state['runtime'])
    with (runtime / 'console.lock').open('a') as lock, socket.socket(socket.AF_UNIX) as sock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if cancel_event and cancel_event.is_set():
                    raise CommandCancelled('Cancelled before acquiring the VM console.')
                if time.monotonic() >= deadline:
                    raise TimeoutError('Timed out waiting for the VM console lock.')
                time.sleep(0.1)
        sock.settimeout(0.3)
        sock.connect(state['serial'])
        with Path(state['console_log']).open('ab', buffering=0) as log:
            buffer = bytearray()

            def receive():
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    return None
                if not data:
                    raise RuntimeError('VM console disconnected; inspect ' + state['console_log'])
                log.write(data)
                return data

            sock.sendall(b'\n')
            last_nudge = time.monotonic()
            while time.monotonic() < deadline:
                data = receive()
                if data:
                    buffer.extend(data)
                if cancel_event and cancel_event.is_set():
                    raise CommandCancelled('Cancelled before starting the guest command.')
                line = ANSI.sub('', bytes(buffer).decode('utf-8', 'replace')).replace('\r', '').rsplit('\n', 1)[-1]
                if line.endswith('$ '):
                    break
                buffer = buffer[-131072:]
                if time.monotonic() - last_nudge > 5:
                    sock.sendall(b'\n')
                    last_nudge = time.monotonic()
            else:
                raise TimeoutError('Ubuntu autologin timed out: ' + bytes(buffer[-1500:]).decode('utf-8', 'replace'))
            token = uuid.uuid4().hex
            # The foreground wrapper's INT trap cancels the GNU-timeout process
            # group, including grandchildren. ONLCR is disabled for faithful bytes.
            script = ("printf '\\n__BEGIN_%s__\\n' " + token + '; task_cancelled=0; '
                      "trap 'task_cancelled=1; kill -TERM -- -$task_child 2>/dev/null || true; "
                      "sleep 2; kill -KILL -- -$task_child 2>/dev/null || true' INT TERM; "
                      'timeout --signal=TERM --kill-after=2s ' + str(float(timeout)) +
                      's stdbuf -oL -eL bash -c ' + shlex.quote(command) +
                      ' & task_child=$!; wait "$task_child"; task_rc=$?; '
                      'if [ "$task_cancelled" = 1 ]; then task_rc=130; fi; '
                      "printf '\\n__END_%s__:%s\\n' " + token + ' "$task_rc"')
            wire = 'stty -echo -onlcr; bash -c ' + shlex.quote(script) + '; stty echo onlcr\n'
            capture = Capture(token, max_output_bytes)

            def interrupt_and_drain():
                """After Ctrl-C, wait for child-group cleanup and the framed end."""
                sock.sendall(b'\x03')
                recovery_deadline = time.monotonic() + 4
                while time.monotonic() < recovery_deadline:
                    data = receive()
                    if data:
                        capture.feed(data)
                    if capture.exit_code is not None:
                        return True
                return False

            try:
                # Include sendall in the exception boundary: a signal can arrive
                # after some/all wire bytes reached the guest but before recv().
                sock.sendall(wire.encode())
                deadline = time.monotonic() + timeout + 4
                cancelled = False
                while time.monotonic() < deadline:
                    if cancel_event and cancel_event.is_set() and not cancelled:
                        sock.sendall(b'\x03')
                        cancelled = True
                        deadline = min(deadline, time.monotonic() + 4)
                    data = receive()
                    if data:
                        capture.feed(data)
                    if capture.exit_code is not None:
                        return capture.result(cancelled)
                # A transport deadline interrupts instead of abandoning the
                # running guest. GNU timeout remains the independent final guard.
                if interrupt_and_drain():
                    return capture.result(cancelled=True)
                raise TimeoutError('VM command transport did not recover after cancellation; '
                                   'the guest timeout still applies. Inspect ' + state['console_log'])
            except BaseException as error:
                # Production agent SIGTERM raises KeyboardInterrupt. It must
                # cancel/drain the guest before the socket context is closed.
                # Preserve the original exception even if cleanup itself fails.
                cleanup_error = None
                try:
                    if capture.exit_code is None:
                        interrupt_and_drain()
                except BaseException as recovery_error:
                    cleanup_error = str(recovery_error)
                error.vm_result = {**capture.result(cancelled=True),
                                   'console_log': state['console_log'],
                                   'interrupted': True, 'recovery_complete': capture.exit_code is not None}
                if cleanup_error:
                    error.vm_result['cleanup_error'] = cleanup_error
                raise


def shutdown(state, process=None, timeout=30, force=False):
    """Confirm QEMU process exit; accepting ACPI is not proof of a shutdown."""
    if process and process.poll() is not None:
        return
    if not process and not process_running(state):
        return
    try:
        qmp(state['qmp'], 'system_powerdown')
    except (OSError, EOFError, ValueError, RuntimeError):
        if (process and process.poll() is not None) or (not process and not process_running(state)):
            return
        if not force:
            raise
    deadline = time.monotonic() + timeout
    if process:
        try:
            process.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            pass
    else:
        while time.monotonic() < deadline:
            if not process_running(state):
                return
            time.sleep(0.2)
    if force:
        for sig, grace in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
            if process_running(state):
                os.kill(state['qemu_pid'], sig)
            until = time.monotonic() + grace
            while time.monotonic() < until:
                if process:
                    process.poll()
                if not process_running(state):
                    return
                time.sleep(0.1)
    raise TimeoutError('Ubuntu did not power off within ' + str(timeout) +
                       ' seconds after ACPI system_powerdown; the VM is still running. Inspect ' +
                       state['console_log'])


def export(state, guest_path, destination):
    """Stream a guest-created tar.gz in bounded chunks; no host folders are mounted."""
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    guest_archive = f'/tmp/study-export-{token}.tar.gz'
    parent, leaf = os.path.split(guest_path.rstrip('/'))
    if not leaf or not parent.startswith('/'):
        raise RuntimeError('Export needs an absolute guest directory path other than /.')
    command = ('tar -czf ' + shlex.quote(guest_archive) + ' -C ' + shlex.quote(parent) +
               ' -- ' + shlex.quote(leaf) + '; task_rc=$?; if [ "$task_rc" != 0 ]; then exit "$task_rc"; fi; ' +
               'sha256sum ' + shlex.quote(guest_archive) + '; stat -c %s ' + shlex.quote(guest_archive))
    receipt = execute(state, command, 300, 4096)
    if receipt['exit_code'] or receipt['truncated']:
        raise RuntimeError('Guest archive creation failed: ' + receipt['output'])
    lines = receipt['output'].splitlines()
    expected, size = lines[-2].split()[0], int(lines[-1])
    temporary = destination.with_suffix(destination.suffix + '.part')
    digest = hashlib.sha256()
    try:
        with temporary.open('wb') as stream:
            for offset in range(0, size, 49152):
                command = ('dd if=' + shlex.quote(guest_archive) +
                           f' bs=49152 skip={offset // 49152} count=1 status=none | base64 -w0')
                chunk = execute(state, command, 30, 65536)
                if chunk['exit_code'] or chunk['truncated']:
                    raise RuntimeError('Guest archive chunk transfer failed.')
                data = base64.b64decode(chunk['output'], validate=True)
                stream.write(data)
                digest.update(data)
        if temporary.stat().st_size != size or digest.hexdigest() != expected:
            raise RuntimeError('Archive export size or SHA256 differs from the guest receipt.')
        temporary.chmod(0o600)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
        execute(state, 'rm -f -- ' + shlex.quote(guest_archive), 30, 4096)
    result = {'name': state['name'], 'guest_path': guest_path, 'destination': str(destination),
              'bytes': size, 'sha256': expected, 'exported_epoch': time.time()}
    destination.with_suffix(destination.suffix + '.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def clear_sockets(runtime):
    for name in ('qmp.sock', 'console.sock'):
        path = runtime / name
        if path.exists():
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    path.unlink()
                else:
                    raise RuntimeError('An existing VM is listening on ' + str(path))


def guest_checks(cpus, disk_gb=None):
    resize = ''
    if disk_gb is not None:
        resize = ("test \"$(sudo blockdev --getsize64 /dev/vda)\" = " + str(disk_gb * 1024**3) + "; "
                  "task_root_device=$(findmnt -n -o SOURCE /); "
                  "task_root_partition=$(printf '%s' \"$task_root_device\" | sed 's#^/dev/vda##'); "
                  "case \"$task_root_partition\" in ''|*[!0-9]*) echo 'Unexpected root disk layout'; exit 1;; esac; "
                  "task_grow_rc=0; sudo growpart /dev/vda \"$task_root_partition\" || task_grow_rc=$?; "
                  "test \"$task_grow_rc\" -le 1; sudo resize2fs \"$task_root_device\"; ")
    return ("set -eu; sudo cloud-init status --wait --long; "
            "test \"$(id -un)\" = agent; . /etc/os-release; test \"$ID:$VERSION_ID\" = ubuntu:24.04; "
            "python3 --version; git --version; task_venv_dir=$(mktemp -d); "
            "trap 'rm -rf \"$task_venv_dir\"' EXIT; python3 -m venv \"$task_venv_dir/venv\"; "
            "\"$task_venv_dir/venv/bin/python\" -c 'import sys; print(sys.executable)'; "
            "test \"$(getconf _NPROCESSORS_ONLN)\" = " + str(cpus) + "; "
            "test -b /dev/vda; " + resize + "uname -srm; id; getconf _NPROCESSORS_ONLN; "
            "awk '/MemTotal/ {print}' /proc/meminfo; lsblk -b -o NAME,SIZE,TYPE,MOUNTPOINTS; df -h /; "
            "printf 'Hello from inside Ubuntu!\\n'; "
            "test ! -e /global/project; printf 'Host project directory is not mounted\\n'")


def image_environment():
    env = os.environ.copy()
    env.pop('LD_PRELOAD', None)
    env['LD_LIBRARY_PATH'] = str(ROOT / 'usr/lib64')
    env['QEMU_MODULE_DIR'] = str(ROOT / 'usr/lib64/qemu-kvm')
    return env


def image_tool(*arguments):
    command = [str(DATA / 'qemu-img-root/usr/bin/qemu-img'), *map(str, arguments)]
    return subprocess.check_output(command, env=image_environment(), text=True)


def create_overlay(backing, disk, disk_gb):
    if disk.exists():
        raise RuntimeError('Refusing to overwrite an existing VM disk: ' + str(disk))
    image_tool('create', '-q', '-f', 'qcow2', '-F', 'qcow2', '-b',
               str(backing.resolve()), str(disk), str(disk_gb) + 'G')
    disk.chmod(0o600)


def freeze_baseline(state, disk, baseline, disk_gb):
    """Only called after QEMU exit, before any project-specific command."""
    if process_running(state):
        raise RuntimeError('Refusing to freeze a baseline while QEMU is running.')
    if baseline.exists():
        raise RuntimeError('Refusing to replace an existing immutable baseline.')
    disk.replace(baseline)
    baseline.chmod(0o400)
    digest = hashlib.sha256()
    with baseline.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    record = {'name': state['name'], 'path': str(baseline), 'sha256': digest.hexdigest(),
              'created_epoch': time.time(), 'disk_gb': disk_gb,
              'image_info': json.loads(image_tool('info', '--output=json', str(baseline))),
              'scope': 'Provisioned Ubuntu only; no repository assessment has run.'}
    destination = DATA / (state['name'] + '.baseline.json')
    destination.write_text(json.dumps(record, indent=2) + '\n')
    destination.chmod(0o600)
    create_overlay(baseline, disk, disk_gb)
    return record


def serve(args):
    allocated_node()
    if args.host_cpu_ids:
        selected = set(map(int, args.host_cpu_ids.split(',')))
        permitted = os.sched_getaffinity(0)
        if not selected or not selected.issubset(permitted) or len(selected) < args.cpus:
            raise RuntimeError('VM CPU affinity must fit the allocated step and guest CPU count.')
        os.sched_setaffinity(0, selected)
    disk, seed = args.disk.resolve(), args.seed.resolve()
    for path in (disk, seed, ROOT / 'usr/libexec/qemu-kvm', ROOT / 'usr/share/qemu-kvm/bios.bin'):
        if not path.is_file():
            raise RuntimeError('Required VM file is missing: ' + str(path))
    marker = DATA / (args.name + '.provisioned')
    if not marker.exists() and not args.provision:
        raise RuntimeError('This VM needs first-boot provisioning; start with --provision.')
    if args.cpus > int(os.environ.get('SLURM_CPUS_PER_TASK', args.cpus)):
        raise RuntimeError('The guest requests more CPUs than this Slurm step allocated.')
    runtime = Path(os.environ['SLURM_TMPDIR']) / 'study-vms' / args.name
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime.chmod(0o700)
    logs = PROJECT / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    state = {'name': args.name, 'job_id': os.environ['SLURM_JOB_ID'],
             'slurm_step_id': os.environ.get('SLURM_STEP_ID', os.environ.get('SLURM_STEPID')), 'hostname': socket.gethostname(),
             'runtime': str(runtime), 'serial': str(runtime / 'console.sock'),
             'qmp': str(runtime / 'qmp.sock'), 'disk': str(disk), 'seed': str(seed),
             'memory_mb': args.memory_mb, 'vcpus': args.cpus, 'disk_gb': args.disk_gb,
             'network_mode': args.network, 'baseline': str(args.baseline.resolve()), 'host_shared_folders': [],
             'console_log': str(logs / ('agent-vm-' + args.name + '-' +
                              args.generation + '-console.log')),
             'qemu_log': str(logs / ('agent-vm-' + args.name + '-qemu.log')),
             'started_epoch': time.time(), 'phase': 'starting', 'ready': False,
             'generation': args.generation}
    identity = process_identity(os.getpid())
    state.update(controller_pid=os.getpid(),
                 controller_start_ticks=identity['start_ticks'] if identity else None)
    state_path = PROJECT / ('results/agent_vm_' + args.name + '_state.json')
    if state_path.exists():
        previous = json.loads(state_path.read_text())
        for key in ('expires_epoch', 'generation', 'reset_receipt', 'baseline_sha256', 'host_cpu_ids'):
            if key in previous:
                state[key] = previous[key]
    env = image_environment()
    process = None

    def interrupted(*_):
        raise InterruptedError('VM controller received a stop signal.')

    with (runtime / 'serve.lock').open('a') as lock, Path(state['qemu_log']).open('a') as log:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('A controller is already serving this named VM.')
        clear_sockets(runtime)
        (runtime / 'stop.requested').unlink(missing_ok=True)
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGINT, interrupted)
        try:
            for provisioning in ([True, False] if args.provision and not marker.exists() else [False]):
                if (runtime / 'stop.requested').exists():
                    raise InterruptedError('VM stop was requested.')
                clear_sockets(runtime)
                state.update(phase='provisioning' if provisioning else 'booting', ready=False,
                             network='outbound enabled for provisioning' if provisioning else
                                     ('user network; outbound enabled' if args.network == 'outbound' else
                                      'isolated user network; outbound blocked'))
                command = [str(ROOT / 'usr/libexec/qemu-kvm'), '-name', 'study-' + args.name,
                           '-machine', 'pc,accel=kvm', '-cpu', 'host', '-m', str(args.memory_mb),
                           '-smp', str(args.cpus), '-nodefaults', '-display', 'none', '-vga', 'none',
                           '-monitor', 'none', '-no-reboot', '-boot', 'c',
                           '-drive', 'file=' + str(disk).replace(',', ',,') + ',format=qcow2,if=virtio',
                           '-drive', 'file=' + str(seed).replace(',', ',,') + ',format=raw,if=virtio,readonly=on',
                           '-netdev', 'user,id=net0,restrict=' + ('off' if provisioning or args.network == 'outbound' else 'on') + ',ipv6=off',
                           '-device', 'virtio-net-pci,netdev=net0,id=nic0,romfile=',
                           '-chardev', 'socket,id=console,path=' + state['serial'] + ',server=on,wait=off',
                           '-serial', 'chardev:console', '-qmp', 'unix:' + state['qmp'] + ',server=on,wait=off',
                           '-L', str(ROOT / 'usr/share/qemu-kvm')]
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env)
                state['qemu_pid'] = process.pid
                identity = process_identity(process.pid)
                state['qemu_start_ticks'] = identity['start_ticks'] if identity else None
                save(state)
                deadline = time.monotonic() + 10
                while not (Path(state['serial']).exists() and Path(state['qmp']).exists()):
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError('QEMU did not start; inspect ' + state['qemu_log'])
                    time.sleep(0.1)
                for path in (state['serial'], state['qmp']):
                    Path(path).chmod(0o600)
                state['kvm'] = qmp(state['qmp'], 'query-kvm')
                if not state['kvm'].get('enabled'):
                    raise RuntimeError('The guest is not running with KVM enabled.')
                proof = execute(state, guest_checks(args.cpus, args.disk_gb), timeout=900 if provisioning else 180)
                if (runtime / 'stop.requested').exists():
                    raise InterruptedError('VM stop was requested during boot.')
                if proof['exit_code']:
                    raise RuntimeError('Guest checks failed: ' + json.dumps(proof))
                if provisioning:
                    state['provision_proof'] = proof
                    shutdown(state, process)
                    baseline_record = freeze_baseline(state, disk, args.baseline.resolve(), args.disk_gb)
                    state['baseline_sha256'] = baseline_record['sha256']
                    marker.write_text(json.dumps({'disk': str(disk), 'provisioned_epoch': time.time()}) + '\n')
                    marker.chmod(0o600)
                else:
                    state.update(proof=proof, ready=True, phase='ready')
                    save(state)
                    print(json.dumps(state, indent=2), flush=True)
                    process.wait()
        except InterruptedError:
            state.update(ready=False, phase='stopped')
        except BaseException as error:
            state.update(ready=False, phase='error', error=str(error))
            raise
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            if process and process.poll() is None:
                try:
                    shutdown(state, process)
                except Exception as error:
                    state.update(phase='error', shutdown_error=str(error))
                    print(str(error), flush=True)
            state['ready'] = False
            if process is None or process.poll() is not None:
                state.update(phase='stopped' if state['phase'] != 'error' else 'error', stopped_epoch=time.time())
            save(state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    start = sub.add_parser('serve')
    start.add_argument('--cpus', type=int, default=2)
    start.add_argument('--memory-mb', type=int, default=8192)
    start.add_argument('--disk-gb', type=int, default=40)
    start.add_argument('--network', choices=('outbound', 'isolated'), default='outbound')
    start.add_argument('--baseline', type=Path, required=True)
    start.add_argument('--host-cpu-ids', help='Comma-separated permitted physical CPU IDs.')
    start.add_argument('--generation', required=True)
    start.add_argument('--disk', type=Path, required=True)
    start.add_argument('--seed', type=Path, required=True)
    start.add_argument('--provision', action='store_true')
    run = sub.add_parser('exec')
    run.add_argument('command')
    run.add_argument('--timeout', type=float, default=120)
    run.add_argument('--max-output-bytes', type=int, default=1048576)
    run.add_argument('--json', action='store_true')
    sub.add_parser('status')
    archive = sub.add_parser('export')
    archive.add_argument('--path', default='/home/agent/workspace')
    archive.add_argument('--destination', type=Path, required=True)
    stop = sub.add_parser('stop')
    stop.add_argument('--force', action='store_true', help='Escalate only the identified QEMU process.')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', args.name):
        parser.error('name must match [a-z][a-z0-9-]{0,31}')
    os.umask(0o077)
    if args.action == 'serve':
        if args.cpus < 1 or args.memory_mb < 512:
            parser.error('serve needs at least 1 CPU and 512 MB memory')
        serve(args)
        return
    state = json.loads((PROJECT / ('results/agent_vm_' + args.name + '_state.json')).read_text())
    allocated_node(state)
    if args.action == 'status':
        print(json.dumps(status(state), indent=2))
    elif args.action == 'stop':
        Path(state['runtime'], 'stop.requested').touch(mode=0o600)
        if process_running(state):
            shutdown(state, force=args.force)
        state.update(ready=False, phase='stopped', stopped_epoch=time.time())
        save(state)
        print(json.dumps({'name': args.name, 'status': 'stopped', 'confirmed_process_exit': True}))
    elif args.action == 'export':
        if not status(state)['ready']:
            raise RuntimeError('VM is not ready for archive export.')
        print(json.dumps(export(state, args.path, args.destination)))
    else:
        if args.timeout < 1:
            parser.error('timeout must be positive')
        if not status(state)['ready']:
            raise RuntimeError('VM is not ready; inspect its state and console log.')
        result = execute(state, args.command, args.timeout, args.max_output_bytes)
        if args.json:
            print(json.dumps(result))
        else:
            print(result['output'], end='')
        raise SystemExit(0 if args.json else result['exit_code'])


if __name__ == '__main__':
    main()
