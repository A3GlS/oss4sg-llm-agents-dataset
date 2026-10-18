"""Bounded long-request client: one durable gateway job, no duplicate generation."""
import json
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def chat_completion(api_base, api_key, payload, timeout=5400, poll_seconds=.7):
    base = api_base.removesuffix('/v1').rstrip('/')
    identity = uuid.uuid4().hex
    deadline = time.monotonic() + timeout
    job_id = None
    completed = False

    def call(path, body=None, identity_header=False):
        headers = {'Authorization': 'Bearer '+api_key, 'Content-Type': 'application/json'}
        if identity_header: headers['Idempotency-Key'] = identity
        request = Request(base+path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        with urlopen(request, timeout=min(40, max(.1, deadline-time.monotonic()))) as response:
            return json.load(response)

    try:
        # If the submission response is lost, repeating this same identity recovers
        # its durable job. The gateway never starts a second generation for it.
        submission_failures = 0
        busy_retries = 0
        while job_id is None:
            if time.monotonic() >= deadline:
                raise TimeoutError('Gateway admission deadline exceeded before a job was accepted.')
            try:
                job_id = call('/api/jobs', payload, identity_header=True)['id']
            except HTTPError as exc:
                if exc.code != 429:
                    raise
                # Reuse the same idempotency key: a full queue is temporary.
                busy_retries += 1
                time.sleep(min(10, 2 ** min(busy_retries, 3), max(0, deadline-time.monotonic())))
            except (URLError, TimeoutError, OSError):
                submission_failures += 1
                if submission_failures >= 2:
                    raise RuntimeError(f'Unknown submission outcome; Idempotency-Key={identity}. Do not submit with a new key.')
        failures = 0
        while time.monotonic() < deadline:
            try:
                result = call('/api/jobs/'+job_id)
                failures = 0
            except HTTPError as exc:
                if exc.code not in (502, 503, 504): raise
                failures += 1
                if failures >= 8: raise RuntimeError(f'Cannot retrieve gateway job {job_id}; preserve this ID, do not resubmit.')
                time.sleep(poll_seconds); continue
            except (URLError, TimeoutError, OSError):
                failures += 1
                if failures >= 8: raise RuntimeError(f'Cannot retrieve gateway job {job_id}; preserve this ID, do not resubmit.')
                time.sleep(poll_seconds); continue
            if result['state'] not in ('queued', 'running'):
                completed = True
                if result['state'] != 'completed':
                    raise RuntimeError(f"Gateway job {job_id}: {result['state']}: {result.get('error') or (result.get('response') or {}).get('error', {}).get('message')}")
                return {**result['response'], 'gateway_request_id': job_id}
            time.sleep(min(poll_seconds, max(0, deadline-time.monotonic())))
        raise TimeoutError(f'Gateway job {job_id} exceeded client deadline; cancellation requested.')
    except BaseException as error:
        # Preserve the accepted job identity even when generation is cancelled.
        error.gateway_request_id = job_id
        raise
    finally:
        if job_id and not completed:
            # Cancellation has its own short deadline, including KeyboardInterrupt.
            deadline = time.monotonic() + 5
            try: call('/api/jobs/'+job_id+'/cancel', {})
            except (OSError, ValueError): pass
