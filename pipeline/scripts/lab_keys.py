#!/usr/bin/env python3
"""Manage gateway keys locally on the server; keys are never printed to logs."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile


@contextmanager
def locked_config(path):
    """Serialize owner CLI and gateway updates without exposing key hashes."""
    path = Path(path)
    descriptor = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield json.loads(path.read_text())
    finally:
        os.close(descriptor)


def save_config(path, config):
    """Replace configuration atomically, with private permissions from creation."""
    path = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent,
                                         prefix=path.name + '.', suffix='.tmp', delete=False) as handle:
            temp = Path(handle.name)
            json.dump(config, handle, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', default=str(Path.home()/'.config/study-lab-api/config.json'))
    p.add_argument('action', choices=['create', 'revoke', 'list'])
    p.add_argument('name', nargs='?')
    p.add_argument('--key-file')
    p.add_argument('--parallel', type=int, default=2)
    a = p.parse_args()
    os.umask(0o077)
    path = Path(a.config)
    if a.action == 'list':
        config = json.loads(path.read_text())
        print(json.dumps([{k:v for k,v in u.items() if k != 'key_sha256'} for u in config['users']], indent=2))
        return
    if not a.name or not re.fullmatch('[a-zA-Z0-9_-]{1,64}', a.name):
        p.error('Use a name with letters, numbers, underscores, or hyphens.')
    with locked_config(path) as config:
        user = next((u for u in config['users'] if u['id'] == a.name), None)
        if a.action == 'create':
            if user: p.error('This name already exists. Choose a new name.')
            if not a.key_file: p.error('--key-file is required; this file is the private handoff for the user.')
            if not 1 <= a.parallel <= 4: p.error('--parallel must be between 1 and 4.')
            key = 'study_' + secrets.token_urlsafe(32)
            target = Path(a.key_file)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with target.open('x') as f: f.write(key+'\n')
            config['users'].append(dict(id=a.name, key_sha256=hashlib.sha256(key.encode()).hexdigest(),
                                        enabled=True, parallel=a.parallel, requests_per_minute=60))
            message = 'Created key file: ' + str(target)
        else:
            if not user: p.error('Name not found.')
            user['enabled'] = False
            message = 'Revoked ' + a.name
        save_config(path, config)
    print(message)

if __name__ == '__main__':
    main()
