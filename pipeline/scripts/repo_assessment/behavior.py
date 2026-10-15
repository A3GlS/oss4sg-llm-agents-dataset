"""Small syntactic guard against header-only implementation evidence.

This does not assess correctness, functionality relevance or SDG entailment.
Unrecognized snippets require review rather than a fabricated behavior claim.
"""
import ast
import hashlib
import io
from pathlib import PurePosixPath
import re
import textwrap
import tokenize

CODE_SUFFIXES = frozenset({'.py', '.js', '.ts', '.tsx', '.jsx', '.go', '.rs', '.java', '.c', '.cpp', '.rb', '.php', '.sh'})


def _python_statement(node, inside_body=False):
    if isinstance(node, (ast.Import, ast.ImportFrom, ast.Pass)):
        return False
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
        return False  # docstring, ellipsis or another literal-only expression
    if isinstance(node, ast.ClassDef):
        return any(_python_statement(child) for child in node.body
                   if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return any(_python_statement(child, True) for child in node.body)
    if isinstance(node, ast.If):
        names = {part.id for part in ast.walk(node.test) if isinstance(part, ast.Name)}
        attributes = {part.attr for part in ast.walk(node.test) if isinstance(part, ast.Attribute)}
        if 'TYPE_CHECKING' in names | attributes:
            return any(_python_statement(child, inside_body) for child in node.body + node.orelse)
        return any(_python_statement(child, True) for child in node.body + node.orelse)
    if isinstance(node, (ast.Return, ast.Raise, ast.Assert, ast.Delete, ast.AugAssign)):
        return True
    if isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith, ast.Match)):
        return any(_python_statement(child, True) for child in ast.iter_child_nodes(node) if isinstance(child, ast.stmt))
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        if isinstance(node, ast.AnnAssign) and node.value is None:
            return False
        if inside_body:
            return True
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(isinstance(target, (ast.Attribute, ast.Subscript)) for target in targets):
            return True  # object/container mutation is behavior even in a partial body quote
        calls = [part for part in ast.walk(node) if isinstance(part, ast.Call)]
        declaration_calls = {'TypeVar', 'ParamSpec', 'TypeVarTuple', 'NewType', 'NamedTuple', 'TypeAlias'}
        return any((call.func.id if isinstance(call.func, ast.Name) else
                    call.func.attr if isinstance(call.func, ast.Attribute) else '') not in declaration_calls
                   for call in calls)
    return any(isinstance(part, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom)) for part in ast.walk(node))


def _without_comments_and_strings(text, hash_comments=False):
    """Mask lexical prose before the deliberately small generic syntax check.

    An incomplete string/comment masks the rest of the quotation. This is
    conservative: a clearer range can establish behavior without guessing the
    lexical context outside the quoted lines.
    """
    # Match each quote kind separately so an apostrophe inside a double-quoted
    # description cannot expose later words as executable syntax.
    pattern = r'/\*[\s\S]*?(?:\*/|$)|//[^\n]*|"(?:\\[\s\S]|[^"\\])*(?:"|$)|\'(?:\\[\s\S]|[^\'\\])*(?:\'|$)|`(?:\\[\s\S]|[^`\\])*(?:`|$)'
    if hash_comments:
        pattern += r'|#[^\n]*'
    return re.sub(pattern, lambda match: re.sub(r'[^\n]', ' ', match.group()), text)


