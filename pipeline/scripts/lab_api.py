#!/usr/bin/env python3
"""Shared GPT-OSS gateway. Standard library only; the model stays private."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import http.client
import socket
from llm_config import load_profile
import os
import re
from pathlib import Path
import secrets
import signal
import sqlite3
import threading
import time
from urllib.parse import urlsplit, unquote
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from lab_keys import locked_config, save_config


CHAT_FIELDS = frozenset({
    'model', 'messages', 'frequency_penalty', 'logit_bias', 'logprobs',
    'top_logprobs', 'max_tokens', 'max_completion_tokens', 'n', 'presence_penalty',
    'response_format', 'seed', 'stop', 'stream', 'stream_options', 'temperature',
    'top_p', 'tools', 'tool_choice', 'reasoning_effort', 'parallel_tool_calls',
    'user', 'metadata', 'store', 'service_tier', 'functions', 'function_call',
})


def validate_payload(payload, context_tokens=None, model=None):
    if context_tokens is None or model is None:
        profile = load_profile()
        context_tokens, model = context_tokens or profile['context_tokens'], model or profile['model']
    if not isinstance(payload, dict) or not isinstance(payload.get('messages'), list) or not payload['messages']:
        raise Failure(400, 'Provide a nonempty messages array.')
    if payload.keys() - CHAT_FIELDS:
        raise Failure(400, 'Use standard Chat Completions fields; internal model-server options are unavailable.')
    if payload.get('model', model) != model:
        raise Failure(400, 'The available model is ' + model + '.')
    if payload.get('stream') not in (None, False):
        raise Failure(400, 'Use stream=false on this temporary public API. The chat page provides live progress.')
    if type(payload.get('n', 1)) is not int or payload.get('n', 1) != 1:
        raise Failure(400, 'Use n=1 and separate requests for independent answers.')
    if payload.get('reasoning_effort', 'low') not in ('low', 'medium', 'high'):
        raise Failure(400, 'Reasoning effort must be low, medium, or high.')
    for message in payload['messages']:
        if not isinstance(message, dict) or message.get('role') not in ('system', 'developer', 'user', 'assistant', 'tool'):
            raise Failure(400, 'Invalid message role.')
        content = message.get('content')
        text_parts = isinstance(content, list) and all(
            isinstance(part, dict) and part.get('type') == 'text' and isinstance(part.get('text'), str)
            for part in content)
        assistant_call = content is None and message['role'] == 'assistant' and (
            message.get('tool_calls') or message.get('function_call') or message.get('refusal'))
        if not (isinstance(content, str) or text_parts or assistant_call):
            raise Failure(400, 'This model accepts text messages only.')
    for name in ('max_tokens', 'max_completion_tokens'):
        value = payload.get(name)
        if value is not None and (type(value) is not int or not 1 <= value < context_tokens):
            raise Failure(400, name + f' must be an integer between 1 and {context_tokens - 1}.')
    if payload.get('max_tokens') is not None and payload.get('max_completion_tokens') is not None:
        raise Failure(400, 'Specify only one output-token limit.')
    if payload.get('seed') is not None and type(payload['seed']) is not int:
        raise Failure(400, 'seed must be an integer.')
    for name, low, high in (('temperature', 0, 2), ('top_p', 0, 1),
                            ('frequency_penalty', -2, 2), ('presence_penalty', -2, 2)):
        value = payload.get(name)
        if value is not None and (type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value)):
            raise Failure(400, name + ' is outside its supported range.')


def utc():
    return datetime.now(timezone.utc).isoformat()


class Failure(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class Gateway:
    def __init__(self, config):
        self.config = config
        self.profile = load_profile(config)
        self.code_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        self.draining = False
        self.config_path = config.get('config_path')
        self.users = {u['id']: u for u in config['users']}
        self.config_mtime = None
        self.deadline = datetime.fromisoformat(config['expires_at']).timestamp()
        self.key = Path(config['upstream_key_file']).read_text().strip()
        self.db = config['database']
        self.lock = threading.RLock()
        self.db_lock = threading.Lock()
        self.jobs, self.active, self.recent = {}, {}, {}
        self.pool = ThreadPoolExecutor(max_workers=self.profile['max_active_sequences'])
        self.max_cached_jobs = 128
        Path(self.db).parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.db, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS requests (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    started_utc TEXT NOT NULL, finished_utc TEXT,
                    state TEXT NOT NULL, status INTEGER,
                    request_json TEXT NOT NULL, response_json TEXT,
                    prompt_tokens INTEGER, completion_tokens INTEGER, total_tokens INTEGER,
                    elapsed_seconds REAL, first_token_seconds REAL,
                    purpose TEXT, source TEXT, client_ip TEXT, conversation_id TEXT
                );
                CREATE INDEX IF NOT EXISTS requests_user ON requests(user_id, started_utc);
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT,
                    created_utc TEXT, updated_utc TEXT, messages_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    timestamp TEXT, event TEXT, user_id TEXT, client_ip TEXT
                );
            ''')
            columns = {r[1] for r in db.execute('PRAGMA table_info(requests)')}
            for name in ('experiment_json', 'idempotency_key'):
                if name not in columns:
                    db.execute('ALTER TABLE requests ADD COLUMN ' + name + ' TEXT')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS requests_idempotency ON requests(user_id,idempotency_key) WHERE idempotency_key IS NOT NULL')
            # A previous process cannot own work after recovery. Keep partial output,
            # and attach an explicit outcome without replaying any request.
            rows = db.execute("SELECT id,response_json,experiment_json FROM requests WHERE state IN ('queued','running')").fetchall()
            for ident, raw, exp_raw in rows:
                partial = json.loads(raw) if raw else {}
                partial['error'] = {'message': 'Gateway restarted; request interrupted. No automatic resubmission.'}
                experiment = json.loads(exp_raw) if exp_raw else {}
                experiment.update(state='interrupted', interrupted_utc=utc())
                db.execute("UPDATE requests SET state='interrupted', status=503, finished_utc=?, response_json=?, experiment_json=? WHERE id=?",
                           (utc(), json.dumps(partial), json.dumps(experiment), ident))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def refresh_users(self):
        if self.config_path:
            stamp = Path(self.config_path).stat().st_mtime_ns
            if stamp != self.config_mtime:
                settings = json.loads(Path(self.config_path).read_text())
                with self.lock:
                    self.users = {u['id']: u for u in settings['users']}
                    self.config_mtime = stamp

    def event(self, event, user, ip):
        with self.db_lock, self.connect() as db:
            db.execute('INSERT INTO events VALUES(?,?,?,?)', (utc(), event, user, ip))

    def authenticate(self, authorization, ip):
        if time.time() >= self.deadline:
            raise Failure(410, 'Access ended at ' + self.config['expires_at'] + '.')
        token = authorization[7:] if authorization.startswith('Bearer ') else ''
        digest = hashlib.sha256(token.encode()).hexdigest()
        self.refresh_users()
        for user in list(self.users.values()):
            if token and len(token) <= 256 and user.get('enabled', True) and secrets.compare_digest(digest, user['key_sha256']):
                return user['id']
        self.event('authentication_denied', None, ip)
        raise Failure(401, 'Enter your assigned API key.')

    def me(self, user):
        settings = self.users[user]
        with self.db_lock, self.connect() as db:
            row = db.execute('SELECT COUNT(*), SUM(state=\'completed\'), '
                             'COALESCE(SUM(prompt_tokens),0), COALESCE(SUM(completion_tokens),0), '
                             'SUM(state!=\'running\' AND total_tokens IS NULL) '
                             'FROM requests WHERE user_id=?', (user,)).fetchone()
        return dict(user=user, model=self.profile['model'], expires_at=self.config['expires_at'],
                    context_tokens=self.profile['context_tokens'], capabilities=self.capabilities(), requests=row[0], completed=row[1] or 0,
                    prompt_tokens=row[2], completion_tokens=row[3],
                    api_streaming=False, max_parallel_requests=min(settings.get('parallel', self.profile['default_account_clients']), self.profile['max_clients']),
                    admin=settings.get('admin', False),
                    requests_without_token_counts=row[4] or 0)

    def conversation(self, user, conversation_id=None):
        with self.db_lock, self.connect() as db:
            if conversation_id:
                row = db.execute('SELECT id,title,messages_json FROM conversations WHERE id=? AND user_id=?',
                                 (conversation_id, user)).fetchone()
                if not row:
                    raise Failure(404, 'Conversation not found.')
                return dict(id=row[0], title=row[1], messages=json.loads(row[2]))
            rows = db.execute('SELECT id,title,updated_utc FROM conversations WHERE user_id=? '
                              'ORDER BY updated_utc DESC LIMIT 100', (user,)).fetchall()
            return {'data': [dict(id=r[0], title=r[1], updated_at=r[2]) for r in rows]}

    def new_conversation(self, user):
        ident, now = secrets.token_hex(16), utc()
        with self.db_lock, self.connect() as db:
            db.execute('INSERT INTO conversations VALUES(?,?,?,?,?,?)', (ident, user, 'New chat', now, now, '[]'))
        return {'id': ident, 'title': 'New chat', 'messages': []}

    def save_conversation(self, user, ident, messages):
        title = next((m.get('content', '') for m in messages if m['role'] == 'user'), 'New chat')
        title = title[:70] if isinstance(title, str) else 'Chat'
        with self.db_lock, self.connect() as db:
            db.execute('UPDATE conversations SET title=?,updated_utc=?,messages_json=? WHERE id=? AND user_id=?',
                       (title, utc(), json.dumps(messages), ident, user))

    def history(self, user):
        with self.db_lock, self.connect() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT id,started_utc,state,source,purpose,prompt_tokens,completion_tokens,elapsed_seconds '
                              'FROM requests WHERE user_id=? ORDER BY started_utc DESC LIMIT 100', (user,)).fetchall()
        return {'data': [dict(row) for row in rows]}

    def admin_keys(self, user, action=None, name=None):
        if not self.users.get(user, {}).get('admin'):
            raise Failure(403, 'Only the owner can manage keys.')
        with self.lock:
            if not action:
                return {'data': [{**self.me(u['id']), 'enabled': u.get('enabled', True)} for u in self.users.values()]}
            if not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', name):
                raise Failure(400, 'Use letters, numbers, underscores, or hyphens for the name.')
            with locked_config(self.config_path) as config:
                target = next((u for u in config['users'] if u['id'] == name), None)
                token = None
                if action == 'create':
                    if target: raise Failure(409, 'That name already exists.')
                    token = 'study_' + secrets.token_urlsafe(32)
                    config['users'].append(dict(id=name, key_sha256=hashlib.sha256(token.encode()).hexdigest(),
                                                enabled=True, parallel=self.profile['default_account_clients'], requests_per_minute=60))
                elif action == 'revoke':
                    if not target: raise Failure(404, 'Key not found.')
                    if target.get('admin'): raise Failure(400, 'The owner key must be managed on the server.')
                    target['enabled'] = False
                    for job in self.jobs.values():
                        if job['user'] == name: self.cancel_job(job)
                else:
                    raise Failure(400, 'Choose create or revoke.')
                save_config(self.config_path, config)
            self.refresh_users()
            self.event('key_'+action, user, '')
            return dict(name=name, key=token, enabled=action == 'create')

    def capabilities(self):
        capabilities = {k: self.profile[k] for k in ('model', 'context_tokens', 'default_output_tokens',
                'max_active_sequences', 'max_clients', 'queue_timeout_seconds',
                'generation_timeout_seconds', 'harmony_date', 'config_sha256')}
        # Verification is evidence, not a serving flag. A matching saved trial
        # can certify this profile without changing the model's configuration.
        capabilities['capacity_verified'] = False
        receipt = self.config.get('capacity_receipt')
        if receipt:
            try:
                evidence = json.loads(Path(receipt).read_text())
                capabilities['capacity_verified'] = evidence.get('state') == 'passed' and evidence.get('runtime', {}).get('profile', {}).get('config_sha256') == self.profile['config_sha256']
            except (OSError, ValueError):
                pass
        return capabilities

    def runtime(self):
        path = self.config.get('runtime_file') or os.environ.get('OSS4SG_RUNTIME_FILE')
        if not path and os.environ.get('SLURM_JOB_ID'):
            path = str(Path(self.config['project'])/'results'/f"gptoss_api_{os.environ['SLURM_JOB_ID']}_runtime.json")
        if path:
            try:
                return json.loads(Path(path).read_text())
            except (OSError, ValueError):
                raise Failure(503, 'Model runtime identity is unavailable.')
        return {'identity': 'test/external runtime', 'profile': self.profile}

    def upstream_json(self, path, payload=None, timeout=None):
        request = Request(self.config['upstream'].removesuffix('/v1') + path,
                          data=json.dumps(payload).encode() if payload is not None else None,
                          headers={'Authorization': 'Bearer '+self.key, 'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=timeout or self.profile['readiness_timeout_seconds']) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            try:
                error = json.load(exc).get('error', {})
                message = error.get('message', 'Model rejected the request.')
            except (ValueError, AttributeError):
                message = 'Model rejected the request.'
            status = exc.code
            exc.close()
            raise Failure(status if status in (400, 404, 422) else 503, message)
        except (OSError, ValueError):
            raise Failure(503, 'Model is unavailable; request was not admitted.')

    def ready(self):
        if self.draining or time.time() >= self.deadline:
            raise Failure(503, 'Service is draining or access has ended.')
        self.upstream_json('/health')  # vLLM checks the running engine, not only registration.
        runtime = self.runtime()
        if runtime.get('profile', {}).get('config_sha256') != self.profile['config_sha256']:
            raise Failure(503, 'Gateway and model profiles differ; wait for the model transition.')
        return runtime

    def existing(self, user, identity, payload):
        if not identity:
            return None
        with self.db_lock, self.connect() as db:
            row = db.execute('SELECT id,request_json,state,status,response_json FROM requests WHERE user_id=? AND idempotency_key=?',
                             (user, identity)).fetchone()
        if row:
            if json.loads(row[1]) != payload:
                raise Failure(409, 'Idempotency key already belongs to a different request.')
            if row[0] in self.jobs:
                return self.jobs[row[0]]
            response = json.loads(row[4]) if row[4] else {}
            done = threading.Event(); done.set()
            return dict(id=row[0], done=done, response=response, state=row[2], status=row[3] or 503,
                        error=(response.get('error') or {}).get('message'))
        return None

    def submit(self, user, payload, purpose, source, ip, conversation_id=None, idempotency_key=None):
        validate_payload(payload, self.profile['context_tokens'], self.profile['model'])
        if idempotency_key and (len(idempotency_key) > 128 or not re.fullmatch(r'[a-zA-Z0-9_.:-]+', idempotency_key)):
            raise Failure(400, 'Invalid Idempotency-Key.')
        if conversation_id:
            self.conversation(user, conversation_id)
        submitted_payload = copy.deepcopy(payload)
        with self.lock:
            previous = self.existing(user, idempotency_key, submitted_payload)
            if previous:
                return previous
        runtime = self.ready()
        resolved = {**payload, 'model': self.profile['model']}
        for field, setting in (('seed', 'default_seed'), ('temperature', 'default_temperature'),
                               ('top_p', 'default_top_p'), ('reasoning_effort', 'default_reasoning_effort')):
            if resolved.get(field) is None:
                resolved[field] = self.profile[setting]
        if not resolved.get('max_tokens') and not resolved.get('max_completion_tokens'):
            resolved['max_completion_tokens'] = self.profile['default_output_tokens']
        budget = resolved.get('max_completion_tokens') or resolved['max_tokens']
        # This endpoint uses the same ChatCompletionRequest/Harmony renderer as
        # generation, including tools and reasoning effort. No character estimates.
        rendered = self.upstream_json('/v1/chat/completions/render', {**resolved, 'stream': False}, timeout=30)
        token_ids = rendered['token_ids']
        count = len(token_ids)
        if count + budget > self.profile['context_tokens']:
            raise Failure(400, f'Rendered prompt ({count}) + output/reasoning budget ({budget}) exceeds total context ({self.profile["context_tokens"]}).')
        experiment = dict(resolved={k: resolved.get(k) for k in ('seed', 'temperature', 'top_p', 'reasoning_effort', 'max_tokens', 'max_completion_tokens')},
                          effective_harmony_date=runtime.get('harmony_date', self.profile['harmony_date']),
                          context_tokens=self.profile['context_tokens'], rendered_prompt_tokens=count,
                          rendered_prompt_sha256=hashlib.sha256(json.dumps(token_ids).encode()).hexdigest(),
                          prompt_template=self.profile['prompt_template'], model_runtime=runtime,
                          effective_sampling={'temperature': self.profile['default_temperature'], 'top_p': 1, 'seed': None, **rendered.get('sampling_params', {})},
                          gateway_config_sha256=self.profile['config_sha256'], gateway_code_sha256=self.code_sha256,
                          transport_deadlines={name: self.profile[name] for name in ('connect_timeout_seconds', 'read_timeout_seconds', 'generation_timeout_seconds', 'queue_timeout_seconds')},
                          online_bit_identical_guarantee=False)
        with self.lock:
            previous = self.existing(user, idempotency_key, submitted_payload)
            if previous:
                return previous
            self.refresh_users()
            settings = self.users.get(user)
            if not settings or not settings.get('enabled', True):
                raise Failure(401, 'Enter your assigned API key.')
            now = time.time()
            if self.draining:
                raise Failure(503, 'Service is draining; no new requests accepted.')
            if now >= self.deadline:
                raise Failure(410, 'Access has ended.')
            recent = [t for t in self.recent.get(user, []) if now - t < 60]
            account_limit = min(settings.get('parallel', self.profile['default_account_clients']), self.profile['max_clients'])
            if len(recent) >= settings.get('requests_per_minute', 60) or self.active.get(user, 0) >= account_limit or sum(self.active.values()) >= self.profile['max_clients']:
                self.event('request_limited', user, ip)
                raise Failure(429, 'Client queue is full. Request was not admitted; retry after a slot becomes available.')
            for old_id, old in list(self.jobs.items()):
                if old['done'].is_set() and (now - old['created'] > 3600 or len(self.jobs) >= self.max_cached_jobs):
                    del self.jobs[old_id]
            if conversation_id and any(j.get('conversation_id') == conversation_id and not j['done'].is_set() for j in self.jobs.values()):
                raise Failure(409, 'This conversation is already generating an answer.')
            job_id = secrets.token_hex(16)
            job = dict(id=job_id, user=user, payload=resolved, created=now,
                       done=threading.Event(), cancel=threading.Event(), state='queued',
                       message={'role': 'assistant', 'content': '', 'reasoning_content': ''},
                       usage={}, response=None, status=200, error=None, first_token=None,
                       conversation_id=conversation_id, elapsed=None, socket=None, experiment=experiment)
            self.jobs[job_id] = job
            self.active[user] = self.active.get(user, 0) + 1
            self.recent[user] = recent + [now]
            try:
                with self.db_lock, self.connect() as db:
                    db.execute('INSERT INTO requests(id,user_id,started_utc,state,request_json,purpose,source,client_ip,conversation_id,experiment_json,idempotency_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                               (job_id, user, utc(), 'queued', json.dumps(submitted_payload), purpose[:256], source, ip,
                                conversation_id, json.dumps(experiment), idempotency_key))
                if conversation_id:
                    self.save_conversation(user, conversation_id, resolved['messages'])
                job['future'] = self.pool.submit(self.generate, job)
                timer = threading.Timer(self.profile['queue_timeout_seconds'], self.cancel_job,
                                        args=(job, 504, 'Queue deadline exceeded; no automatic resubmission.'), kwargs={'queued_only': True})
                timer.daemon = True; job['queue_timer'] = timer; timer.start()
            except Exception:
                self.active[user] -= 1
                del self.jobs[job_id]
                raise
        return job

    def cancel_job(self, job, status=499, message='Generation cancelled.', queued_only=False):
        with self.lock:
            if job['done'].is_set() or (queued_only and job['state'] != 'queued'):
                return
            job['abort_status'], job['abort_message'] = status, message
            job['cancel'].set()
            sock = job.get('socket')
            if sock:
                try: sock.shutdown(socket.SHUT_RDWR)
                except OSError: pass
            future = job.get('future')
            if job['state'] == 'queued' and future and future.cancel():
                job['status'], job['error'] = status, message
                job['state'] = 'interrupted' if status == 503 else 'cancelled' if status == 499 else 'failed'
                self.finish(job)

    def finish(self, job):
        with self.lock:
            if job['done'].is_set():
                return
            job['elapsed'] = time.time() - job['created']
            job['experiment'].update(usage=job['usage'], elapsed_seconds=job['elapsed'],
                                     generation_seconds=max(0, job['elapsed'] - job['experiment'].get('queue_seconds', job['elapsed'])),
                                     first_token_seconds=job['first_token'], state=job['state'],
                                     finish_reason=(job['response'] or {}).get('choices', [{}])[0].get('finish_reason'))
            self.checkpoint(job)
            self.active[job['user']] -= 1
            for name in ('queue_timer', 'overall_timer'):
                if job.get(name): job[name].cancel()
            job['done'].set()

    def drain(self):
        with self.lock:
            self.draining = True
            for job in list(self.jobs.values()):
                self.cancel_job(job, 503, 'Service allocation or gateway stopped; request interrupted. No automatic resubmission.')


    def checkpoint(self, job):
        with self.lock:
            response = copy.deepcopy(job['response'] or {'partial_message': job['message'], 'usage': job['usage'],
                                                         'partial_choice': job.get('partial_choice', {})})
            state, status, first_token = job['state'], job['status'], job['first_token']
            if job['error']:
                response = {**response, 'error': {'message': job['error']}}
            usage = dict(job['usage'])
            done = state not in ('running', 'queued')
        with self.db_lock, self.connect() as db:
            db.execute('UPDATE requests SET state=?,status=?,response_json=?,prompt_tokens=?,completion_tokens=?, '
                       'total_tokens=?,elapsed_seconds=?,first_token_seconds=?,finished_utc=?,experiment_json=? WHERE id=?',
                       (state, status, json.dumps(response), usage.get('prompt_tokens'), usage.get('completion_tokens'),
                        usage.get('total_tokens'), job['elapsed'] or time.time() - job['created'], first_token, utc() if done else None, json.dumps(job['experiment']), job['id']))

    def generate(self, job):
        connection = None
        metadata, choice_fields, finish_reason, saw_done, last_checkpoint = {}, {}, None, False, 0
        try:
            with self.lock:
                if job['cancel'].is_set():
                    raise Failure(job.get('abort_status', 499), job.get('abort_message', 'Generation stopped.'))
                if time.time() - job['created'] >= self.profile['queue_timeout_seconds']:
                    raise Failure(504, 'Queue deadline exceeded.')
                job['state'] = 'running'
                job['experiment']['queue_seconds'] = time.time() - job['created']
                self.checkpoint(job)
            runtime = self.ready()
            if runtime != job['experiment']['model_runtime']:
                raise Failure(503, 'Model runtime changed while queued; request interrupted.')
            overall = min(self.profile['generation_timeout_seconds'], max(0, self.deadline-time.time()))
            timer = threading.Timer(overall, self.cancel_job, args=(job, 504, 'Generation overall deadline exceeded; upstream stopped.'))
            timer.daemon = True; job['overall_timer'] = timer; timer.start()
            payload = {**job['payload'], 'stream': True,
                       'stream_options': {'include_usage': True, 'continuous_usage_stats': True}}
            url = urlsplit(self.config['upstream'].rstrip('/') + '/chat/completions')
            factory = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
            connection = factory(url.hostname, url.port, timeout=self.profile['connect_timeout_seconds'])
            connection.connect()
            with self.lock:
                job['socket'] = connection.sock
                if job['cancel'].is_set():
                    raise Failure(job.get('abort_status', 499), job.get('abort_message', 'Generation stopped.'))
                connection.sock.settimeout(self.profile['read_timeout_seconds'])
            connection.request('POST', url.path, body=json.dumps(payload).encode(),
                               headers={'Authorization': 'Bearer '+self.key, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            if response.status != 200:
                try: message = json.loads(response.read()).get('error', {}).get('message', 'Model request rejected.')
                except (ValueError, AttributeError): message = 'Model request rejected.'
                raise Failure(response.status if response.status in (400, 422) else 502, message)
            while True:
                line = response.readline()
                if job['cancel'].is_set():
                    raise Failure(job.get('abort_status', 499), job.get('abort_message', 'Generation stopped.'))
                if not line:
                    break
                if not line.startswith(b'data:'):
                    continue
                data = line[5:].strip()
                if data == b'[DONE]':
                    saw_done = True; break
                event = json.loads(data)
                if event.get('error'):
                    raise Failure(502, event['error'].get('message', 'Model generation failed.'))
                with self.lock:
                    metadata.update({k: v for k, v in event.items() if k not in ('choices', 'usage', 'object')})
                    if event.get('usage'): job['usage'] = event['usage']
                    for choice in event.get('choices', []):
                        delta = choice.get('delta', {})
                        for field, value in delta.items():
                            if value is None or field == 'tool_calls': continue
                            if field in ('content', 'reasoning_content', 'reasoning', 'refusal'):
                                job['message'][field] = job['message'].get(field, '') + value
                                if value and job['first_token'] is None: job['first_token'] = time.time() - job['created']
                            elif field == 'function_call':
                                function = job['message'].setdefault(field, {})
                                for k, v in value.items(): function[k] = function.get(k, '') + v
                            else: job['message'][field] = value
                        if delta.get('tool_calls'):
                            calls = job['message'].setdefault('tool_calls', [])
                            for incoming in delta['tool_calls']:
                                index = incoming['index']
                                while len(calls) <= index:
                                    calls.append({'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}})
                                for field in ('id', 'type'):
                                    if incoming.get(field): calls[index][field] = incoming[field]
                                for field in ('name', 'arguments'):
                                    calls[index]['function'][field] += incoming.get('function', {}).get(field, '')
                        if choice.get('logprobs') is not None:
                            probabilities = choice_fields.setdefault('logprobs', {})
                            for field, value in choice['logprobs'].items():
                                if isinstance(value, list): probabilities.setdefault(field, []).extend(value)
                                elif value is not None: probabilities[field] = value
                        choice_fields.update({k: v for k, v in choice.items() if k not in ('delta', 'index', 'finish_reason', 'logprobs')})
                        if choice.get('finish_reason'): finish_reason = choice['finish_reason']
                    job['partial_choice'] = {**choice_fields, 'finish_reason': finish_reason}
                if time.time() - last_checkpoint >= 2:
                    self.checkpoint(job); last_checkpoint = time.time()
            if not saw_done or finish_reason is None:
                raise Failure(502, 'The model connection ended before the answer completed.')
            with self.lock:
                if job['cancel'].is_set():
                    raise Failure(job.get('abort_status', 499), job.get('abort_message', 'Generation stopped.'))
                job['response'] = {**metadata, 'object': 'chat.completion',
                                   'choices': [{'index': 0, 'message': dict(job['message']),
                                                'finish_reason': finish_reason, **choice_fields}], 'usage': job['usage']}
                job['state'] = 'completed'
        except Exception as exc:
            with self.lock:
                if job['cancel'].is_set():
                    job['status'], job['error'] = job.get('abort_status', 499), job.get('abort_message', 'Generation stopped.')
                else:
                    job['status'] = exc.status if isinstance(exc, Failure) else 504 if isinstance(exc, (TimeoutError, socket.timeout)) else 502
                    job['error'] = exc.message if isinstance(exc, Failure) else 'Upstream transport failed or timed out; no automatic resubmission.'
                job['state'] = 'cancelled' if job['status'] == 499 else 'interrupted' if job['status'] == 503 else 'failed'
        finally:
            # Close the actual transport before releasing the admission slot.
            if connection: connection.close()
            with self.lock: job['socket'] = None
            try:
                if job['state'] == 'completed' and job['conversation_id']:
                    self.save_conversation(job['user'], job['conversation_id'], job['payload']['messages'] + [job['message']])
            finally:
                self.finish(job)

    def view(self, job_id, user, cancel=False):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is not None:
                if job['user'] != user:
                    raise Failure(404, 'Request not found.')
                if cancel:
                    self.cancel_job(job)
                return dict(id=job_id, state=job['state'], message=copy.deepcopy(job['message']),
                            usage=dict(job['usage']), response=job['response'], error=job['error'],
                            experiment=copy.deepcopy(job['experiment']), elapsed_seconds=round(job['elapsed'] or time.time() - job['created'], 2))
        with self.db_lock, self.connect() as db:
            row = db.execute('SELECT state,response_json,elapsed_seconds,experiment_json FROM requests WHERE id=? AND user_id=?',
                             (job_id, user)).fetchone()
        if not row:
            raise Failure(404, 'Request not found.')
        return dict(id=job_id, state=row[0], response=json.loads(row[1]) if row[1] else None, elapsed_seconds=row[2], experiment=json.loads(row[3]) if row[3] else None)


from lab_vm import VMManager, VMError, ACCOUNTS


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *_):
        pass  # No raw headers or API keys in server logs.

    @property
    def app(self):
        return self.server.app

    def reply(self, status, payload, kind='application/json; charset=utf-8'):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        for key, value in {
            'Content-Type': kind, 'Content-Length': str(len(data)), 'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        }.items():
            self.send_header(key, value)
        if status == 401:
            self.send_header('WWW-Authenticate', 'Bearer')
        if status == 429:
            self.send_header('Retry-After', '5')
        self.end_headers()
        self.wfile.write(data)

    def error(self, failure):
        self.reply(failure.status, {'error': {'message': failure.message, 'type': 'gateway_error'}})

    def do_GET(self):
        try:
            route = urlsplit(self.path)
            if route.query:
                raise Failure(400, 'Use the Authorization header for keys.')
            assets = {'/': 'lab_chat.html', '/chat.js': 'lab_chat.js',
                      '/markdown-it.js': 'vendor/markdown-it.min.js', '/vm.js': 'lab_vm.js',
                      '/xterm.js': 'vendor/xterm.js', '/xterm-fit.js': 'vendor/xterm-fit.js',
                      '/xterm.css': 'vendor/xterm.css'}
            if route.path in assets:
                name = assets[route.path]
                return self.reply(200, (Path(__file__).parent / name).read_bytes(),
                                  'text/html; charset=utf-8' if name.endswith('html') else
                                  'text/css; charset=utf-8' if name.endswith('css') else 'application/javascript; charset=utf-8')
            if route.path == '/health':
                return self.reply(200, dict(alive=True, draining=self.app.draining, expires_at=self.app.config['expires_at']))
            if route.path == '/ready':
                self.app.ready()
                return self.reply(200, dict(ready=True, capabilities=self.app.capabilities()))
            user = self.app.authenticate(self.headers.get('Authorization', ''), self.client_address[0])
            if route.path == '/v1/models':
                return self.reply(200, {'object': 'list', 'data': [{'id': self.app.profile['model'], 'object': 'model',
                                                                'created': 0, 'owned_by': 'MUSELab'}]})
            if route.path == '/api/me':
                return self.reply(200, {**self.app.me(user), 'vm_access': hasattr(self.app, 'vms') and user in ACCOUNTS})
            if route.path == '/api/vm':
                if not hasattr(self.app, 'vms'):
                    raise Failure(503, 'VM service is unavailable.')
                try:
                    offset = int(self.headers.get('X-Terminal-Offset', '0'))
                except ValueError:
                    raise Failure(400, 'Invalid terminal offset.')
                data = self.app.vms.poll(user, offset, self.headers.get('X-Terminal-Session', '')[:64])
                self.app.authenticate(self.headers.get('Authorization', ''), self.client_address[0])
                return self.reply(200, data)
            if route.path == '/api/conversations':
                return self.reply(200, self.app.conversation(user))
            if route.path.startswith('/api/conversations/'):
                return self.reply(200, self.app.conversation(user, route.path.split('/')[-1]))
            if route.path == '/api/history':
                return self.reply(200, self.app.history(user))
            if route.path == '/api/keys':
                return self.reply(200, self.app.admin_keys(user))
            if route.path.startswith('/api/jobs/'):
                return self.reply(200, self.app.view(route.path.split('/')[-1], user))
            raise Failure(404, 'Not found.')
        except (Failure, VMError) as exc:
            self.error(exc)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (sqlite3.Error, OSError, ValueError):
            self.error(Failure(503, 'The service is temporarily unavailable.'))

    def do_POST(self):
        try:
            route = urlsplit(self.path)
            if route.query:
                raise Failure(400, 'Use the Authorization header for keys.')
            user = self.app.authenticate(self.headers.get('Authorization', ''), self.client_address[0])
            origin = self.headers.get('Origin')
            if origin and urlsplit(origin).netloc != self.headers.get('Host'):
                raise Failure(403, 'Use the chat page at its own address.')
            if route.path == '/api/conversations':
                return self.reply(201, self.app.new_conversation(user))
            if route.path.startswith('/api/jobs/') and route.path.endswith('/cancel'):
                return self.reply(200, self.app.view(route.path.split('/')[-2], user, cancel=True))
            if route.path not in ('/v1/chat/completions', '/api/jobs', '/api/keys',
                                  '/api/vm/start', '/api/vm/stop', '/api/vm/input', '/api/vm/message', '/api/vm/resize'):
                raise Failure(404, 'Not found.')
            try:
                size = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                raise Failure(400, 'Invalid Content-Length.')
            if not 0 < size <= 4_000_000:
                raise Failure(413, 'Send a JSON request smaller than 4 MB.')
            if self.headers.get_content_type() != 'application/json':
                raise Failure(415, 'Use Content-Type: application/json.')
            try:
                payload = json.loads(self.rfile.read(size))
            except (ValueError, UnicodeError, RecursionError):
                raise Failure(400, 'Invalid JSON.')
            if route.path.startswith('/api/vm/'):
                if not hasattr(self.app, 'vms'):
                    raise Failure(503, 'VM service is unavailable.')
                return self.reply(200, self.app.vms.action(user, route.path.rsplit('/', 1)[1], payload,
                                                         self.headers.get('Authorization', '')[7:]))
            if route.path == '/api/keys':
                if not isinstance(payload, dict): raise Failure(400, 'Provide an object.')
                return self.reply(200, self.app.admin_keys(user, payload.get('action'), payload.get('name')))
            job = self.app.submit(user, payload, unquote(self.headers.get('X-Usage-Purpose', '')),
                                  self.headers.get('X-Client-Mode', 'web')[:20] if route.path == '/api/jobs' else 'api',
                                  self.client_address[0], self.headers.get('X-Conversation-ID'), self.headers.get('Idempotency-Key'))
            if route.path == '/api/jobs':
                return self.reply(202, {'id': job['id'], 'state': job['state']})
            # Public clients receive an ordinary OpenAI Chat Completions response.
            # The browser uses polling so it can wait longer than a proxy HTTP timeout.
            # Wait for the bounded queue/generation outcome. Recover the same job
            # through Idempotency-Key after a client/proxy connection interruption.
            while not job['done'].wait(.5):
                try:
                    readable = __import__('select').select([self.connection], [], [], 0)[0]
                    if readable and not self.connection.recv(1, socket.MSG_PEEK):
                        self.app.cancel_job(job, 499, 'Synchronous client disconnected; upstream stopped.')
                        return
                except OSError:
                    self.app.cancel_job(job); return
            if job['error']:
                raise Failure(job['status'], job['error'])
            return self.reply(200, job['response'])
        except (Failure, VMError) as exc:
            self.error(exc)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (sqlite3.Error, OSError, ValueError):
            self.error(Failure(503, 'The service is temporarily unavailable.'))


class BoundedHTTPServer(ThreadingHTTPServer):
    """Bound slow clients and concurrent HTTP handlers independently of model slots."""
    def __init__(self, *args, max_http_workers=32, **kwargs):
        self.http_slots = threading.BoundedSemaphore(max_http_workers)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self.http_slots.acquire(blocking=False):
            body = b'{"error":{"message":"The service is busy. Retry shortly."}}'
            try:
                request.settimeout(1)
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\n'
                                b'Content-Type: application/json\r\nCache-Control: no-store\r\n'
                                b'Retry-After: 2\r\nContent-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.http_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.http_slots.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--port', type=int, default=8080)
    args = parser.parse_args()
    os.umask(0o077)
    config_path = Path(args.config)
    if config_path.stat().st_mode & 0o077:
        raise SystemExit('Config must be private (chmod 600).')
    app = Gateway({**json.loads(config_path.read_text()), 'config_path': str(config_path)})
    server = BoundedHTTPServer(('127.0.0.1', args.port), Handler)
    server.app = app
    if os.environ.get('SLURM_JOB_ID'):
        app.vms = VMManager(app, args.port)
    def stop(*_):
        app.drain()
        if hasattr(app, 'vms'):
            app.vms.close()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(json.dumps({'gateway': f'127.0.0.1:{args.port}', 'expires_at': app.config['expires_at']}), flush=True)
    server.serve_forever()
    server.server_close()
    app.pool.shutdown(wait=True)


if __name__ == '__main__':
    main()
