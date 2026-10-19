#!/usr/bin/env python3
"""Canonical bounded source lines, read by the agent inside its Ubuntu guest."""
import argparse
import hashlib
import json
from pathlib import PurePosixPath
import subprocess

PREFIX = 'OSS4SG_SOURCE_READ_V1 '


def read_source(path, start, end, root='/home/agent/workspace/repo'):
    if (not path or '\x00' in path or '\\' in path or PurePosixPath(path).is_absolute()
            or any(part in ('', '.', '..') for part in path.split('/'))):
        raise ValueError('Use a normalized repository-relative tracked path.')
    if not 1 <= start <= end or end - start > 149:
        raise ValueError('Read at most 150 ordered positive source lines at a time.')
    def git(*args):
        return subprocess.check_output(['git', '-C', root, *args], stderr=subprocess.PIPE)
    commit = git('rev-parse', 'HEAD').decode().strip()
    entry = git('ls-tree', commit, '--', path).decode().split('\t', 1)[0].split()
    if not entry or entry[0] != '100644' and entry[0] != '100755':
        raise ValueError('Only tracked ordinary text files are source evidence; links/submodules are excluded.')
    git('diff', '--exit-code', 'HEAD', '--', path)
    raw = git('show', commit + ':' + path)
    if b'\x00' in raw:
        raise ValueError('Binary source evidence is unavailable.')
    lines = raw.decode('utf-8', 'strict').splitlines()
    if start > len(lines):
        raise ValueError('Requested first line exceeds source length.')
    end = min(end, len(lines))
    frame = {'version': 1, 'path': path, 'commit': commit, 'start_line': start, 'end_line': end,
             'total_lines': len(lines), 'text': '\n'.join(lines[start - 1:end]),
             'file_sha256': hashlib.sha256(raw).hexdigest(), 'git_mode': entry[0],
             'truncated': False}
    encoded = PREFIX + json.dumps(frame, ensure_ascii=False)
    if len(encoded) > 7500:
        raise ValueError('Read a narrower range: the exact source frame exceeds the model-visible output budget.')
    return encoded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path')
    parser.add_argument('start', type=int)
    parser.add_argument('end', type=int)
    parser.add_argument('--root', default='/home/agent/workspace/repo')
    args = parser.parse_args()
    try:
        print(read_source(args.path, args.start, args.end, args.root))
        return 0
    except (ValueError, UnicodeError, subprocess.CalledProcessError) as error:
        print('Source read unavailable: ' + str(error))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
