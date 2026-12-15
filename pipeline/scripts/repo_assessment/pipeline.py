"""One durable form per repository, five independently reset VM workers."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import socket
import sys
import threading
import time
import traceback
import uuid

from .contracts import (extract_form, repository_identity, resource_schema_check,
                        safe_source_path, validate_source_evidence)
from .runtime import host_sample
from .storage import Journal, atomic_json, exclusive_lock, now, process_live, process_receipt, read_json
from .source_reader import PREFIX as SOURCE_PREFIX
from .behavior import CODE_SUFFIXES, behavior_evidence
from .warm_pool import WarmVMPool

TERMINAL = {"completed", "failed", "abandoned"}


def status_snapshot(run_dir):
    """Read current per-project receipts without rewriting any run artifacts."""
    directory = Path(run_dir)
    began = now()
    run = read_json(directory / 'run.json', {})
    saved = read_json(directory / 'summary.json', {})
    saved_rows = {row['key']: row for row in saved.get('projects', [])}
    identities = run.get('repositories', list(saved_rows.values()))
    projects, sources = [], []
    for identity in identities:
        path = directory / 'projects' / identity['id'] / 'status.json'
        receipt = read_json(path)
        row = {**identity, **(receipt or saved_rows.get(identity['key'], {'status': 'pending'}))}
        projects.append(row)
        sources.append({'repository': identity['key'], 'source': str(path) if receipt else
                        'saved summary fallback; no current project status receipt',
                        'mtime_ns': path.stat().st_mtime_ns if receipt else None})
    counts = {status: sum(row['status'] == status for row in projects)
              for status in ('pending', 'running', 'completed', 'failed', 'abandoned')}
    return {'run': run, 'summary': {**saved, 'counts': counts, 'projects': projects},
            'observation': {'began': began, 'finished': now(), 'sources': sources,
                'aggregate_source': 'Current per-project status files; saved summary is only a fallback.',
                'saved_summary_counts': saved.get('counts'), 'saved_summary_updated': saved.get('updated'),
                'controller_process_live': process_live(run['controller']) if run.get('controller') else None,
                'files_modified': False}}


def resource_prompts(directory, url, variant, commit=None):
    path = Path(directory) / "prompts.py"
    spec = importlib.util.spec_from_file_location("assessment_resource_prompts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.render_prompt(url, variant, commit=commit)


def directory_manifest(directory):
    files = {}
    for path in sorted(Path(directory).rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            digest = hashlib.sha256()
            with path.open('rb') as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(chunk)
            files[str(path.relative_to(directory))] = {
                "bytes": path.stat().st_size,
                "sha256": digest.hexdigest()}
    return files


def journal_records(agent_directory):
    events = Path(agent_directory) / "events.jsonl"
    if not events.exists():
        return
    with events.open() as handle:
        for line in handle:
            index = json.loads(line)
            if "path" in index:
                path = Path(agent_directory) / safe_source_path(index["path"])
                event = json.loads(path.read_text())
            else:
                event = index
            yield event


def model_and_tool_metrics(agent_directory):
    model, tools, controller_tools, unknown_tools, origins = [], [], [], [], {}
    for event in journal_records(agent_directory):
        kind = event.get("kind", "")
        data = event.get("data", {})
        if kind == 'tool-action':
            origin = data.get('action', {}).get('_origin', 'native')
            origins[data.get('number')] = origin
        elif kind == "model-response":
            response = data.get("response", {})
            model.append({"purpose": data.get("purpose"), "elapsed_seconds": data.get("elapsed_seconds"),
                          "usage": response.get("usage"), "finish_reasons":
                          [choice.get("finish_reason") for choice in response.get("choices", [])]})
        elif kind == "tool-result":
            origin = origins.get(data.get('number'), 'unavailable_missing_action')
            row = {"number": data.get("number"), "elapsed_seconds": data.get("elapsed_seconds"),
                          'origin': origin,
                          "returncode": data.get("returncode"),
                          "captured_characters": len(data.get("output", "")),
                          "transport": {key: data.get("transport", {}).get(key)
                                        for key in ("truncated", "output_bytes", "timed_out")}
                          if isinstance(data.get("transport"), dict) else None}
            if origin.startswith('controller_') or origin == 'trial_setup':
                controller_tools.append(row)
            elif origin == 'unavailable_missing_action':
                unknown_tools.append(row)
            else:
                tools.append(row)
    return {"model_requests": model, "tool_calls": tools,
            'controller_tool_calls': controller_tools, 'unattributed_tool_calls': unknown_tools,
            'counts': {'native_tool_calls': len(tools), 'controller_validation_commands': len(controller_tools),
                       'unattributed_transport_commands': len(unknown_tools),
                       'transport_commands': len(tools) + len(controller_tools) + len(unknown_tools),
                       'agent_model_requests': sum(request.get('purpose') == 'agent' for request in model),
                       'compaction_model_requests': sum(request.get('purpose') == 'compaction' for request in model),
                       'total_model_requests': len(model)},
            "note": "Native model actions and trusted controller validation commands are counted separately. Request elapsed time includes request admission and shared-model queueing; it is not isolated generation time."}


def helper_calls(command):
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|\n')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    calls = []
    for index, token in enumerate(tokens):
        if token not in ('/home/agent/workspace/assessment-resources/read_source.py',
                         'assessment-resources/read_source.py') or index < 1:
            continue
        if Path(tokens[index - 1]).name not in ('python3', 'python'):
            continue
        python_index = index - 1
        if python_index > 0 and tokens[python_index - 1] not in (';', '&&', '||', '|', '\n'):
            continue
        try:
            path = safe_source_path(tokens[index + 1])
            start, end = int(tokens[index + 2]), int(tokens[index + 3])
            calls.append({'path': path, 'start_line': start, 'end_line': end})
        except (IndexError, ValueError):
            continue
    return calls


def source_frames(text):
    frames, offset = [], 0
    while True:
        index = text.find(SOURCE_PREFIX, offset)
        if index < 0:
            break
        offset = index + len(SOURCE_PREFIX)
        try:
            value, consumed = json.JSONDecoder().raw_decode(text[offset:])
            offset += consumed
            if not isinstance(value, dict):
                continue
            if value.get('version') != 1 or value.get('truncated') is not False:
                continue
            safe_source_path(value['path'])
            if not isinstance(value.get('text'), str) or not re.fullmatch(r'[0-9a-f]{40}([0-9a-f]{24})?', value.get('commit', '')):
                continue
            if type(value.get('start_line')) is not int or type(value.get('end_line')) is not int:
                continue
            if not 1 <= value['start_line'] <= value['end_line']:
                continue
            frames.append(value)
        except (KeyError, ValueError):
            continue
    return frames


def message_pairs(messages):
    actions, pending, pairs = {}, [], []
    for message in messages:
        if message.get('role') == 'assistant':
            for call in message.get('tool_calls') or []:
                try:
                    command = json.loads(call['function']['arguments'])['command']
                    if call['function']['name'] == 'bash' and isinstance(command, str):
                        actions[call['id']] = command
                except (KeyError, TypeError, ValueError):
                    pass
            pending = [action['command'] for action in message.get('extra', {}).get('actions', [])
                       if isinstance(action, dict) and isinstance(action.get('command'), str)]
        elif message.get('role') == 'tool' and isinstance(message.get('content'), str):
            if message.get('extra', {}).get('origin') in ('controller_source_validation', 'trial_setup'):
                continue
            identifier = message.get('tool_call_id')
            command = actions.get(identifier)
            if command is None and not identifier and pending:
                command = pending.pop(0)
            if command:
                pairs.append({'command': command, 'output': message['content'], 'tool_call_id': identifier})
    return pairs


def observations(agent_directory):
    """Model-visible source frames only; full transport output is audit-only."""
    pairs, commands, actual_requests = [], [], False
    for event in journal_records(agent_directory):
        kind, data = event.get('kind'), event.get('data', {})
        if kind == 'tool-action':
            origin = data.get('action', {}).get('_origin', '')
            if origin.startswith('controller_') or origin == 'trial_setup':
                continue
            command = data.get('action', {}).get('command')
            if isinstance(command, str):
                commands.append(command)
        elif kind == 'model-request' and data.get('purpose') == 'agent':
            actual_requests = True
            pairs.extend(message_pairs(data.get('payload', {}).get('messages', [])))
    if not actual_requests and not (Path(agent_directory) / 'events.jsonl').exists():
        # Explicit controller test/legacy adapter fallback; production native
        # journals are mandatory and never fall back to raw transport results.
        trajectory = read_json(Path(agent_directory) / 'trajectory.json', {})
        pairs = message_pairs(trajectory.get('messages', []))
        commands.extend(pair['command'] for pair in pairs)
    reads, seen = [], set()
    for pair in pairs:
        for frame in source_frames(pair['output']):
            match = any(call['path'] == frame['path'] and call['start_line'] == frame['start_line']
                        and call['end_line'] >= frame['end_line'] for call in helper_calls(pair['command']))
            if not match:
                continue
            key = (pair['tool_call_id'], frame['path'], frame['start_line'], frame['end_line'], frame['text'])
            if key not in seen:
                reads.append({**frame, 'tool_call_id': pair['tool_call_id'], 'command': pair['command']})
                seen.add(key)
    return {'tool_outputs': [pair['output'] for pair in pairs], 'commands': commands,
            'source_reads': reads, 'actual_model_request_receipts': actual_requests}


def check_coverage(form, inventory, observed, source_behavior_checks=None):
    errors = []
    coverage = form.get("coverage", {})
    paths = set(inventory["tracked_paths"])
    if coverage.get("tracked_file_count") != len(paths):
        errors.append("Coverage count differs from independently inventoried tracked tree.")
    reported = coverage.get("inspected_paths", [])
    for path in reported:
        try:
            safe_source_path(path)
        except ValueError as error:
            errors.append(str(error))
        if path not in paths:
            errors.append("Self-reported inspected path is not tracked: " + str(path))
    source_reads = [read for read in observed.get('source_reads', []) if read['commit'] == inventory['commit']]
    actual_paths = {read['path'] for read in source_reads}
    for path in reported:
        if path not in actual_paths:
            errors.append('Claimed inspected path has no model-visible canonical source read: ' + path)
    source_citations_seen = []
    for evidence in form.get("evidence", []):
        quote = evidence.get("quote", "")
        def quote_in_claimed_span(read):
            start, end = evidence.get('start_line', 0), evidence.get('end_line', 0)
            if not (read['path'] == evidence.get('path') and read['start_line'] <= start
                    and read['end_line'] >= end):
                return False
            span = '\n'.join(read['text'].split('\n')[start-read['start_line']:end-read['start_line']+1])
            return bool(quote and quote in span)
        observed_citation = any(quote_in_claimed_span(read) for read in source_reads)
        if not observed_citation:
            errors.append("Evidence quote was not present in that file's model-visible source read: " + str(evidence.get("id")))
        else:
            source_citations_seen.append(evidence)
    code_paths = [path for path in paths if Path(path).suffix.lower() in CODE_SUFFIXES]
    inspected_code = [path for path in actual_paths if path in code_paths]
    source_evidence = [item for item in source_citations_seen if item['path'] in code_paths]
    behavior_checks = []
    for item in source_evidence:
        if source_behavior_checks is None:
            verdict = behavior_evidence(item['path'], item['quote'])
        else:
            matches = [check for check in source_behavior_checks if check.get('evidence_id') == item['id']
                       and check.get('path') == item['path'] and check.get('start_line') == item['start_line']
                       and check.get('end_line') == item['end_line'] and check.get('contextual') is True
                       and any(read['path'] == item['path'] and read['file_sha256'] == check.get('pinned_source_sha256')
                               for read in source_reads)]
            verdict = matches[0] if len(matches) == 1 else {'status': 'uncertain_manual_review',
                'contextual': False, 'reason': 'No unambiguous full pinned-source contextual verdict exists for this exact model-visible citation.'}
        behavior_checks.append({'evidence_id': item['id'], 'path': item['path'], **verdict})
    behavior_ids = [item['evidence_id'] for item in behavior_checks if item['status'] == 'behavior_observed']
    if code_paths and not source_evidence:
        errors.append("Tracked source code exists but no implementation citation was actually seen in a model-visible source read.")
    elif code_paths and not behavior_ids:
        errors.append('Implementation evidence contains only headers/imports/docstrings/signatures or ambiguous fragments. Read and cite an actual function/method/test body with a return, execution call, state-changing or control-body statement using the canonical helper. Ambiguous language snippets require manual review; this gate does not infer SDG semantics.')
    inventory_action = any("git ls-files" in command or "git -C" in command and "ls-files" in command
                           for command in observed["commands"])
    if not inventory_action:
        errors.append("Saved agent action trace lacks a git ls-files complete-tree inventory.")
    return {"valid": not errors, "errors": errors,
            "reported_inspected_count": len(reported), "actual_tracked_count": len(paths),
            "inspected_source_paths": inspected_code, "agent_inventory_action_recorded": inventory_action,
            'observed_paths': sorted(actual_paths), 'observed_source_reads': source_reads,
            'implementation_behavior_evidence_ids': behavior_ids,
            'implementation_behavior_checks': behavior_checks,
            'contextual_behavior_required': source_behavior_checks is not None,
            'implementation_behavior_scope': 'Final callers require the full pinned-source contextual verdict for the exact model-visible quotation and matching source hash. Quote-only default results are preliminary. Neither mode proves semantic functionality/SDG validity; ambiguous cases need clearer evidence or manual review.',
            "coverage_scope": "A path counts as inspected only when a canonical tracked-source frame bound to its model-issued helper command appears in model-visible tool input. Reading some lines does not mean every line was read; entire inventory does not mean every file was read."}


class AssessmentPipeline:
    def __init__(self, run_dir, repositories, backend, runner, resource_dir, *, workers=5,
                 vm_prefix="assessment", variant="evidence_first", retry_incomplete=False,
                 stop_at_end=False, prompt_renderer=resource_prompts, schema_checker=resource_schema_check,
                 pinned_commits=None, voter=None, delete_after_project=False, results_only=False):
        if not 1 <= workers <= 10:
            raise ValueError("This deployment supports one through ten independent VM workers.")
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,28}", vm_prefix):
            raise ValueError("VM prefix must be a short lowercase name.")
        self.run_dir, self.resource_dir = Path(run_dir), Path(resource_dir)
        self.repositories = [repository_identity(value) for value in repositories]
        pins = {} if pinned_commits is None else pinned_commits
        if not isinstance(pins, dict):
            raise ValueError('Pinned commit map must be a JSON object.')
        for identity in self.repositories:
            commit = pins.get(identity['key'])
            if commit is not None and not re.fullmatch(r'[0-9a-f]{40}([0-9a-f]{24})?', commit):
                raise ValueError('Pinned commits must be complete lowercase Git object IDs.')
            identity['expected_commit'] = commit
        if len({item["key"] for item in self.repositories}) != len(self.repositories):
            raise ValueError("Duplicate repository URLs are forbidden within a batch run.")
        self.backend, self.runner = backend, runner
        self.workers, self.vm_prefix, self.variant = workers, vm_prefix, variant
        self.retry_incomplete, self.stop_at_end = retry_incomplete, stop_at_end
        self.prompt_renderer, self.schema_checker = prompt_renderer, schema_checker
        self.voter, self.delete_after_project = voter, delete_after_project
        self.results_only = results_only
        self.pending = []
        self.queue_lock = threading.Lock()
        self.summary_lock = threading.Lock()
        self.start_barrier = None

    def project_dir(self, identity):
        return self.run_dir / "projects" / identity["id"]

    def native_cleanup_gate(self, name, attempt=None, runner_called=False):
        """Require an explicit runner lifecycle contract, including test runners."""
        try:
            if attempt is not None and runner_called:
                callback = getattr(self.runner, 'cleanup_receipt', None)
                if callback is None:
                    raise RuntimeError('Runner lacks an explicit per-attempt cleanup contract.')
                proof = callback(attempt)
            else:
                callback = getattr(self.runner, 'check_vm_cleanup', None)
                if callback is None:
                    raise RuntimeError('Runner lacks an explicit VM ownership cleanup contract.')
                proof = callback(name)
            if not isinstance(proof, dict) or proof.get('contract_version') != 1:
                raise RuntimeError('Runner returned an invalid cleanup contract.')
            return {**proof, 'safe_for_vm_cleanup': proof.get('safe_for_vm_cleanup') is True,
                    'runner_called_for_attempt': runner_called, 'observed_epoch': time.time()}
        except BaseException as error:
            return {'contract_version': 1, 'safe_for_vm_cleanup': False,
                    'runner_called_for_attempt': runner_called,
                    'reason': 'Native lifecycle cleanup proof is missing or unobservable.',
                    'error_type': type(error).__name__, 'observed_epoch': time.time()}

    def take(self):
        with self.queue_lock:
            if getattr(self, 'stop_file', None) is not None and self.stop_file.exists():
                return None
            # The finite batch launcher reserves each full trial and cleanup budget.
            if getattr(self, 'start_before_epoch', None) is not None and time.time() >= self.start_before_epoch:
                return None
            return self.pending.pop(0) if self.pending else None

    def status(self):
        rows = []
        for identity in self.repositories:
            receipt = read_json(self.project_dir(identity) / "status.json", {"status": "pending"})
            rows.append({**identity, **receipt})
        return rows

    def write_summary(self):
        with self.summary_lock:
            rows = self.status()
            counts = {status: sum(row["status"] == status for row in rows)
                      for status in ("pending", "running", "completed", "failed", "abandoned")}
            summary = {"updated": now(), "counts": counts, "projects": rows,
                       "saved_outputs_are": "Agent answers and voter decisions with raw logs; evidence correspondence and label accuracy are unchecked."}
            atomic_json(self.run_dir / "summary.json", summary)
            return summary

    def run(self):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with exclusive_lock(self.run_dir / "controller.lock"):
            existing = read_json(self.run_dir / "run.json")
            expected = [item["key"] for item in self.repositories]
            if existing and existing.get("repository_keys") != expected:
                raise ValueError("A run directory cannot be reused for a different repository list.")
            if existing and existing.get('repositories') != self.repositories:
                raise ValueError('Pinned repository revisions changed; use a separate run directory.')
            manifest = {"schema_version": "1.0", "started": existing.get("started") if existing else now(),
                        "updated": now(), "repository_keys": expected, "repositories": self.repositories,
                        "workers": self.workers, "vm_names": [f"{self.vm_prefix}-{number + 1}" for number in range(self.workers)],
                        "prompt_variant": self.variant, "resources": directory_manifest(self.resource_dir),
                        "controller": process_receipt(), "host": socket.gethostname(), "phase": "running"}
            manifest['workflow'] = {'voting': self.voter is not None,
                                    'delete_after_project': self.delete_after_project}
            if self.results_only:
                manifest['workflow']['results_only'] = True
            if self.delete_after_project or self.results_only:
                manifest['workflow']['vm_pool'] = {'slots': min(self.workers + 5, 13, len(self.repositories)),
                                                   'project_workers': self.workers}
            if existing and existing.get('workflow', {'voting': False, 'delete_after_project': False}) != manifest['workflow']:
                raise ValueError('Workflow changed; use a fresh run directory rather than mixing results.')
            manifest['python_version'] = sys.version
            manifest['implementation'] = directory_manifest(Path(__file__).parent)
            if hasattr(self.backend, 'project'):
                for name in ('mini_agent.py', 'agent_compaction.py', 'agent_survey.py', 'sdg_voting.py', 'summary_worker.py',
                             'ubuntu_vm.py', 'vm_manager.py', 'vm_seed.py', 'vm_protocol.py',
                             'llm_config.py', 'llm_config.json', 'chat_jobs.py'):
                    path = self.backend.project / 'scripts' / name
                    if path.is_file():
                        manifest['implementation']['../' + name] = {
                            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'bytes': path.stat().st_size}
                manifest['vm_parameters'] = {key: getattr(self.backend, key) for key in
                    ('job', 'cpus', 'memory_gb', 'disk_gb', 'hours')}
                manifest['model_profile'] = read_json(self.backend.project / 'scripts/llm_config.json', {})
            if hasattr(self.runner, 'steps'):
                manifest['agent_parameters'] = {key: getattr(self.runner, key) for key in
                    ('steps', 'seconds', 'command_timeout', 'max_output_tokens', 'reasoning', 'base_url', 'admission_slots', 'validation_rounds')}
            if existing and existing.get("prompt_variant") != self.variant:
                raise ValueError("Prompt comparison needs a separate run directory.")
            if existing and existing.get("resources") != manifest["resources"]:
                raise ValueError("Assessment resources changed; create a new run directory for reproducibility.")
            atomic_json(self.run_dir / "run.json", manifest)
            for identity in self.repositories:
                receipt = read_json(self.project_dir(identity) / "status.json")
                if not receipt:
                    self.pending.append(identity)
                elif receipt.get("status") == "running":
                    agent_process = read_json(Path(receipt['attempt']) / 'agent-process.json') if receipt.get('attempt') else None
                    if agent_process and process_live(agent_process) is not False:
                        # A detached child can survive its controller. A live PID
                        # or a different-host PID cannot be treated as stopped.
                        continue
                    # The exclusive run lock proves no previous controller owns
                    # this run. Archive the interrupted attempt without pretending
                    # it completed. Automatic retries remain opt-in.
                    receipt.update(status="abandoned", finished=now(), error="Previous controller ended before a durable final receipt.")
                    atomic_json(self.project_dir(identity) / "status.json", receipt)
                    if self.retry_incomplete:
                        self.pending.append(identity)
                elif receipt.get("status") == "abandoned" and self.retry_incomplete:
                    self.pending.append(identity)
            self.write_summary()
            errors = []
            active_workers = min(self.workers, len(self.pending))
            if active_workers and not (self.delete_after_project or self.results_only):
                def record_simultaneous():
                    receipts = {f"{self.vm_prefix}-{number + 1}":
                                self.backend.live_receipt(f"{self.vm_prefix}-{number + 1}")
                                for number in range(active_workers)}
                    atomic_json(self.run_dir / "simultaneous-ready.json", {
                        "timestamp": now(), "workers": active_workers, "vms": receipts,
                        "phase": "All workers ready before any assessment agent was started."})
                self.start_barrier = threading.Barrier(active_workers, action=record_simultaneous)
            warm = WarmVMPool(self, min(self.workers + 5, 13, len(self.pending))) if active_workers and (
                self.delete_after_project or self.results_only) else None
            if warm:
                if hasattr(self.backend, 'require_vm_capacity'):
                    self.backend.require_vm_capacity(len(warm.threads))
                manifest['vm_names'] = [f'{self.vm_prefix}-{n + 1}' for n in range(len(warm.threads))]
                atomic_json(self.run_dir / 'run.json', manifest)
                warm.start()
            try:
                with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="assessment") as pool:
                    futures = [pool.submit(self.warm_worker, warm) if warm else
                               pool.submit(self.worker, f"{self.vm_prefix}-{number + 1}")
                               for number in range(active_workers)]
                    for future in as_completed(futures):
                        try:
                            future.result()
                        except Exception as error:
                            errors.append(str(error))
            finally:
                if warm:
                    warm.close()
                    errors.extend(warm.errors)
            final = self.write_summary()
            final['worker_errors'] = errors
            atomic_json(self.run_dir / 'summary.json', final)
            phase = 'waiting_existing_agents' if final['counts']['running'] else (
                "completed" if not errors and final["counts"]["pending"] == 0 else "failed")
            manifest.update(updated=now(), phase=phase,
                            worker_errors=errors, counts=final["counts"])
            atomic_json(self.run_dir / "run.json", manifest)
            return final

    def warm_worker(self, pool):
        while True:
            # Claim a guest before removing a project from the durable pending
            # queue, so setup failures never lose an unstarted assignment.
            guest = pool.acquire()
            if guest is None:
                return
            name, clean = guest
            identity = self.take()
            if identity is None:
                with pool.condition:
                    pool.closed = True
                    pool.condition.notify_all()
                try:
                    # This guest has no agent/evidence and can be deleted safely.
                    pool.delete_idle(name)
                finally:
                    pool.release(name, self.backend.state(name) is None)
                return
            deleted = False
            try:
                deleted = self.assess(name, identity, clean)
                if not deleted:
                    raise RuntimeError(name + ' retains unresolved assessment/cleanup; slot quarantined.')
            finally:
                pool.release(name, deleted)

    def worker(self, name):
        lease = self.backend.lease(name) if hasattr(self.backend, 'lease') else nullcontext()
        try:
            with lease:
                return self.leased_worker(name)
        except BaseException:
            self.start_barrier.abort()
            raise

    def leased_worker(self, name):
        identity = self.take()
        if identity is None:
            return
        try:
            native_owner = self.native_cleanup_gate(name)
            atomic_json(self.run_dir / 'native-preparation-gates' / (name + '.json'), native_owner)
            if native_owner.get('safe_for_vm_cleanup') is not True:
                raise RuntimeError('An unresolved native owner retains '+name+'; prepare/recovery forbidden.')
            previous_attempt = native_owner.get('attempt')
            if previous_attempt:
                previous_status = read_json(Path(previous_attempt) / 'status.json', {})
                if previous_status.get('reset_clean') is not True:
                    raise RuntimeError('Previous attempt retains guest evidence; no automatic reset: '+previous_attempt)
            for row in self.status():
                if row.get('vm') == name and row['status'] in ('running', 'abandoned') and not row.get('archive_saved'):
                    if row['status'] == 'running':
                        raise RuntimeError('A previous live or unobservable agent retains ' + name + '; it cannot be reset.')
                    if not hasattr(self.backend, 'recover_attempt'):
                        raise RuntimeError('Previous unarchived attempt retains ' + name + '; archive its evidence before reset.')
                    recovery = self.backend.recover_attempt(name, row['attempt'])
                    atomic_json(Path(row['attempt']) / 'recovery.json', recovery)
                    row.update(archive_saved=True, recovery=recovery)
                    atomic_json(self.run_dir / 'projects' / row['id'] / 'status.json', row)
            preparation_start = time.time()
            preparation = self.backend.prepare(name)
            atomic_json(self.run_dir / 'vm-preparation' / (name + '.json'), {
                'name': name, 'start_epoch': preparation_start, 'finish_epoch': time.time(),
                'elapsed_seconds': time.time() - preparation_start, 'receipt': preparation,
                'state_after': self.backend.state(name)})
            self.start_barrier.wait(timeout=1000)
        except BaseException:
            self.start_barrier.abort()
            raise
        safe_to_stop = True
        try:
            while identity:
                if (getattr(self, 'stop_file', None) is not None and self.stop_file.exists()) or (
                        getattr(self, 'start_before_epoch', None) is not None and time.time() >= self.start_before_epoch):
                    break
                safe_to_stop = False
                clean = self.backend.clean(name)
                if not clean.get("clean"):
                    raise RuntimeError(name + " was not clean before repository assignment: " + str(clean))
                reset_ok = self.assess(name, identity, clean)
                if not reset_ok:
                    raise RuntimeError(name + " could not prove a clean reset; no further repository assigned.")
                safe_to_stop = True
                identity = self.take()
                if identity and self.delete_after_project:
                    # Deletion removed the previous disk and registry. The next
                    # repository must receive a newly provisioned guest.
                    atomic_json(self.project_dir(identity)/'vm-preparation.json', self.backend.prepare(name))
        finally:
            if self.delete_after_project and safe_to_stop and self.backend.state(name) is not None:
                self.backend.delete(name, self.run_dir/'unused-vm-deletion'/name)
            elif self.stop_at_end and safe_to_stop and not self.delete_after_project:
                self.backend.stop(name)
            elif self.stop_at_end and not safe_to_stop:
                atomic_json(self.run_dir / 'vm-stop-skipped' / (name + '.json'), {
                    'name': name, 'reason': 'Assessment/cleanup remains unresolved; guest/evidence retained.',
                    'native_cleanup': self.native_cleanup_gate(name), 'stopped': False})

    def assess(self, name, identity, clean):
        directory = self.project_dir(identity)
        directory.mkdir(parents=True, exist_ok=True)
        with exclusive_lock(directory / "project.lock"):
            attempts = sorted(directory.glob("attempt-*"))
            attempt = directory / f"attempt-{len(attempts) + 1:04d}"
            attempt.mkdir(mode=0o700)
            journal = Journal(attempt)
            status = {"status": "running", "vm": name, "attempt": str(attempt),
                      "started": now(), "controller": process_receipt(), "task_id": uuid.uuid4().hex}
            atomic_json(directory / "status.json", status)
            atomic_json(attempt / "status.json", status)
            atomic_json(attempt / "identity.json", {**identity, "prompt_variant": self.variant,
                        "task_id": status["task_id"],
                        "repository_commit": "Agent must clone inside the guest and record actual HEAD."})
            atomic_json(attempt / "clean-before.json", clean)
            journal.add("assignment", repository=identity, vm=name, clean=clean)
            offsets = self.backend.log_offsets(name) if hasattr(self.backend, 'log_offsets') else {}
            atomic_json(attempt / 'vm-log-offsets.json', offsets)
            reset_ok, completed, failure, result = False, False, None, None
            runner_called = False
            native_cleanup = None
            deleted = False
            try:
                native_owner = self.native_cleanup_gate(name)
                if native_owner.get('safe_for_vm_cleanup') is not True:
                    raise RuntimeError('Previous native ownership is unresolved; no guest assignment permitted.')
                prompt = self.prompt_renderer(self.resource_dir, identity["url"], self.variant, identity.get('expected_commit'))
                (attempt / "system.txt").write_text(prompt["system"])
                (attempt / "task.txt").write_text(prompt["task"])
                canaries = self.backend.canaries(name, status["task_id"])
                atomic_json(attempt / "canaries-before.json", canaries)
                journal.add("reset_canaries_created", **canaries)
                journal.add("resources_copied", **self.backend.resources(name, self.resource_dir))
                atomic_json(attempt / "resources.json", directory_manifest(self.resource_dir))
                atomic_json(attempt / "vm-before.json", self.backend.state(name))
                atomic_json(attempt / "guest-metrics-before.json", self.backend.metrics(name))
                samples = attempt / "resource-samples.jsonl"

                def heartbeat(fields):
                    state = self.backend.state(name) or {}
                    sample = {**fields, **host_sample(state)}
                    with samples.open("a") as handle:
                        handle.write(json.dumps(sample) + "\n")
                        handle.flush()
                    atomic_json(attempt / "progress.json", {"updated": now(), **fields})

                runner_called = True
                outcome = self.runner.run(name, attempt, heartbeat)
                journal.add("agent_finished", **outcome)
                result = read_json(outcome["result_path"], {})
                atomic_json(attempt / "timings.json", model_and_tool_metrics(attempt / "agent"))
                if outcome["returncode"] != 0 or result.get("exit_status") != "Submitted":
                    raise RuntimeError("Agent did not submit a complete answer: " + str(result.get("exit_status", outcome["returncode"])))
                # Only explicit comparison pins require a verifiable checkout.
                try:
                    inventory = self.backend.inventory(name)
                except Exception as error:
                    inventory = {'unavailable': str(error)}
                atomic_json(attempt / "tree-inventory.json", inventory)
                expected = identity['expected_commit']
                if expected is not None and inventory.get('commit') != expected:
                    raise ValueError('Guest HEAD does not match pinned comparison commit '
                                     f"{expected} (observed {inventory.get('commit') or 'unavailable'}).")
                text = result.get('submission')
                if not isinstance(text, str) or not text.strip():
                    raise ValueError('Agent did not return an answer.')
                if Path(outcome['final_path']).read_bytes().decode('utf-8') != text:
                    raise ValueError('Saved agent output differs from its response; logging is incomplete.')
                (attempt / "final-survey-raw.txt").write_bytes(text.encode('utf-8'))
                (attempt / "assessment.txt").write_bytes(text.encode('utf-8'))
                try:
                    form = extract_form(text)
                except (ValueError, TypeError):
                    form = None
                if form is not None:
                    atomic_json(attempt / "assessment.json", form)
                atomic_json(attempt / "validation.json", {
                    'valid': True, 'checks_performed': ['nonempty answer', 'durable response matches returned text']
                    + (['pinned comparison commit'] if expected is not None else []),
                    'source_checks_passed': False, 'source_evidence': {'valid': False, 'checks_performed': False},
                    'scope': 'Free inspection. No schema, quote, code-body, coverage or sufficiency gate.'})
                if self.voter is not None:
                    readiness = read_json(attempt / 'agent/review-readiness.json')
                    atomic_json(attempt / 'review-notes.json', {
                        'reviewer_judgment': readiness,
                        'policy': 'Evidence limitations are informational; they never skip voting.'})
                    journal.add('voting_started', readiness=readiness)
                    voting = self.voter(attempt)
                    journal.add('voting_finished', valid_reviewers=voting['valid_reviewers'],
                                failed_reviewers=voting['failed_reviewers'])
                    if voting['valid_reviewers'] != 5:
                        raise ValueError('One or more voting responses failed; originals and partial result are preserved.')
                    if not (attempt / 'final-result.json').exists():
                        raise RuntimeError('Voting did not save the final voted result form.')
                completed = True
                journal.add("survey_accepted", source_commit=inventory.get("commit"),
                            tracked_file_count=inventory.get("tracked_file_count"),
                            source_checks_performed=False)
            except Exception as error:
                failure = str(error)
                (attempt / "failure-trace.txt").write_text(traceback.format_exc())
                journal.add("assessment_failed", error=failure)
            finally:
                # Results/logs are already outside the guest. Results-only runs
                # delete the stopped guest directly, without exporting or rebooting it.
                archive_ok = False
                native_cleanup = self.native_cleanup_gate(name, attempt, runner_called)
                atomic_json(attempt / 'native-cleanup-gate.json', native_cleanup)
                journal.add('native_cleanup_gate', **native_cleanup)
                try:
                    if hasattr(self.backend, 'capture_logs'):
                        log_receipt = self.backend.capture_logs(name, offsets, attempt)
                        atomic_json(attempt / 'vm-logs.json', log_receipt)
                    if native_cleanup.get('safe_for_vm_cleanup') is not True:
                        raise RuntimeError('Native child launch/death is live or unknown; preserve guest without archive/reset.')
                    if self.results_only:
                        if hasattr(self.backend, 'model_cleanup_gate'):
                            self.backend.model_cleanup_gate(attempt)
                        deletion = self.backend.delete(name, attempt/'vm-deletion')
                        atomic_json(attempt/'delete.json', deletion)
                        deleted = deletion.get('deleted') is True
                        if not deleted:
                            raise RuntimeError('Complete VM deletion was not confirmed.')
                        reset_ok = True
                        journal.add('vm_deleted', receipt=deletion, cleanup_mode='delete_without_archive_or_reset')
                    else:
                        try:
                            atomic_json(attempt / "guest-metrics-after.json", self.backend.metrics(name))
                        except Exception as error:
                            atomic_json(attempt / "guest-metrics-after.json", {"unavailable": str(error)})
                        archive = self.backend.archive(name, attempt / "guest-workspace.tar.gz")
                        atomic_json(attempt / "archive.json", archive)
                        journal.add("workspace_archived", **archive)
                        archive_ok = True
                except Exception as error:
                    label = 'VM cleanup failed: ' if self.results_only else 'Evidence archive failed: '
                    failure = (failure + "; " if failure else "") + label + str(error)
                    journal.add('cleanup_failed_guest_retained' if self.results_only else 'archive_failed_guest_retained', error=str(error))
                if archive_ok:
                    try:
                        native_cleanup = self.native_cleanup_gate(name, attempt, runner_called)
                        atomic_json(attempt / 'native-cleanup-before-reset.json', native_cleanup)
                        if native_cleanup.get('safe_for_vm_cleanup') is not True:
                            raise RuntimeError('Native cleanup ownership became unobservable; archived source and guest retained without reset.')
                        reset = self.backend.reset(name)
                        atomic_json(attempt / "reset.json", reset)
                        after = self.backend.clean(name)
                        canaries_after = self.backend.canaries_gone(name, status["task_id"])
                        atomic_json(attempt / "canaries-after.json", canaries_after)
                        atomic_json(attempt / "clean-after.json", after)
                        reset_ok = bool(after.get("clean")) and bool(canaries_after.get("all_absent")) and bool(canaries_after.get('tagged_process_absent'))
                        journal.add("vm_reset", receipt=reset, clean_after=after, canaries_after=canaries_after)
                        if not reset_ok:
                            raise RuntimeError("Fresh guest still contains previous project artifacts.")
                        if self.delete_after_project:
                            native_cleanup = self.native_cleanup_gate(name, attempt, runner_called)
                            if native_cleanup.get('safe_for_vm_cleanup') is not True:
                                raise RuntimeError('Native ownership is unresolved; complete VM deletion forbidden.')
                            deletion = self.backend.delete(name, attempt/'vm-deletion')
                            atomic_json(attempt/'delete.json', deletion)
                            deleted = deletion.get('deleted') is True
                            if not deleted:
                                raise RuntimeError('Complete VM deletion was not confirmed.')
                            journal.add('vm_deleted', receipt=deletion)
                    except Exception as error:
                        reset_ok = False
                        failure = (failure + "; " if failure else "") + "Reset failed: " + str(error)
                        journal.add("reset_failed", error=str(error))
                status.update(status="completed" if completed and not failure and reset_ok else "failed",
                              finished=now(), error=failure, reset_clean=None if self.results_only else reset_ok,
                              cleanup_complete=reset_ok, archive_required=not self.results_only,
                              cleanup_mode='delete_without_archive_or_reset' if self.results_only else 'archive_reset_delete',
                              archive_saved=archive_ok, survey_saved=(attempt / "assessment.txt").exists(),
                              voted_form_saved=(attempt / 'final-result.json').exists(),
                              vm_deleted=deleted,
                              native_cleanup=native_cleanup, guest_retained=not reset_ok)
                atomic_json(attempt / "status.json", status)
                atomic_json(attempt / "files.json", directory_manifest(attempt))
                atomic_json(directory / "status.json", status)
                self.write_summary()
            return reset_ok
