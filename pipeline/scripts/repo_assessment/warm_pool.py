"""Up to thirteen owned VM slots, each handed off once before deletion and replacement."""
from contextlib import nullcontext
import threading
import time

from .storage import atomic_json


class WarmVMPool:
    def __init__(self, pipeline, size=10):
        if type(size) is not int or not 1 <= size <= 13:
            raise ValueError('Warm VM pool size must be an integer between one and thirteen.')
        self.pipeline = pipeline
        self.backend = pipeline.backend
        self.condition = threading.Condition()
        self.ready = []
        self.states = {}
        self.errors = []
        self.closed = False
        self.threads = [threading.Thread(target=self.slot,
            args=(f'{pipeline.vm_prefix}-{number + 1}',),
            name=f'vm-slot-{number + 1}') for number in range(size)]

    def start(self):
        for thread in self.threads:
            thread.start()

    def wanted(self):
        p = self.pipeline
        return not self.closed and not (
            getattr(p, 'stop_file', None) is not None and p.stop_file.exists()) and not (
            getattr(p, 'start_before_epoch', None) is not None and
            time.time() >= p.start_before_epoch)

    def acquire(self):
        with self.condition:
            while self.wanted():
                if self.ready:
                    name, clean = self.ready.pop(0)
                    self.states[name] = 'working'
                    return name, clean
                if not any(thread.is_alive() for thread in self.threads):
                    raise RuntimeError('No clean VM slot remains: ' + '; '.join(self.errors))
                self.condition.wait(.2)
        return None

    def release(self, name, deleted):
        with self.condition:
            # Unresolved guests remain owned and count against the configured slots.
            self.states[name] = 'deleted' if deleted else 'retained'
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        for thread in self.threads:
            thread.join()

    def slot(self, name):
        p, backend = self.pipeline, self.backend
        lease = backend.lease(name) if hasattr(backend, 'lease') else nullcontext()
        try:
            with lease:
                # A resumed run must never reset an unaccounted old guest.
                if backend.state(name) is not None:
                    raise RuntimeError('Existing warm-pool VM requires explicit recovery: ' + name)
                failures = 0
                while self.wanted():
                    with self.condition:
                        self.states[name] = 'starting'
                    began = time.time()
                    try:
                        proof = p.native_cleanup_gate(name)
                        if proof.get('safe_for_vm_cleanup') is not True:
                            raise RuntimeError('Native ownership unresolved: ' + name)
                        receipt = backend.prepare(name)
                        live = backend.live_receipt(name)
                        observed = live.get('observed_status', {})
                        if observed.get('active') is not True or observed.get('ready') is not True:
                            raise RuntimeError('Prepared VM is not confirmed live and ready: ' + name)
                        clean = backend.clean(name)
                        if clean.get('clean') is not True:
                            raise RuntimeError('Prepared VM is not clean: ' + name)
                        atomic_json(p.run_dir/'vm-preparation'/f'{name}-{time.time_ns()}.json',
                            {'name': name, 'start_epoch': began, 'finish_epoch': time.time(),
                             'receipt': receipt, 'live': live, 'clean': clean})
                    except Exception:
                        # Setup has no assigned agent, but still requires ownership
                        # proof and confirmed deletion before this slot can retry.
                        self.delete_idle(name)
                        failures += 1
                        if failures >= 2:
                            raise
                        continue
                    failures = 0
                    with self.condition:
                        self.states[name] = 'ready'
                        self.ready.append((name, clean))
                        self.condition.notify_all()
                        while self.states[name] in ('ready', 'working'):
                            if self.states[name] == 'ready' and not self.wanted():
                                self.ready = [item for item in self.ready if item[0] != name]
                                break
                            self.condition.wait(.2)
                        state = self.states[name]
                    if state == 'retained':
                        return
                    if state == 'ready':
                        self.delete_idle(name)
                        return
                    if backend.state(name) is not None:
                        raise RuntimeError('Deletion was reported but VM still exists: ' + name)
        except Exception as error:
            with self.condition:
                self.errors.append(f'{name}: {error}')
                self.states[name] = 'unavailable'
                self.condition.notify_all()

    def delete_idle(self, name):
        if self.backend.state(name) is None:
            return
        if self.pipeline.native_cleanup_gate(name).get('safe_for_vm_cleanup') is not True:
            raise RuntimeError('Idle VM ownership unresolved; retained: ' + name)
        receipt = self.backend.delete(name,
            self.pipeline.run_dir/'unused-vm-deletion'/f'{name}-{time.time_ns()}')
        if receipt.get('deleted') is not True or self.backend.state(name) is not None:
            raise RuntimeError('Idle VM deletion unconfirmed: ' + name)
