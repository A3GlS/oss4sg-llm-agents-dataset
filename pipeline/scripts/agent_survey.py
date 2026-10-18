"""Same-history final-form gates; never repair the model's evidence or labels."""
import hashlib
import difflib
import json
import os
from pathlib import Path
import shlex

from agent_compaction import ContextFailure, VMSourceValidator
from repo_assessment.behavior import CODE_SUFFIXES, behavior_evidence
from repo_assessment.contracts import repository_identity, resource_schema_check, resource_shape_check
from repo_assessment.pipeline import check_coverage, observations


def source_diagnostics(form, inventory, observed):
    """Explain exact correspondence failures from already model-visible frames.

    These are diagnostic source facts, not repaired citations or new read credit.
    """
    reads = [frame for frame in observed.get('source_reads', []) if frame['commit'] == inventory['commit']]
    diagnostics = [{'kind': 'observed_inventory', 'actual_commit': inventory['commit'],
        'actual_tracked_file_count': len(inventory['tracked_paths']),
        'reported_tracked_file_count': form['coverage']['tracked_file_count'],
        'model_observed_source_paths': sorted({frame['path'] for frame in reads})}]
    for item in form['evidence']:
        if item['path'] in inventory['tracked_paths'] and Path(item['path']).suffix.lower() in CODE_SUFFIXES:
            diagnostics.append({'kind': 'submitted_implementation_quote_syntax', 'id': item['id'],
                'path': item['path'], **behavior_evidence(item['path'], item['quote']),
                'scope': 'Syntax verdict on submitted quotation only; no source correspondence, read credit or SDG entailment.'})
        frames = [frame for frame in reads if frame['path'] == item['path']]
        def claimed_span(frame):
            lines = frame['text'].split('\n')
            start = max(0, item['start_line']-frame['start_line'])
            end = max(0, item['end_line']-frame['start_line']+1)
            return '\n'.join(lines[start:end])
        if any(frame['start_line'] <= item['start_line'] and frame['end_line'] >= item['end_line'] and
               item['quote'] in claimed_span(frame) for frame in frames):
            continue
        diagnostic = {'kind': 'citation_mismatch', 'id': item['id'], 'path': item['path'],
            'claimed_lines': [item['start_line'], item['end_line']], 'quote_characters': len(item['quote']),
            'tracked_at_pinned_commit': item['path'] in inventory['tracked_paths'],
            'available_model_observed_ranges': sorted({(frame['start_line'], frame['end_line']) for frame in frames})}
        matches = []
        comparisons = []
        for frame in frames:
            offset = frame['text'].find(item['quote'])
            if offset >= 0:
                start = frame['start_line'] + frame['text'][:offset].count('\n')
                matches.append([start, start+item['quote'].count('\n')])
            lines = frame['text'].split('\n')
            start = max(0, item['start_line']-frame['start_line'])
            end = max(0, item['end_line']-frame['start_line']+1)
            span = '\n'.join(lines[start:end])
            matcher = difflib.SequenceMatcher(None, item['quote'][:8000], span[:8000], autojunk=False)
            changes = []
            for tag, a, b, c, d in matcher.get_opcodes():
                if tag == 'equal':
                    continue
                changes.append({'operation': tag, 'submitted_text': item['quote'][a:b][:120],
                    'actual_observed_text': span[c:d][:120], 'submitted_character_offset': a,
                    'observed_character_offset': c})
                if len(changes) == 3:
                    break
            quoted_lines = item['quote'].split('\n')
            unmatched = next(((index, line) for index, line in enumerate(quoted_lines, 1)
                              if line and line not in lines[start:end]), None)
            line_diagnostic = None
            if unmatched and lines[start:end]:
                nearby = max(enumerate(lines[start:end], frame['start_line']+start),
                    key=lambda entry: difflib.SequenceMatcher(None, unmatched[1][:1000],
                                                              entry[1][:1000], autojunk=False).ratio())
                line_diagnostic = {'quoted_line_index': unmatched[0],
                    'first_submitted_line_not_verbatim_in_claimed_span': unmatched[1][:400],
                    'nearby_observed_source_line_number': nearby[0],
                    'nearby_observed_raw_source_line': nearby[1][:400],
                    'diagnostic_text_excerpted': len(unmatched[1]) > 400 or len(nearby[1]) > 400,
                    'scope': 'Factual comparison only; re-read and choose your own exact citation.'}
            comparisons.append((matcher.ratio(), changes, line_diagnostic))
        if matches:
            diagnostic['quote_found_at_actual_lines'] = matches[:3]
        elif comparisons:
            best = max(comparisons, key=lambda pair: pair[0])
            diagnostic['first_exact_differences'] = best[1]
            if best[2]:
                diagnostic.update(best[2])
        diagnostics.append(diagnostic)
        if len(diagnostics) >= 7:
            break
    return diagnostics


