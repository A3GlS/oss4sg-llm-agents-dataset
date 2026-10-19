#!/usr/bin/env python3
"""Run the model, gateway and HTTPS tunnel in one bounded Slurm allocation."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if not os.environ.get('SLURM_JOB_ID'):
        raise SystemExit('Run inside Slurm.')
    config = json.loads(Path(args.config).read_text())
    project = Path(config['project'])
    deadline = datetime.fromisoformat(config['expires_at']).timestamp()
    job = os.environ['SLURM_JOB_ID']
    logfile = lambda name: project / 'logs' / f'lab-{name}-{job}.log'
    state_path = project / 'results' / 'lab_service.json'
    state = dict(job_id=job, expires_at=config['expires_at'], status='starting', url=None)
    children, handles, starts = {}, {}, {}
    stopping = False

    def save():
        state['updated_at'] = datetime.now(timezone.utc).isoformat()
        temp = state_path.with_suffix('.tmp')
        temp.write_text(json.dumps(state, indent=2) + '\n')
        temp.replace(state_path)

    def start(name, command):
        handle = open(logfile(name), 'ab', buffering=0)
        handles[name] = handle
        env = os.environ.copy()
        if config.get('model_profile'): env['OSS4SG_MODEL_PROFILE'] = config['model_profile']
        children[name] = subprocess.Popen(command, stdout=handle, stderr=handle, start_new_session=True, env=env)
        starts[name] = time.time()
        state[name + '_pid'] = children[name].pid

    def stop_signal(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop_signal)
    signal.signal(signal.SIGINT, stop_signal)
    commands = {
        'model': [sys.executable, str(project/'scripts/serve_gptoss_api.py')],
        'gateway': [sys.executable, str(project/'scripts/lab_api.py'), '--config', args.config],
        'tunnel': [sys.executable, str(project/'scripts/lab_tunnel.py'), '--config', args.config],
    }
    try:
        for name in ('model', 'gateway'):
            start(name, commands[name])
        save()
        ready = False
        retries = {name: 0 for name in commands}
        last_check = 0
        while not stopping and time.time() < deadline:
            for name, process in list(children.items()):
                if process.poll() is not None:
                    retries[name] += 1
                    if retries[name] > 3:
                        raise RuntimeError(f'{name} exited repeatedly; inspect {logfile(name)}')
                    handles[name].close()
                    time.sleep(2)
                    start(name, commands[name])
                    if name == 'model': ready = False
                    if name == 'tunnel': state['url'] = None
                    state['status'] = 'recovering'
                    save()
            if time.time() - last_check >= 5:
                last_check = time.time()
                try:
                    key = Path(config['upstream_key_file']).read_text().strip()
                    with urlopen(Request(config['upstream'].removesuffix('/v1')+'/health', headers={'Authorization': 'Bearer '+key}), timeout=2) as response:
                        ready = response.status == 200
                except Exception:
                    ready = False
                state['model_ready'] = ready
                if not ready and 'tunnel' not in children and time.time() - starts['model'] > 1200:
                    raise RuntimeError('Model did not become ready within 20 minutes.')
                if ready and 'tunnel' not in children and Path(config['publish_file']).exists():
                    start('tunnel', commands['tunnel'])
            if 'tunnel' in children:
                try:
                    public = json.loads((project/'results/lab_public.json').read_text())
                    connected = public.get('status') == 'connected' and public.get('job_id') == job
                except (OSError, ValueError):
                    connected, public = False, {}
                url = public.get('url') if connected else None
                status = 'running' if ready and connected else 'connecting'
                if state['url'] != url or state['status'] != status:
                    state['url'], state['status'] = url, status
                    save()
                    print(json.dumps(state), flush=True)
            time.sleep(1)
        state['status'] = 'expired' if time.time() >= deadline else 'stopped'
    except Exception as exc:
        state['status'], state['error'] = 'failed', str(exc)
        raise
    finally:
        state['shutdown_outcome'] = state['status']
        state['status'] = 'draining'
        state['model_ready'] = False
        save()
        # Close ingress first, allow logs to flush, then release the model.
        for name in ('tunnel', 'gateway', 'model'):
            process = children.get(name)
            if process and process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try: process.wait(timeout=90 if name == 'gateway' else 8)
                except subprocess.TimeoutExpired: os.killpg(process.pid, signal.SIGKILL)
        for handle in handles.values(): handle.close()
        state['status'] = state.pop('shutdown_outcome')
        save()


if __name__ == '__main__':
    main()
