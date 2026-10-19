"""One persistent Ubuntu disk and one terminal agent per assigned lab account."""
import codecs
import fcntl
import json
import os
from pathlib import Path
import pty
import struct
import subprocess
import sys
import termios
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = ('owner', 'lab-member-1', 'lab-member-2')
PYTHON = Path('/global/scratch/researchuser/study-agent-venv/bin/python')
IDLE_SECONDS = 15 * 60


class VMError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class Session:
    def __init__(self, user):
        self.user, self.name = user, 'web-' + user
        self.folder = ROOT/'results'/'web-agents'/user
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.folder.chmod(0o700)
        self.state_path = ROOT/'results'/f'agent_vm_{self.name}_state.json'
        self.activity = self.folder/'activity.json'
        self.condition = threading.Condition(threading.RLock())
        self.poll_slot = threading.BoundedSemaphore(2)
        self.phase, self.message = 'stopped', 'Your files are saved when the VM stops.'
        self.process, self.master = None, None
        self.output, self.offset, self.generation = '', 0, uuid.uuid4().hex
        self.last_input, self.cancel = time.time(), threading.Event()
        self.last_submission = 0
        self.boot_done = threading.Event()
        self.boot_done.set()

    def state(self):
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}

    def running_vm(self):
        state = self.state()
        if not state:
            return False
        import ubuntu_vm
        return ubuntu_vm.is_alive(state)

    def idle(self, now):
        try:
            activity = json.loads(self.activity.read_text())
        except (OSError, ValueError):
            activity = {}
        if self.process and self.process.poll() is None and activity.get('busy', True):
            return False
        return now - max(self.last_input, activity.get('since', 0)) >= IDLE_SECONDS

    def set_phase(self, phase, message):
        with self.condition:
            self.phase, self.message = phase, message
            self.condition.notify_all()

    def snapshot(self, offset=0, generation=''):
        with self.condition:
            state = self.state()
            try:
                agent = json.loads(self.activity.read_text())
            except (OSError, ValueError):
                agent = {}
            if self.last_submission >= agent.get('since', 0):
                agent['awaiting_input'] = False
            reset = generation != self.generation or offset < self.offset - len(self.output) or offset > self.offset
            start = 0 if reset else max(0, offset - (self.offset - len(self.output)))
            return dict(phase=self.phase, message=self.message, output=self.output[start:],
                        offset=self.offset, generation=self.generation, reset=reset, agent=agent,
                        cpus=state.get('vcpus', 2),
                        memory_gb=state.get('memory_mb', 8 * 1024) / 1024,
                        disk_gb=state.get('disk_gb', 40), idle_minutes=15)