def _quotation_verdict(path, quotation):
    """Preliminary syntax only; accepted assessments also require source context."""
    text = textwrap.dedent(quotation).strip()
    if PurePosixPath(path).suffix.lower() == '.py':
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return {'status': 'uncertain_manual_review',
                    'reason': 'Incomplete Python syntax cannot establish a body statement; read a complete function or a parseable body range. No regex fallback counts docstring/signature text as execution.'}
        else:
            found = any(_python_statement(node) for node in tree.body)
            return {'status': 'behavior_observed' if found else 'header_only',
                    'reason': 'Python syntax contains an execution/body statement.' if found else
                              'Python quotation contains only imports, declarations, docstrings or empty bodies.'}
    # Remove lexical prose and obvious multiline imports before looking for a body.
    text = _without_comments_and_strings(text, PurePosixPath(path).suffix.lower() in {'.rb', '.sh', '.php'})
    text = re.sub(r'(?ms)^\s*import\s*\{.*?\}\s*from\s*[^;]+;', '', text)
    text = re.sub(r'(?ms)^\s*import\s*\(.*?\)', '', text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    header = re.compile(r'^(?:#|//|/\*|\*|--|from\s+\S+\s+import\b|import\b|package\b|using\b|use\b|require(?:_relative)?\b|include\b|namespace\b|(?:export\s+)?(?:type|interface|declare|typedef)\b)')
    meaningful = [line for line in lines if not header.match(line)
                  and line not in ('{', '}', '};', 'pass', '...', '"""', "'''")]
    body = re.compile(r'(?<![\w.:$])(?:return|raise|throw|assert|yield|await|break|continue)\b(?!\s*:)|\b(?:if|for|while|switch|catch)\s*\(')
    calls = re.compile(r'^(?:[\w.\[\], ]+\s*=\s*)?[A-Za-z_$][\w.$]*(?:(?:->|::)[\w$]+)*[!?]?\s*\(')
    for line in meaningful:
        if re.match(r'^[A-Za-z_]\w*\s*\([^)]*\)\s*:\s*[\w.<>\[\] |&]+;?$', line):
            continue  # TypeScript interface/method signature without a body
        if re.match(r'^(?:def|class|async\s+def|function|(?:export\s+)?(?:async\s+)?function|(?:pub\s+)?fn)\b', line) and not body.search(line):
            continue  # signature alone is not an implementation body
        if body.search(line) or calls.search(line):
            return {'status': 'behavior_observed', 'reason': 'Quotation contains a body control, return or execution call statement.'}
        if PurePosixPath(path).suffix.lower() == '.rb' and re.match(r'^[a-z_]\w*[!?]?\s+\S', line) and not re.match(r'^(?:end|attr_accessor|attr_reader|attr_writer|alias)\b', line):
            return {'status': 'behavior_observed', 'reason': 'Ruby quotation contains an explicit method invocation with arguments.'}
    if not meaningful or all(re.match(r'^(?:def|class|async\s+def|function|(?:pub\s+)?fn)\b', line) for line in meaningful):
        return {'status': 'header_only', 'reason': 'Quotation contains only comments/import/package/include headers or signatures.'}
    return {'status': 'uncertain_manual_review', 'reason': 'This small syntactic guard cannot establish a behavior statement from the quotation; inspect a clearer function/method/test body or review manually.'}


def _line_offsets(text):
    offsets, position = [], 0
    for line in text.split('\n'):
        offsets.append(position)
        position += len(line) + 1
    return offsets


def _python_context(text):
    """Mask full-source strings/comments and retain executable AST anchors.

    Class field assignments, function signatures/defaults/decorators and typing
    guards cannot establish a handling body. Quoted leaf operations can establish
    depth; unquoted operations in a containing function/range cannot.
    """
    offsets, lines = _line_offsets(text), text.split('\n')
    masked = list(text)
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type not in (tokenize.STRING, tokenize.COMMENT):
            continue
        start = offsets[token.start[0]-1] + token.start[1]
        end = offsets[token.end[0]-1] + token.end[1]
        for index in range(start, min(end, len(masked))):
            if masked[index] != '\n':
                masked[index] = ' '
    tree = ast.parse(text)
    anchors = []
    def position(line, byte_column):
        # AST columns count UTF-8 bytes; model quotations count Unicode chars.
        column = len(lines[line-1].encode('utf-8')[:byte_column].decode('utf-8'))
        return offsets[line-1] + column
    def visit(node, scope='module', declaration=False):
        if not declaration and scope != 'class' and hasattr(node, 'end_lineno'):
            leaf = isinstance(node, (ast.Return, ast.Raise, ast.Assert, ast.Delete, ast.AugAssign,
                                    ast.Assign, ast.AnnAssign, ast.Expr))
            call = isinstance(node, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom))
            if isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else ''
                call = name not in {'TypeVar', 'ParamSpec', 'TypeVarTuple', 'NewType', 'NamedTuple', 'TypeAlias'}
            if (leaf and _python_statement(node, scope == 'function')) or call:
                anchors.append((position(node.lineno, node.col_offset),
                                position(node.end_lineno, node.end_col_offset)))
        for field, value in ast.iter_fields(node):
            children = value if isinstance(value, list) else [value]
            child_scope, child_declaration = scope, declaration
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                child_scope = 'function' if field == 'body' else scope
                child_declaration = declaration or field != 'body'
            elif isinstance(node, ast.ClassDef):
                child_scope = 'class' if field == 'body' else scope
                child_declaration = declaration or field != 'body'
            elif isinstance(node, ast.If) and field == 'body' and any(
                    (isinstance(part, ast.Name) and part.id == 'TYPE_CHECKING') or
                    (isinstance(part, ast.Attribute) and part.attr == 'TYPE_CHECKING')
                    for part in ast.walk(node.test)):
                child_declaration = True
            for child in children:
                if isinstance(child, ast.AST):
                    visit(child, child_scope, child_declaration)
    visit(tree)
    return ''.join(masked), anchors


