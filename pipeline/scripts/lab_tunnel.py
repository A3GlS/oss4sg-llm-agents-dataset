#!/usr/bin/env python3
"""Serve the lab gateway through ngrok until the allocation's access deadline."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import time
from urllib.request import urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if not os.environ.get('SLURM_JOB_ID'):
        raise SystemExit('Run inside the model Slurm allocation.')
    config = json.loads(Path(args.config).read_text())
    deadline = datetime.fromisoformat(config['expires_at']).timestamp()
    state_path = Path(config['project']) / 'results/lab_public.json'
    state = dict(job_id=os.environ['SLURM_JOB_ID'], provider='ngrok',
                 expires_at=config['expires_at'], status='connecting', url=None)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    def save():
        state['updated_at'] = datetime.now(timezone.utc).isoformat()
        temp = state_path.with_suffix('.tmp')
        temp.write_text(json.dumps(state, indent=2) + '\n')
        temp.replace(state_path)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    command = [config['ngrok'], 'http', 'http://127.0.0.1:8080',
               '--url', config['public_url'], '--config', config['ngrok_config'],
               '--inspect=false', '--log=stdout', '--log-format=json']
    process = None
    try:
        save()
        process = subprocess.Popen(command)
        state['pid'] = process.pid
        while not stopping and time.time() < deadline:
            if process.poll() is not None:
                raise RuntimeError('ngrok exited; inspect the lab-ngrok log.')
            try:
                with urlopen('http://127.0.0.1:4040/api/tunnels', timeout=2) as response:
                    tunnels = json.load(response)['tunnels']
                connected = any(t.get('public_url') == config['public_url'] for t in tunnels)
            except Exception:
                connected = False
            status = 'connected' if connected else 'connecting'
            if state['status'] != status:
                state.update(status=status, url=config['public_url'] if connected else None)
                save()
            time.sleep(2)
        state['status'] = 'expired' if time.time() >= deadline else 'stopped'
    except Exception as exc:
        state.update(status='failed', error=str(exc))
        raise
    finally:
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        save()


if __name__ == '__main__':
    main()