class VMManager:
    def __init__(self, app, port):
        self.app, self.port = app, port
        self.sessions = {user: Session(user) for user in ACCOUNTS}
        self.closing = threading.Event()
        for item in self.sessions.values():
            if item.running_vm():
                item.set_phase('ready', 'VM is running. Start the agent to reconnect.')
        threading.Thread(target=self.monitor, daemon=True).start()

    def get(self, user):
        if user not in self.sessions:
            raise VMError(403, 'VM access is assigned to the three existing lab accounts.')
        return self.sessions[user]

    def poll(self, user, offset, generation):
        item = self.get(user)
        if not item.poll_slot.acquire(blocking=False):
            raise VMError(429, 'Too many open terminals. Close another tab and retry.')
        try:
            with item.condition:
                if generation == item.generation and offset == item.offset and item.phase == 'running':
                    item.condition.wait(timeout=8)
                return item.snapshot(offset, generation)
        finally:
            item.poll_slot.release()

    def start(self, user, token):
        item = self.get(user)
        with item.condition:
            if item.phase in ('starting', 'running', 'stopping'):
                return item.snapshot(item.offset, item.generation)
            item.cancel.clear()
            item.boot_done.clear()
            item.last_input = time.time()
            keyfile = item.folder/'api.key'
            fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as stream:
                stream.write(token)
            item.set_phase('starting', 'Starting Ubuntu and your agent. First boot takes a little longer.')
            threading.Thread(target=self.boot, args=(item, keyfile), daemon=True).start()
            return item.snapshot(item.offset, item.generation)

    def boot(self, item, keyfile):
        try:
            if not item.running_vm():
                subprocess.run([sys.executable, str(ROOT/'scripts/vm_manager.py'), 'start', item.name,
                                '--job', os.environ['SLURM_JOB_ID'], '--cpus', '2', '--memory-gb', '8',
                                '--hours', '24'], capture_output=True, text=True, check=True, timeout=45)
            deadline = time.monotonic() + 960
            while not item.state().get('ready'):
                if item.cancel.wait(1):
                    return
                if time.monotonic() > deadline or item.state().get('phase') == 'error':
                    raise RuntimeError('VM boot did not complete')
            with item.condition:
                if item.cancel.is_set():
                    return
                item.output, item.offset, item.generation = '', 0, uuid.uuid4().hex
                item.activity.write_text(json.dumps({'busy': False, 'since': time.time()}))
                master, slave = pty.openpty()
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 28, 100, 0, 0))
                env = {**os.environ, 'TERM': 'xterm-256color', 'PYTHONUNBUFFERED': '1',
                       'OSS4SG_WEB_AGENT': '1', 'OSS4SG_AGENT_ACTIVITY': str(item.activity),
                       'OSS4SG_AGENT_KEY_FILE': str(keyfile), 'OSS4SG_API_BASE_URL': f'http://127.0.0.1:{self.port}/v1'}
                transcript = item.folder/(time.strftime('%Y%m%dT%H%M%S') + '-' + item.generation[:8])
                try:
                    item.process = subprocess.Popen([str(PYTHON), str(ROOT/'scripts/mini_agent.py'),
                        item.name, '--chat', '--output', str(transcript.with_suffix('.json'))],
                        stdin=slave, stdout=slave, stderr=slave, env=env, cwd=ROOT,
                        start_new_session=True)
                except Exception:
                    os.close(master)
                    raise
                finally:
                    os.close(slave)
                item.master = master
                os.set_blocking(master, False)
                item.set_phase('running', 'Loading the agent. Type your task at the You> prompt.')
                threading.Thread(target=self.read_terminal, args=(item, transcript), daemon=True).start()
            self.app.event('vm_started', item.user, 'server')
        except Exception as exc:
            with (item.folder/'errors.log').open('a') as log:
                log.write(f'{time.time()} {type(exc).__name__}: {exc}\n')
            item.set_phase('error', 'Could not start the agent. Stop the VM, then try Start again.')

        finally:
            item.boot_done.set()

    def read_terminal(self, item, transcript):
        import select
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        master, process = item.master, item.process
        try:
            with transcript.with_suffix('.terminal.log').open('wb') as log:
                while True:
                    if not select.select([master], [], [], 0.5)[0]:
                        if process.poll() is not None:
                            break
                        continue
                    try:
                        data = os.read(master, 16384)
                    except OSError:
                        break
                    if not data:
                        break
                    log.write(data)
                    log.flush()
                    text = decoder.decode(data)
                    with item.condition:
                        item.output = (item.output + text)[-262144:]
                        if 'You>' in text:
                            item.message = 'Ready — type a task at You>.'
                        item.offset += len(text)
                        item.condition.notify_all()
        finally:
            process.wait()
            with item.condition:
                os.close(master)
                item.master = None
                if item.phase == 'running':
                    item.set_phase('ready', 'Agent session ended. Start to open a fresh conversation; files are kept.')

    def action(self, user, action, payload, token):
        item = self.get(user)
        if not isinstance(payload, dict):
            raise VMError(400, 'Provide a JSON object.')
        if action == 'start':
            return self.start(user, token)
        if action == 'stop':
            self.stop(item)
            return item.snapshot(item.offset, item.generation)
        with item.condition:
            if item.phase != 'running' or item.master is None:
                raise VMError(409, 'Start your agent first.')
            if action in ('input', 'message'):
                if action == 'message':
                    agent = item.snapshot()['agent']
                    if not agent.get('awaiting_input'):
                        raise VMError(409, 'The agent is busy. Wait for its answer or interrupt it.')
                    text = payload.get('text')
                    if not isinstance(text, str) or not text.strip():
                        raise VMError(400, 'Enter a message.')
                    data = 'OSS4SG_MESSAGE:' + json.dumps(text, ensure_ascii=False) + '\n'
                else:
                    data = payload.get('data')
                if not isinstance(data, str) or not 0 < len(data.encode()) <= 16384:
                    raise VMError(400, 'Terminal input must be between 1 and 16,384 bytes.')
                import select
                remaining = data.encode()
                while remaining:
                    if not select.select([], [item.master], [], 2)[1]:
                        raise VMError(409, 'Terminal input stalled. Restart the agent before retrying.')
                    remaining = remaining[os.write(item.master, remaining[:4096]):]
                item.last_input = time.time()
                if action == 'message':
                    item.last_submission = item.last_input
            elif action == 'resize':
                rows, cols = payload.get('rows'), payload.get('cols')
                if type(rows) is not int or type(cols) is not int or not 4 <= rows <= 120 or not 20 <= cols <= 300:
                    raise VMError(400, 'Invalid terminal size.')
                fcntl.ioctl(item.master, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
            else:
                raise VMError(404, 'Not found.')
        return {'ok': True}

    def stop(self, item):
        with item.condition:
            if item.phase in ('stopping', 'stopped') and not item.running_vm():
                return
            if item.phase == 'stopping':
                return
            item.cancel.set()
            item.set_phase('stopping', 'Saving your files and stopping Ubuntu…')
            threading.Thread(target=self.poweroff, args=(item,), daemon=True).start()

    def poweroff(self, item):
        import ubuntu_vm
        try:
            if not item.boot_done.wait(50):
                raise TimeoutError('VM launch is still busy')
            process = item.process
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            # A start command may still be publishing its state; wait for it.
            for _ in range(50):
                if item.running_vm():
                    ubuntu_vm.shutdown(item.state())
                    for _ in range(25):
                        if item.state().get('stopped_epoch'):
                            break
                        time.sleep(0.2)
                    break
                if item.state().get('phase') not in ('starting', 'booting', 'provisioning'):
                    break
                time.sleep(1)
            item.set_phase('stopped', 'VM stopped. Your files are saved; Start resumes the same disk.')
            self.app.event('vm_stopped', item.user, 'server')
        except Exception:
            item.set_phase('error', 'Shutdown did not complete. Try Stop again.')

    def monitor(self):
        while not self.closing.wait(10):
            try:
                self.app.refresh_users()
            except (OSError, ValueError):
                pass  # Keep enforcing idle/expiry with the last valid account list.
            for item in self.sessions.values():
                with item.condition:
                    if item.phase in ('starting', 'running', 'ready', 'error'):
                        expired = time.time() >= self.app.deadline or item.user not in self.app.users or not self.app.users[item.user].get('enabled', True)
                        if expired or (item.phase != 'starting' and item.idle(time.time())):
                            self.stop(item)

    def close(self):
        self.closing.set()
        for item in self.sessions.values():
            self.stop(item)
        # stop() runs ACPI shutdown asynchronously. Wait within the supervisor's
        # 90-second grace period so allocation transitions can flush guest disks.
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            if all(item.phase not in ('starting', 'running', 'ready', 'stopping')
                   for item in self.sessions.values()):
                return
            time.sleep(.2)
        self.app.event('vm_shutdown_grace_exceeded', None, 'server')
