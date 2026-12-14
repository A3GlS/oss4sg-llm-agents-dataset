"""One-time v2 to v3 restart after bulk verification was removed."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import collect
import parallel_run


def main():
    project = Path('/opt/oss4sg-study')
    base = project / 'results/repository-collection'
    old = base / 'oss4sg-sequential-20261007-v2'
    new = base / 'oss4sg-sequential-20261007-v3'
    old_meta = json.loads((old / 'run.json').read_text())
    jobs = subprocess.run(['squeue', '-h', '-j', '12321814,12321815'], capture_output=True, text=True)
    if jobs.stdout.strip():
        raise RuntimeError('Previous extraction jobs are still active')
    with (old / 'workers/0/worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Its complete manifest is written only after extraction closes all CSVs.
        for owner_path in Path(old_meta['scratch']).glob('worker-*/study-clone-*/owner.json'):
            owner = json.loads(owner_path.read_text())
            stage = Path(owner['stage'])
            if not (stage / 'manifest.json').exists():
                raise RuntimeError('Incomplete extraction retained: ' + str(stage))
            manifest = json.loads((stage / 'manifest.json').read_text())
            if stage.parent != old / 'exports' or manifest['repository'] != owner['repository']:
                raise RuntimeError('Recovery ownership mismatch')
            final = old / 'exports' / hashlib.sha256(owner['repository'].lower().encode()).hexdigest()[:20]
            collect.sync_export(stage)
            os.rename(stage, final)
            parallel_run.sync_directory(final.parent)
            receipt = {'repository': owner['repository'], 'worker': 0, 'at': collect.now(),
                       'status': 'exported_clone_deleted', 'path': str(final),
                       'verification': 'skipped_by_user_request', 'recovered_from': str(stage)}
            shutil.rmtree(owner_path.parent)
            with (old / 'workers/0/events.jsonl').open('a') as handle:
                handle.write(json.dumps(receipt) + '\n')
                handle.flush()
                os.fsync(handle.fileno())
            parallel_run.atomic_json(old / 'recovered-extraction.json', receipt)
        parallel_run.atomic_json(old / 'workers/0/status.json', {
            'state': 'cancelled', 'worker': 0, 'at': collect.now(),
            'reason': 'Bulk verification removed; continued in v3'})
    scratch = Path('/opt/oss4sg-study/repository-collection/oss4sg-sequential-20261007-v3')
    meta = parallel_run.prepare(base / 'input-manifest-20261007', new, scratch, 1,
                                base / 'oss4sg-sizes-20261007/sizes.csv', old)
    shutil.copytree(Path(__file__).parent, new / 'code')
    submission = subprocess.run(['sbatch', '--parsable', '--output',
        str(project / 'logs/oss4sg-sequential-20261007-v3-%j.log'),
        str(new / 'code/noverify.slurm')], check=True, capture_output=True, text=True)
    receipt = {'at': collect.now(), 'job_id': submission.stdout.strip(), 'run': str(new),
               'reused_exports': len(meta['reused_exports']), 'repositories': meta['repositories'],
               'verification': 'disabled_by_user', 'workers': 1}
    parallel_run.atomic_json(new / 'submission.json', receipt)
    print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    main()