class SurveyValidator:
    def __init__(self, environment, identity, resource_dir, journal):
        self.environment, self.identity = environment, identity
        self.resource_dir, self.journal = Path(resource_dir), journal
        self.repo_dir = identity.get('repo_dir', '/home/agent/workspace/repo')
        self.commit = identity.get('expected_commit') or identity.get('commit')
        self.source_validator = VMSourceValidator(environment, identity, self.repo_dir)
        self.last_source_diagnostics = []
        self.review_readiness_raw = None

    def inventory(self):
        program = ('import json,subprocess,sys; r=json.loads(sys.argv[1])["repo"]; '
            'g=lambda *a:subprocess.check_output(["git","-C",r,*a]).decode(); '
            'print(json.dumps({"commit":g("rev-parse","HEAD").strip(),'
            '"remote":g("remote","get-url","origin").strip(),'
            '"tracked_changes":g("diff","--name-only")+g("diff","--cached","--name-only"),'
            '"tracked_paths":[p for p in g("ls-tree","-r","--name-only","-z","HEAD").split(chr(0)) if p]}))')
        command = 'python3 -c ' + shlex.quote(program) + ' ' + shlex.quote(json.dumps({'repo': self.repo_dir}))
        # Inventory can be large. Transport output is still bounded and must be
        # complete JSON; an oversized inventory is a truthful unavailable gate.
        result = self.environment.execute({'command': command, '_origin': 'controller_source_validation'})
        if result['returncode']:
            raise ContextFailure('Controller could not read actual repository HEAD/tree: '+result['output'][:300])
        try:
            inventory = json.loads(result['output'])
        except ValueError as error:
            raise ContextFailure('Actual tracked-tree inventory did not fit the bounded result; cannot validate coverage.') from error
        return inventory

    def validate(self, candidate):
        """Only require an actual answer; investigation and judgments belong to the agent."""
        self.last_source_diagnostics = []
        return [] if isinstance(candidate, str) and candidate.strip() else ['Please return your assessment.']

    def feedback(self, errors):
        return 'Please provide your assessment of this repository. Choose OSS4SG and SDG yes/no and explain your reasoning.'

    def receipt(self, candidate, errors, attempt):
        if self.journal:
            self.journal.write('survey-validation', {'attempt': attempt, 'valid': not errors,
                'candidate_sha256': hashlib.sha256(candidate.encode()).hexdigest(), 'errors': errors,
                'scope': 'Nonempty answer only. No schema, citation, code-body, coverage or sufficiency gate.'})

    def validate_readiness(self):
        # No required guest file or evidence-sufficiency check.
        return []

    def review_prompt(self, candidate):
        targets = json.loads((self.resource_dir/'sdg_targets.json').read_text())
        prompt = (
            'Audit the first answer as if its conclusion is wrong. Your job is to expose unsupported reasoning, not defend or polish the original assessment.\n\nFor every claimed social purpose, check the decisive source passage and surrounding context. Identify what the source actually establishes, what the investigator inferred, and what it invented or overstated. Verify attribution to this project rather than its author, company, customers or external providers.\n\nStart from NO. A YES survives only if a clear project-specific social/environmental purpose, its beneficiaries and a direct mechanism remain after unsupported claims are removed. Free access, technical usefulness, security capability, privacy features or an accessibility API alone are not enough. Ask whether the same argument would incorrectly qualify almost any ordinary utility.\n\nChallenge NO as well: do not invent requirements for a mission slogan, disadvantaged beneficiaries, a primary/current-only purpose or measured impact. Genuine documented historical/secondary intent counts. Failed reads and unsuccessful keyword searches do not establish absence.\n\nState the strongest objection to YES and whether the observed evidence actually defeats it. Change the decision when facts or corrected reasoning warrant it. If the positive case still requires an unsupported leap, choose NO. Do not preserve a claim merely because it appeared in the first answer.\n\nUse focused source checks within the existing budget; do not repeat equivalent timed-out commands. Return corrected facts, the material correction or unresolved objection, and your revised binary judgment in the existing format. Assess all 17 SDGs independently; do not derive their answers from the OSS4SG label.\n\n\nSDG guide:\n'+(self.resource_dir/'sdg-guide.txt').read_text()+
            '\nOfficial targets:\n'+json.dumps(targets, ensure_ascii=False)+
            '\nYour first answer (unchanged):\n'+candidate)
        if self.journal:
            for name, text in (('draft-answer.txt', candidate), ('sdg-review-prompt.txt', prompt)):
                with (self.journal.root/name).open('x') as stream:
                    stream.write(self.journal.redact(text)); stream.flush(); os.fsync(stream.fileno())
            self.journal.write('survey-review-requested', {'scope': 'One same-agent review; free inspection, not independent accuracy validation.'})
        return prompt

    def persist(self, candidate):
        """Preserve the exact model answer without repairing or gating its judgment."""
        raw = self.journal.redact(candidate).encode('utf-8')
        path = self.journal.root/'reviewed-answer.txt'
        with path.open('xb') as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        self.journal.write('survey-accepted', {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
            'bytes': len(raw), 'authored_by': 'model', 'controller_semantic_changes': False,
            'scope': 'Answer saved; evidence and classification accuracy have not been checked by code.'})