def behavior_evidence(path, quotation, *, source_text=None, start_line=None, end_line=None):
    """Check quoted depth in full pinned context; never add model-read credit.

    With no source_text the result is explicitly preliminary quotation syntax.
    Final acceptance callers supply the actual pinned blob and claimed lines.
    """
    if source_text is None:
        return {**_quotation_verdict(path, quotation), 'contextual': False}
    metadata = {'contextual': True, 'pinned_source_sha256': hashlib.sha256(source_text.encode()).hexdigest(),
                'scope': 'Full pinned source context for this exact quotation only; controller metadata adds no model-read credit and proves no SDG entailment.'}
    uncertain = lambda reason: {**metadata, 'status': 'uncertain_manual_review', 'reason': reason}
    if isinstance(start_line, bool) or isinstance(end_line, bool) or not isinstance(start_line, int) or not isinstance(end_line, int):
        return uncertain('Context check requires exact positive claimed line numbers.')
    lines = source_text.splitlines()
    if start_line < 1 or end_line < start_line or end_line > len(lines) or not quotation:
        return uncertain('Quotation line range is absent or outside the actual pinned source.')
    text = '\n'.join(lines)
    offsets = _line_offsets(text)
    span = '\n'.join(lines[start_line-1:end_line])
    matches, offset = [], 0
    while True:
        index = span.find(quotation, offset)
        if index < 0:
            break
        matches.append(offsets[start_line-1]+index)
        offset = index + 1
    if not matches:
        return uncertain('Exact quotation is absent from its claimed pinned source span.')
    suffix = PurePosixPath(path).suffix.lower()
    try:
        if suffix == '.py':
            masked, anchors = _python_context(text)
        else:
            masked = _without_comments_and_strings(text, suffix in {'.rb', '.sh', '.php'})
            anchors = None
    except (SyntaxError, tokenize.TokenError, IndentationError, UnicodeError) as error:
        return uncertain('Full pinned Python lexical/AST context is unavailable: '+type(error).__name__+'. Inspect a clearer supported source or review manually.')
    verdicts = []
    for begin in matches:
        end = begin + len(quotation)
        quote_mask = masked[begin:end]
        if not quote_mask.strip():
            verdict = {'status': 'header_only', 'reason': 'The exact quoted occurrence is wholly inside a full-source string/docstring/comment.'}
        elif suffix == '.py':
            found = any(begin <= a and b <= end and masked[a:b].strip() for a, b in anchors)
            verdict = {'status': 'behavior_observed' if found else 'uncertain_manual_review',
                'reason': 'Full Python context places a complete quoted operation in executable code.' if found else
                          'Full Python context shows no complete quoted handling operation; class fields, signatures/defaults/decorators or partial declarations cannot establish a body.'}
        else:
            verdict = _quotation_verdict(path, quote_mask)
        verdicts.append(verdict)
    if len({item['status'] for item in verdicts}) != 1:
        return uncertain('The same quotation has conflicting code/prose occurrences within the claimed span; use a narrower unambiguous range.')
    return {**metadata, **verdicts[0], 'quoted_occurrences': len(matches)}
