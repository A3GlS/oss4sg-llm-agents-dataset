"""Production adapters: guest commands stay in QEMU; model credentials stay outside."""
import base64
import io
import json
import hashlib
import os
from pathlib import Path
import shlex
import signal
import socket
import shutil
import subprocess
import tarfile
import time
import threading
from urllib.request import Request, urlopen

from .storage import atomic_json, exclusive_lock, process_receipt, process_live, read_json


def shell_python(program):
    return "python3 -c " + shlex.quote(program)


class ResearchVMs:
    def __init__(self, project, job, *, cpus=2, memory_gb=8, disk_gb=40,
                 hours=4, python="python3"):
        self.project, self.job = Path(project), str(job)
        self.cpus, self.memory_gb, self.disk_gb = cpus, memory_gb, disk_gb
        self.hours, self.python = hours, python

    def command(self, *arguments, timeout=960):
        result = subprocess.run([self.python, str(self.project / "scripts/vm_manager.py"),
                                 *map(str, arguments)], capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError("VM controller failed: " + result.stderr[-3000:] + result.stdout[-1000:])
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            # JSON remains strict. Never treat a partial JSON result as readiness.
            raise RuntimeError("VM controller returned invalid JSON: " + result.stdout[-1000:]) from None

    def state(self, name):
        path = self.project / "results" / f"agent_vm_{name}_state.json"
        return json.loads(path.read_text()) if path.exists() else None

    def lease(self, name):
        return exclusive_lock(self.project / 'results/assessment-vm-locks' / (name + '.lock'))

    def log_offsets(self, name):
        state = self.state(name) or {}
        result = {}
        for key in ('console_log', 'qemu_log'):
            if state.get(key):
                path = Path(state[key])
                result[key] = {'path': str(path), 'offset': path.stat().st_size if path.exists() else 0}
        return result

    def capture_logs(self, name, offsets, destination):
        receipts = {}
        for key, entry in offsets.items():
            path = Path(entry['path'])
            end = path.stat().st_size
            if end < entry['offset']:
                raise RuntimeError('VM log was truncated during this attempt: ' + str(path))
            output = Path(destination) / (key + '.raw')
            digest = hashlib.sha256()
            remaining = end - entry['offset']
            with path.open('rb') as source, output.open('xb') as target:
                source.seek(entry['offset'])
                while remaining:
                    block = source.read(min(1024 * 1024, remaining))
                    if not block:
                        raise RuntimeError('VM log disappeared while preserving attempt evidence.')
                    target.write(block)
                    digest.update(block)
                    remaining -= len(block)
                target.flush()
                os.fsync(target.fileno())
            receipts[key] = {'source_path': str(path), 'start_offset': entry['offset'],
                             'end_offset': end, 'saved_path': str(output),
                             'bytes': end - entry['offset'], 'sha256': digest.hexdigest()}
        return receipts

    def prepare(self, name):
        state = self.state(name)
        if state:
            status = self.command("status", name, timeout=180)
            if status.get("active") or status.get("live_status") in ("running", "paused") or state.get('baseline') or state.get('generation'):
                return self.reset(name)
        return self.command("start", name, "--job", self.job, "--cpus", self.cpus,
                            "--memory-gb", self.memory_gb, "--disk-gb", self.disk_gb,
                            "--network", "outbound", "--hours", self.hours,
                            "--wait-ready", "--wait-timeout", 900)

    def execute(self, name, command, timeout=120):
        # The batch controller and VMs share a Slurm allocation, so avoid a Slurm
        # step for every tool call. This checks job/node ownership before use.
        if os.environ.get("SLURM_JOB_ID"):
            import ubuntu_vm
            state = self.state(name)
            ubuntu_vm.allocated_node(state)
            return ubuntu_vm.execute(state, command, timeout=timeout)
        return self.command("exec", name, command, "--timeout", timeout, "--json",
                            timeout=timeout + 90)

    def reset(self, name):
        result = self.command("reset", name, "--job", self.job, "--cpus", self.cpus,
                              "--memory-gb", self.memory_gb, "--disk-gb", self.disk_gb,
                              "--network", "outbound", "--hours", self.hours,
                              "--wait-ready", "--wait-timeout", 300, timeout=420)
        return {**result, **result.get('reset_receipt', {})}

    def stop(self, name, *, force=False):
        return self.command("stop", name, *(["--force"] if force else []), timeout=120)

    def require_allocation_time(self, minimum):
        import vm_manager
        _, _, remaining = vm_manager.allocation(self.job)
        if remaining < minimum:
            raise RuntimeError('Allocation lacks the full remaining stage budget; do not shorten limits.')
        return remaining

    def require_vm_capacity(self, count):
        """Reject an undersized allocation before creating any pool guest."""
        import vm_manager
        cpus, memory_mb, _ = vm_manager.allocation(self.job)
        required_cpus = count * self.cpus + vm_manager.CPU_RESERVE
        required_memory = count * (self.memory_gb * 1024 + 1024) + vm_manager.MEMORY_RESERVE_MB
        if cpus < required_cpus or memory_mb < required_memory:
            raise RuntimeError(f'VM pool requires at least {required_cpus} allocation CPUs and '
                               f'{required_memory} MiB with current VM reserves; no guests created.')

    def model_cleanup_gate(self, attempt):
        """Require known terminal outcomes before discarding a study VM."""
        key = Path(os.environ['OSS4SG_AGENT_KEY_FILE']).read_text().strip()
        jobs = []
        indexes = [Path(attempt)/'agent/events.jsonl',
                   *Path(attempt).glob('voting/reviewer-*/events.jsonl')]
        for index in indexes:
            if not index.exists():
                continue
            events = [json.loads((index.parent/json.loads(line)['path']).read_text())
                      for line in index.read_text().splitlines()]
            requests = [e for e in events if e['kind'] == 'model-request']
            outcomes = [e for e in events if e['kind'] in ('model-response', 'model-error')]
            if len(requests) != len(outcomes):
                raise RuntimeError('A model request outcome is unconfirmed; retain the VM and evidence.')
            for event in outcomes:
                job = (event['data']['response'].get('gateway_request_id')
                       if event['kind'] == 'model-response'
                       else event['data'].get('gateway_request_id'))
                if not job:
                    raise RuntimeError('A model outcome lacks its gateway job identity.')
                request = Request('http://127.0.0.1:8080/api/jobs/'+job,
                                  headers={'Authorization': 'Bearer '+key})
                # Cancellation acknowledgement can precede backend termination.
                deadline = time.monotonic() + 15
                while True:
                    with urlopen(request, timeout=10) as response:
                        state = json.load(response)['state']
                    if state in ('completed', 'failed', 'cancelled', 'interrupted'):
                        break
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Gateway job remains nonterminal; retain the VM.')
                    time.sleep(.5)
                jobs.append({'id': job, 'state': state})
        receipt = {'safe_for_vm_cleanup': True, 'jobs': jobs}
        atomic_json(Path(attempt)/'model-cleanup-gate.json', receipt)
        return receipt

    def delete(self, name, destination):
        """Remove only this stopped VM's disks, runtime and registration."""
        import ubuntu_vm
        import vm_manager
        state = self.state(name)
        ubuntu_vm.allocated_node(state)
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=True)
        atomic_json(destination/'state-before-delete.json', state)
        # Deletion is called only after agent/model ownership is settled. Allow
        # verified QEMU termination when the disposable guest ignores ACPI.
        stopped = self.stop(name, force=True)
        observed = ubuntu_vm.status(state)
        deadline = time.monotonic()+15
        while observed['active'] or observed.get('controller_active') or vm_manager.launch_running(state) is not False:
            if time.monotonic() >= deadline:
                raise RuntimeError('VM/controller launch death is unconfirmed; disk deletion forbidden.')
            time.sleep(.1)
            observed = ubuntu_vm.status(state)
        data = ubuntu_vm.DATA
        if (Path(state['disk']) != data/(name+'.qcow2') or Path(state['baseline']) != data/(name+'-golden.qcow2')
                or Path(state['seed']) != data/(name+'-seed.iso')):
            raise RuntimeError('VM disk identity differs from its owned name.')
        runtime = Path(state['runtime'])
        if runtime != Path(os.environ['SLURM_TMPDIR'])/'study-vms'/name or runtime.is_symlink():
            raise RuntimeError('VM runtime path is not the current allocation owned directory.')
        logs = self.log_offsets(name)
        for entry in logs.values():
            entry['offset'] = 0
        atomic_json(destination/'retained-logs.json', self.capture_logs(name, logs, destination))
        removed = []
        paths = [data/(name+suffix) for suffix in
                 ('.qcow2', '-golden.qcow2', '.baseline.json', '.provisioned')] + [Path(state['seed'])]
        for path in paths:
            if path.parent != data or not path.name.startswith(name) or path.is_symlink():
                raise RuntimeError('Refusing to delete an unexpected VM file.')
        for path in paths:
            if path.exists():
                removed.append({'path': str(path), 'bytes': path.stat().st_size})
                path.unlink()
        if runtime.exists():
            shutil.rmtree(runtime)
        for path in (self.project/'results'/f'agent_vm_{name}_state.json',
                     self.project/'results'/f'agent_vm_{name}_launch.json'):
            path.unlink(missing_ok=True)
        receipt = {'vm': name, 'deleted': self.state(name) is None and not runtime.exists(),
                   'processes_dead': True, 'removed_files': removed, 'stop': stopped,
                   'shared_base_image_preserved': True}
        atomic_json(destination/'result.json', receipt)
        return receipt

    def live_receipt(self, name):
        state = self.state(name)
        status = self.command("status", name, timeout=180)
        qmp_state = status.get('live_status', {})
        if not (status.get('active') is True and status.get('ready') is True and
                isinstance(qmp_state, dict) and qmp_state.get('status') == 'running' and
                qmp_state.get('running') is True):
            raise RuntimeError("VM was not confirmed live at the simultaneous-ready barrier: " + name)
        if not state or str(state.get('job_id')) != self.job:
            raise RuntimeError('VM belongs to a different Slurm allocation: ' + name)
        sample = host_sample(state)
        if os.environ.get("SLURM_JOB_ID"):
            import ubuntu_vm
            ubuntu_vm.allocated_node(state)
            pid = state.get("qemu_pid")
            os.kill(pid, 0)
            sample["observed_cpu_affinity"] = sorted(os.sched_getaffinity(pid))
        return {"state": state, "observed_status": status, "host_sample": sample}

    def archive(self, name, destination):
        self.model_cleanup_gate(Path(destination).parent)
        return self.command("export", name, "--path", "/home/agent/workspace",
                            "--destination", str(destination), timeout=900)

    def recover_attempt(self, name, attempt):
        """Retain a crashed controller's remaining guest evidence before reset."""
        attempt = Path(attempt)
        recovery = attempt / ('recovery-' + str(time.time_ns()))
        recovery.mkdir(mode=0o700, parents=True)
        state = self.state(name)
        if not state:
            raise RuntimeError('Cannot locate the old VM state to preserve its disk evidence.')
        old_offsets = attempt / 'vm-log-offsets.json'
        offsets = json.loads(old_offsets.read_text()) if old_offsets.exists() else {
            key: {**value, 'offset': 0} for key, value in self.log_offsets(name).items()}
        atomic_json(recovery / 'vm-logs.json', self.capture_logs(name, offsets, recovery))
        status = self.command('status', name, timeout=180)
        if status.get('active'):
            archive = self.archive(name, recovery / 'guest-workspace.tar.gz')
            atomic_json(recovery / 'archive.json', archive)
            return {'archive_saved': True, 'recovery_dir': str(recovery), 'kind': 'guest_workspace'}
        stopped = self.stop(name)
        atomic_json(recovery / 'stopped.json', stopped)
        disk = Path(state['disk'])
        if not disk.is_file():
            raise RuntimeError('Old VM working disk is missing; evidence recovery cannot be claimed.')
        target = recovery / 'retained-overlay.qcow2'
        shutil.copyfile(disk, target)
        digest = hashlib.sha256()
        with target.open('rb') as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(block)
        atomic_json(recovery / 'retained-disk.json', {'state': state, 'source': str(disk),
                    'saved': str(target), 'bytes': target.stat().st_size, 'sha256': digest.hexdigest(),
                    'note': 'This qcow2 requires its referenced immutable backing image; paths are retained in state.'})
        return {'archive_saved': True, 'recovery_dir': str(recovery), 'kind': 'retained_qcow2'}

    def resources(self, name, directory):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            for path in sorted(Path(directory).rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix not in (".pyc",):
                    archive.add(path, arcname=str(path.relative_to(directory)), recursive=False)
            archive.add(Path(__file__).parent / 'source_reader.py', arcname='read_source.py', recursive=False)
            archive.add(Path(__file__).parent / 'behavior.py', arcname='source_behavior.py', recursive=False)
        contents = stream.getvalue()
        if len(contents) > 10 * 1024 * 1024:
            raise ValueError("Assessment resources exceed the 10 MiB bundle limit.")
        upload = "/home/agent/workspace/.assessment-resources.tar.gz"
        self.checked(name, shell_python(f"from pathlib import Path; Path({upload!r}).write_bytes(b'')"))
        # Keep each console command below the terminal canonical line limit.
        for offset in range(0, len(contents), 1024):
            chunk = base64.b64encode(contents[offset:offset + 1024]).decode()
            self.checked(name, shell_python("import base64; " +
                         f"open({upload!r},'ab').write(base64.b64decode({chunk!r}))"))
        # The bundle comes from trusted operator-controlled resources, never the
        # repository. Python's data filter refuses unsafe archive paths/links.
        program = ("import tarfile, hashlib; from pathlib import Path; "
                   f"assert hashlib.sha256(Path({upload!r}).read_bytes()).hexdigest() == {hashlib.sha256(contents).hexdigest()!r}, 'Resource transfer checksum mismatch'; "
                   "target=Path('/home/agent/workspace/assessment-resources'); target.mkdir(); "
                   f"archive=tarfile.open({upload!r}); "
                   "archive.extractall(target, filter='data'); archive.close(); "
                   f"Path({upload!r}).unlink(); print('resources ready')")
        self.checked(name, shell_python(program))
        return {"compressed_bytes": len(contents), "guest_path": "/home/agent/workspace/assessment-resources",
                'source_reader_sha256': hashlib.sha256((Path(__file__).parent / 'source_reader.py').read_bytes()).hexdigest(),
                'source_behavior_sha256': hashlib.sha256((Path(__file__).parent / 'behavior.py').read_bytes()).hexdigest()}

    def checked(self, name, command, timeout=120):
        answer = self.execute(name, command, timeout)
        if answer.get("exit_code") != 0 or answer.get("timed_out") or answer.get("truncated"):
            raise RuntimeError("Guest operation failed or was truncated: " + str(answer)[-2000:])
        return answer["output"]

    def clean(self, name):
        program = "import json; from pathlib import Path; p=Path('/home/agent/workspace'); print(json.dumps({'entries':[x.name for x in p.iterdir()] if p.exists() else [], 'repo_exists':(p/'repo').exists(), 'assessment_exists':(p/'assessment.json').exists()}))"
        answer = json.loads(self.checked(name, shell_python(program)))
        # A baseline-health proof file from old controller versions is harmless;
        # any project, hidden state, or resource artifact violates independence.
        allowed = {"proof.txt"}
        answer["clean"] = not answer["repo_exists"] and not answer["assessment_exists"] and set(answer["entries"]) <= allowed
        return answer

    @staticmethod
    def canary_paths(task_id):
        if not isinstance(task_id, str) or len(task_id) != 32 or any(c not in '0123456789abcdef' for c in task_id):
            raise ValueError('Invalid task canary identity.')
        return [f'/home/agent/workspace/.study-project-{task_id}',
                f'/tmp/study-project-{task_id}', f'/home/agent/.cache/study-project-{task_id}',
                f'/etc/study-reset-test-{task_id}']

    def canaries(self, name, task_id):
        paths = self.canary_paths(task_id)
        tag = 'study-reset-sleeper-' + task_id
        program = """import json,subprocess,time
from pathlib import Path
paths=%r
task_id=%r
tag=%r
for path in paths:
 Path(path).parent.mkdir(parents=True,exist_ok=True)
 Path(path).write_text(task_id)
proc=subprocess.Popen(['python3','-c','import time; time.sleep(86400)',tag],stdin=subprocess.DEVNULL,
 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
began=time.monotonic()
cmdline=[]
while time.monotonic()-began < 5 and proc.poll() is None:
 try: cmdline=Path('/proc/'+str(proc.pid)+'/cmdline').read_bytes().decode().split(chr(0))
 except (OSError,UnicodeError): cmdline=[]
 if tag in cmdline: break
 time.sleep(0.05)
observed=tag in cmdline and proc.poll() is None
receipt={'task_id':task_id,'paths':paths,'all_present':all(Path(p).is_file() for p in paths),
 'tagged_process':{'pid':proc.pid,'tag':tag,'cmdline':cmdline,'alive':observed,
 'observation_seconds':time.monotonic()-began,'returncode':proc.poll()}}
if not observed and proc.poll() is None:
 proc.terminate()
 try: proc.wait(timeout=2)
 except subprocess.TimeoutExpired: proc.kill();proc.wait(timeout=2)
print(json.dumps(receipt))""" % (paths, task_id, tag)
        result = json.loads(self.checked(name, 'sudo ' + shell_python(program)))
        if not result.get('all_present'):
            raise RuntimeError('Reset independence canaries were not created.')
        if not result.get('tagged_process', {}).get('alive') or tag not in result['tagged_process']['cmdline']:
            raise RuntimeError('Tagged guest process was not observed before reset.')
        return result

    def canaries_gone(self, name, task_id):
        paths = self.canary_paths(task_id)
        program = r"""import json
from pathlib import Path
paths=%s
tag=%r
remaining_processes=[]
for path in Path('/proc').glob('[0-9]*/cmdline'):
 try:
  fields=path.read_bytes().decode().split(chr(0))
  if tag in fields: remaining_processes.append({'pid':int(path.parent.name),'cmdline':fields})
 except (OSError,UnicodeError): pass
print(json.dumps({'task_id':%r,'paths':paths,'remaining':[p for p in paths if Path(p).exists()],
 'all_absent':all(not Path(p).exists() for p in paths),'tagged_process_absent':not remaining_processes,
 'remaining_processes':remaining_processes,'process_tag':tag}))""" % (repr(paths), 'study-reset-sleeper-' + task_id, task_id)
        return json.loads(self.checked(name, shell_python(program)))

    def inventory(self, name):
        program = r"""import json,subprocess
from pathlib import Path
root=Path('/home/agent/workspace/repo')
def git(*args):
 return subprocess.check_output(['git','-C',str(root),*args])
files=git('ls-files','-z').decode('utf-8').split(chr(0))
files=[x for x in files if x]
print(json.dumps({'commit':git('rev-parse','HEAD').decode().strip(),
 'remote':git('remote','get-url','origin').decode().strip(),
 'tracked_paths':files,'tracked_file_count':len(files),
 'tracked_changes':git('status','--porcelain','--untracked-files=no').decode(),
 'submodules':git('submodule','status').decode()}))"""
        return json.loads(self.checked(name, shell_python(program)))

    def file(self, name, path, commit):
        program = ("import base64,subprocess; "
                   "data=subprocess.check_output(['git','-C','/home/agent/workspace/repo','show'," +
                   repr(commit + ":" + path) + "]); print(base64.b64encode(data).decode())")
        value = self.checked(name, shell_python(program))
        return base64.b64decode(value.strip(), validate=True).decode("utf-8")

    def form(self, name):
        program = "import base64; from pathlib import Path; p=Path('/home/agent/workspace/assessment.json'); print(base64.b64encode(p.read_bytes()).decode() if p.is_file() and p.stat().st_size<=1048576 else '')"
        value = self.checked(name, shell_python(program))
        return base64.b64decode(value.strip(), validate=True).decode("utf-8") if value.strip() else None

    def metrics(self, name):
        program = """import json,os,shutil,time
from pathlib import Path
mem={line.split(':')[0]:line.split(':')[1].strip() for line in Path('/proc/meminfo').read_text().splitlines()}
network={}
for line in Path('/proc/net/dev').read_text().splitlines()[2:]:
 name,data=line.split(':',1); values=data.split(); network[name.strip()]={'rx_bytes':int(values[0]),'tx_bytes':int(values[8])}
disk=shutil.disk_usage('/home/agent/workspace')
print(json.dumps({'epoch':time.time(),'cpus':os.cpu_count(),'memory':mem,'network':network,
 'disk':{'total_bytes':disk.total,'used_bytes':disk.used,'free_bytes':disk.free}}))"""
        return json.loads(self.checked(name, shell_python(program)))


def reaped_native_cleanup(process, receipt, spawn_attempted, live=process_live):
    """Only a known no-spawn or reaped, identified dead child permits cleanup."""
    proof = {'contract_version': 1, 'safe_for_vm_cleanup': False,
             'spawn_attempted': spawn_attempted, 'native_started': process is not None,
             'reaped_returncode': None, 'exact_pid_dead': False,
             'process_receipt': receipt, 'observed_epoch': time.time()}
    if not spawn_attempted:
        return {**proof, 'safe_for_vm_cleanup': True, 'launch_state': 'not_started',
                'reason': 'Popen was never attempted.'}
    if process is None:
        return {**proof, 'launch_state': 'spawn_ambiguous',
                'reason': 'Popen was attempted but no owned process handle was returned.'}
    try:
        code = process.poll()
        if type(code) is not int or type(process.returncode) is not int or code != process.returncode:
            return {**proof, 'launch_state': 'exit_unconfirmed',
                    'reason': 'The native child has not been positively reaped.'}
        proof['reaped_returncode'] = code
        if (not receipt or receipt.get('pid') != process.pid or
                receipt.get('host') != socket.gethostname() or not receipt.get('start_ticks')):
            return {**proof, 'launch_state': 'exit_unconfirmed',
                    'reason': 'The exact native PID-birth identity is missing or ambiguous.'}
        if live(receipt) is not False:
            return {**proof, 'launch_state': 'exit_unconfirmed',
                    'reason': 'The exact native process remains live or its death is unknown.'}
        return {**proof, 'safe_for_vm_cleanup': True, 'exact_pid_dead': True,
                'launch_state': 'exit_reaped', 'reason': 'Owned child reaped and exact PID birth absent.'}
    except BaseException as error:
        return {**proof, 'launch_state': 'exit_unconfirmed',
                'reason': 'Native process observation failed.', 'error_type': type(error).__name__}


class NativeRunner:
    def __init__(self, project, *, python, steps=50, seconds=5400,
                 command_timeout=120, max_output_tokens=8192, reasoning="low",
                 base_url="http://127.0.0.1:8080/v1", admission_dir=None, admission_slots=32,
                 survey_resource_dir=None, validation_rounds=2):
        if type(admission_slots) is not int or not 1 <= admission_slots <= 32:
            raise ValueError('Model admission slots must be an integer between one and 32.')
        self.project, self.python = Path(project), python
        self.steps, self.seconds = steps, seconds
        self.command_timeout, self.max_output_tokens = command_timeout, max_output_tokens
        self.reasoning, self.base_url = reasoning, base_url
        self.admission_dir = Path(admission_dir or self.project / 'results/assessment-admission')
        self.admission_slots = admission_slots
        self.survey_resource_dir = Path(survey_resource_dir or self.project / 'scripts/repo_assessment_resources')
        self.validation_rounds = validation_rounds
        self.native_owner_dir = self.project / 'results/assessment-native-owners'
        self._native_attempts = {}
        self._native_attempt_lock = threading.Lock()

    def _owner_path(self, name):
        if not name or '/' in name or name in ('.', '..'):
            raise ValueError('Native ownership needs a single VM name.')
        return self.native_owner_dir / (name + '.json')

    def check_vm_cleanup(self, name):
        """A retained native owner blocks even a later controller's prepare."""
        path = self._owner_path(name)
        if not path.exists():
            return {'contract_version': 1, 'safe_for_vm_cleanup': True,
                    'launch_state': 'no_previous_native_owner', 'native_started': False}
        try:
            if path.stat().st_size > 128*1024:
                raise ValueError('Oversized native ownership receipt.')
            proof = read_json(path)
            safe = (proof.get('contract_version') == 1 and proof.get('safe_for_vm_cleanup') is True)
            if safe and proof.get('spawn_attempted') is False and proof.get('launch_state') == 'not_started':
                return proof
            receipt = proof.get('process_receipt')
            if (safe and proof.get('launch_state') == 'exit_reaped' and
                    type(proof.get('reaped_returncode')) is int and receipt and
                    receipt.get('host') == socket.gethostname() and receipt.get('start_ticks') and
                    process_live(receipt) is False):
                return proof
            return {**proof, 'safe_for_vm_cleanup': False,
                    'reason': 'Previous native ownership is live or lacks positive reaped/dead proof.'}
        except BaseException as error:
            return {'contract_version': 1, 'safe_for_vm_cleanup': False,
                    'launch_state': 'owner_unobservable', 'reason': 'Previous native owner receipt is unobservable.',
                    'error_type': type(error).__name__}

    def _publish_native(self, state, proof):
        saved = {**proof, 'vm': state['name'], 'attempt': state['attempt'],
                 'errors': list(state['errors']), 'credential_values_recorded': False}
        atomic_json(Path(state['attempt']) / 'agent-lifecycle.json', saved)
        atomic_json(self._owner_path(state['name']), saved)
        return saved

    def cleanup_receipt(self, attempt):
        key = str(Path(attempt).resolve())
        with self._native_attempt_lock:
            state = self._native_attempts.get(key)
        if state is None:
            return {'contract_version': 1, 'safe_for_vm_cleanup': False,
                    'launch_state': 'runner_not_observed', 'reason': 'No observed runner lifecycle for this exact attempt.'}
        proof = reaped_native_cleanup(state['process'], state['receipt'], state['spawn_attempted'], process_live)
        if state.get('receipt_persistence_failed'):
            proof.update(safe_for_vm_cleanup=False,
                         reason='Native lifecycle proof could not be durably persisted.')
        owner = read_json(self._owner_path(state['name']), {})
        if owner.get('attempt') not in (None, key):
            previous = self.check_vm_cleanup(state['name'])
            if state['spawn_attempted'] or previous.get('safe_for_vm_cleanup') is not True:
                proof.update(safe_for_vm_cleanup=False, reason='A different native attempt retains this VM.')
        if state['spawn_attempted'] and not owner:
            proof.update(safe_for_vm_cleanup=False, reason='Durable native launch ownership is missing.')
        return {**proof, 'vm': state['name'], 'attempt': key}

    def run(self, name, attempt, heartbeat):
        # The outer pipeline holds the VM lease across assessment and cleanup.
        # This additional lock prevents overlapping native launch owners.
        with exclusive_lock(self.native_owner_dir / (name + '.lock')):
            return self._run_owned(name, attempt, heartbeat)

    def _run_owned(self, name, attempt, heartbeat):
        directory = Path(attempt)
        previous = self.check_vm_cleanup(name)
        if previous.get('safe_for_vm_cleanup') is not True:
            raise RuntimeError('Previous native owner retains '+name+'; no launch or VM cleanup permitted.')
        state = {'name': name, 'attempt': str(directory.resolve()), 'process': None,
                 'receipt': None, 'spawn_attempted': False, 'errors': []}
        with self._native_attempt_lock:
            self._native_attempts[state['attempt']] = state
        command = [self.python, str(self.project / "scripts/mini_agent.py"), name,
                   "--task-file", str(directory / "task.txt"),
                   "--system-file", str(directory / "system.txt"),
                   "--run-dir", str(directory / "agent"),
                   "--identity-file", str(directory / "identity.json"),
                   "--steps", str(self.steps), "--seconds", str(self.seconds),
                   "--command-timeout", str(self.command_timeout),
                   "--max-output-tokens", str(self.max_output_tokens),
                   "--reasoning", self.reasoning, "--base-url", self.base_url,
                   "--admission-dir", str(self.admission_dir),
                   "--admission-slots", str(self.admission_slots),
                   '--review-assessment', '--survey-resource-dir', str(self.survey_resource_dir),
                   '--validation-rounds', str(self.validation_rounds),
                   "--compaction"]
        began = time.monotonic()
        original_error = None
        cleanup = None
        try:
            atomic_json(directory / 'agent-command.json', {'command': command,
                        'credential_values_recorded': False})
            with (directory / 'agent-stdout.log').open('ab', buffering=0) as stdout, \
                    (directory / 'agent-stderr.log').open('ab', buffering=0) as stderr:
                # Persist ambiguous launch intent BEFORE calling Popen. A crash
                # in the spawn/receipt gap can never look like a safe no-spawn.
                self._publish_native(state, {'contract_version': 1, 'safe_for_vm_cleanup': False,
                    'launch_state': 'spawn_pending', 'spawn_attempted': True, 'native_started': False,
                    'reaped_returncode': None, 'exact_pid_dead': False, 'process_receipt': None})
                state['spawn_attempted'] = True
                process = subprocess.Popen(command, stdout=stdout, stderr=stderr,
                                           stdin=subprocess.DEVNULL, start_new_session=True)
                state['process'] = process
                state['receipt'] = process_receipt(process.pid)
                self._publish_native(state, {'contract_version': 1, 'safe_for_vm_cleanup': False,
                    'launch_state': 'running', 'spawn_attempted': True, 'native_started': True,
                    'reaped_returncode': None, 'exact_pid_dead': False, 'process_receipt': state['receipt']})
                atomic_json(directory / 'agent-process.json', state['receipt'])
                if (not state['receipt'].get('start_ticks') or
                        state['receipt'].get('host') != socket.gethostname()):
                    raise RuntimeError('Native PID birth is missing/ambiguous; preserve guest evidence.')
                while process.poll() is None:
                    heartbeat({'agent_pid': process.pid, 'elapsed_seconds': time.monotonic()-began})
                    if time.monotonic()-began > self.seconds+60:
                        raise TimeoutError('Agent exceeded its complete wall-time budget.')
                    time.sleep(3)
        except BaseException as error:
            original_error = error
            state['errors'].append({'phase': 'native_run', 'type': type(error).__name__, 'error': str(error)})
            process = state['process']
            try:
                if process is not None and process.poll() is None:
                    receipt = state['receipt']
                    if not receipt or receipt.get('host') != socket.gethostname() or not receipt.get('start_ticks') or process_live(receipt) is not True:
                        raise RuntimeError('Native cancellation lacks an exact live PID birth; no unidentified process group signalled.')
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        if process_live(receipt) is not True:
                            raise RuntimeError('Native group identity changed/unknown before kill escalation.')
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=15)
            except BaseException as terminate_error:
                state['errors'].append({'phase': 'native_termination_unconfirmed',
                    'type': type(terminate_error).__name__, 'error': str(terminate_error)})
        finally:
            cleanup = self.cleanup_receipt(directory)
            try:
                self._publish_native(state, cleanup)
                atomic_json(directory / 'agent-process-exit.json', cleanup)
            except BaseException as receipt_error:
                cleanup = {**cleanup, 'safe_for_vm_cleanup': False,
                    'reason': 'Final native death/ownership receipt could not be persisted.',
                    'receipt_error_type': type(receipt_error).__name__}
                state['errors'].append({'phase': 'native_receipt_write', 'type': type(receipt_error).__name__})
                state['receipt_persistence_failed'] = True
        if original_error is not None:
            try:original_error.native_cleanup = cleanup
            except (AttributeError, TypeError):pass
            raise original_error
        if cleanup.get('safe_for_vm_cleanup') is not True:
            raise RuntimeError('Native exit is unconfirmed; guest retained without archive/reset.')
        return {'returncode': state['process'].returncode, 'elapsed_seconds': time.monotonic()-began,
                'result_path': str(directory / 'agent/result.json'),
                'final_path': str(directory / 'agent/final.txt'), 'native_cleanup': cleanup}


def host_sample(state):
    """Bounded process metrics avoid touching the guest console during agent actions."""
    pid = state.get("qemu_pid")
    result = {"epoch": time.time(), "qemu_pid": pid,
              "configured_vcpus": state.get("vcpus"), "configured_memory_mb": state.get("memory_mb")}
    if not pid:
        return result
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        ticks = os.sysconf("SC_CLK_TCK")
        result.update(cpu_user_seconds=int(fields[11]) / ticks,
                      cpu_system_seconds=int(fields[12]) / ticks,
                      resident_bytes=int(fields[21]) * os.sysconf("SC_PAGE_SIZE"))
        io_fields = Path(f"/proc/{pid}/io").read_text().splitlines()
        result["io"] = {key: int(value) for key, value in (line.split(":", 1) for line in io_fields)}
    except (OSError, IndexError, ValueError) as error:
        result["unavailable"] = str(error)
    return result
